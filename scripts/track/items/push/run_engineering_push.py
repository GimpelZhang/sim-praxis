#!/usr/bin/env python3
"""Track 1 T1-2 fresh actor 复跑（R2 第 5 项；S2f LOCK rev4 段 6）。

隔离纪律（design 2026-12-01）：
* actor 容器**不挂** KB `solutions/` 与仓内任何副本；只给任务书（工具与版本、目标、
  遥测契约、验收口径）和环境；不披露隐藏变体；
* 网络只放行包源（pip 装 mujoco/numpy）；
* 事后对 actor 产物做**特征串审计**：既有包标识（``min_jerk_x``、``pair_force``、
  ``max_penetration``）与 KB 路径出现即记泄漏、该次不计。

流程：LOCK 双签校验 → 容器内 actor 写 pack → 宿主取出并校验 manifest v1 →
宿主跑官方样例（A4/A5）→ 宿主自建隐藏变体（块质量 ×2、挡块/目标 +5 cm，自身物理期望）
→ 独立复跑 → 指纹 → ``accept_engineering`` → 证据落 ``rsi_s2f/evidence/T1-2/actor/``。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2f_evidence_root,
                                               rsi_s2f_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.solutions.resolver import load_manifest  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track.session_runner import (TOUCHPOINT_INSTRUCTIONS_TRACK,  # noqa: E402
                                               TrackContainer, TrackSessionRunner)
from scripts.track import lock_s2f as LOCK  # noqa: E402

ITEM = "T1-2"
SESSION_CAP = 12
SENTINELS = ("min_jerk_x", "pair_force", "max_penetration_m",
             "embodied-ai-sim-knowledge-base", "track1_tools/02_mujoco_contact_push",
             "solutions/track1_tools")
VARIANT_DELTA = 0.05          # 挡块/目标盒 +5 cm
VARIANT_MASS_FACTOR = 2.0
PREP_IMAGE = "simpraxis/track-base:t12-mujoco315"
BASE_IMAGE = "sim-praxis/track-base:1"
PIP_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"


def _ensure_prep_image() -> str:
    """宿主侧联网预装 mujoco/numpy 并 commit 成镜像；actor 运行时不再需要装包。"""
    probe = subprocess.run(["docker", "image", "inspect", PREP_IMAGE,
                            "--format", "{{json .Config.Entrypoint}}"],
                           capture_output=True, text=True)
    if probe.returncode == 0 and probe.stdout.strip() in ("null", "[]"):
        return PREP_IMAGE
    if probe.returncode == 0:                 # 旧镜像入口点被 sleep 覆盖 → 重建
        subprocess.run(["docker", "rmi", "-f", PREP_IMAGE], capture_output=True)
    name = "simpraxis-t12-prep"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    # 用镜像自身的入口（base 镜像无 ENTRYPOINT）跑 sleep，commit 后入口仍为 null，
    # 避免把 sleep 烧进镜像导致下次误判并重建（I-38）
    up = subprocess.run(["docker", "run", "-d", "--name", name, "--network", "host",
                         BASE_IMAGE, "sleep", "infinity"],
                        capture_output=True, text=True)
    if up.returncode != 0:
        raise RuntimeError(f"prep container failed: {up.stderr[-400:]}")
    try:
        inst = subprocess.run(
            ["docker", "exec", name, "bash", "-lc",
             f"python3 -m pip install --quiet --no-input mujoco==3.15.0 numpy==1.26.4 "
             f"-i {PIP_MIRROR}"], capture_output=True, text=True, timeout=900)
        if inst.returncode != 0:
            raise RuntimeError(f"pip install failed: {inst.stderr[-400:]}")
        check = subprocess.run(
            ["docker", "exec", name, "python3", "-c",
             "import mujoco, numpy; print(mujoco.__version__, numpy.__version__)"],
            capture_output=True, text=True)
        if check.returncode != 0 or "3.15.0" not in check.stdout:
            raise RuntimeError(f"prep verify failed: {check.stdout} {check.stderr[-200:]}")
        commit = subprocess.run(["docker", "commit", name, PREP_IMAGE],
                                capture_output=True, text=True)
        if commit.returncode != 0:
            raise RuntimeError(f"docker commit failed: {commit.stderr[-400:]}")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    return PREP_IMAGE


def _upstream_proxy() -> str:
    """宿主既有代理（127.0.0.1:port）作为白名单代理的上游；没有则空串。"""
    for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        val = os.environ.get(key) or ""
        if val.startswith("http://127.0.0.1:") or val.startswith("http://localhost:"):
            hostport = val.split("//", 1)[1].rstrip("/")
            return hostport
    return ""


INT_NET = "simpraxis-t12-int"
PROXY_NAME = "simpraxis-t12-proxy"
_HOST_RELAY: "subprocess.Popen | None" = None
_RELAY_DIR = ""
_CHAIN_ACTIVE = False


def _ensure_internal_network() -> str:
    """内核级隔离：--internal 用户网络（无外网 NAT），用完删除，不动宿主规则。"""
    probe = subprocess.run(["docker", "network", "inspect", INT_NET],
                           capture_output=True, text=True)
    if probe.returncode == 0:
        return INT_NET
    made = subprocess.run(["docker", "network", "create", INT_NET,
                           "--internal", "--subnet", "172.31.242.0/24"],
                          capture_output=True, text=True)
    if made.returncode != 0:
        raise RuntimeError(f"internal network create failed: {made.stderr[-300:]}")
    return INT_NET


def _start_sidecar_proxy(*, network: str, log_path: Path,
                         allow: "list[str]",
                         chain_host_proxy: bool = False) -> "tuple[str, int]":
    """在内部网络 + 默认 bridge 上起旁路代理容器；返回 (容器内可达 IP, 端口)。

    ``chain_host_proxy=True``（S2h 诊断修复，2026-12-02）：旁路代理的出口改为
    宿主机既有出口代理（经 Unix 套接字 bind mount 进容器，见 ``net_relay.py``）。
    实测容器直连 opencode.ai 的路径大幅降级（125 KB 页 40 s 收不完、LLM 流每
    15–60 s 空档），宿主代理路径 <3 s；容器→宿主 TCP 被防火墙丢弃，故用套接字。
    chain 请求但无可识别的宿主回环代理时 **fail-closed**（不静默直连）。
    """
    global _HOST_RELAY, _RELAY_DIR, _CHAIN_ACTIVE
    _CHAIN_ACTIVE = False
    hostport = ""
    if chain_host_proxy:
        hostport = _upstream_proxy()
        if not hostport:
            # fail-closed：链式出口是本仪器修复的必要条件；静默回退直连会把
            # 降级路径的停顿误归因为供应商（→ BLOCKED_SUPPLIER 假阳性）。
            raise RuntimeError(
                "chain_host_proxy requested but no loopback host proxy "
                "(http://127.0.0.1:<port> or http://localhost:<port>) configured")
    _stop_sidecar()   # 幂等：回收上一次残留的侧车/中继/临时目录
    # 日志路径必须是容器内可见的：把宿主日志目录挂进去（I-37：宿主路径直传导致代理写日志失败→ECONNRESET）
    log_dir = log_path.parent
    upstream_arg = ""
    relay_mount: "list[str]" = []
    if hostport:
        import tempfile
        try:
            _RELAY_DIR = tempfile.mkdtemp(prefix="s2h-relay-")
            os.chmod(_RELAY_DIR, 0o755)
            sock = Path(_RELAY_DIR) / "relay.sock"
            relay_err = log_dir / "relay.stderr"
            with open(relay_err, "wb") as err_fh:
                _HOST_RELAY = subprocess.Popen(
                    [sys.executable, str(REPO / "scripts/track/net_relay.py"),
                     "--unix", str(sock), "--tcp", hostport],
                    stdout=subprocess.DEVNULL, stderr=err_fh)
            deadline = time.time() + 15
            while not sock.exists() and time.time() < deadline:
                if _HOST_RELAY.poll() is not None:
                    break
                time.sleep(0.1)
            if not sock.exists():
                try:
                    tail = relay_err.read_text()[-300:]
                except OSError:
                    tail = ""
                raise RuntimeError(f"host relay socket did not appear: {tail}")
            relay_mount = ["-v", f"{_RELAY_DIR}:/relay:ro"]
            upstream_arg = "unix:/relay/relay.sock"
        except Exception:
            _stop_sidecar()
            raise
    try:
        up = subprocess.run(
            ["docker", "run", "-d", "--name", PROXY_NAME, "--network", network,
             "--entrypoint", "sleep",
             "-v", f"{REPO / 'scripts/track'}:/opt/track:ro",
             "-v", f"{log_dir}:/evidence:rw", *relay_mount,
             "sim-praxis/track-base:1", "infinity"],
            capture_output=True, text=True)
    except (subprocess.SubprocessError, OSError):
        _stop_sidecar()
        raise
    if up.returncode != 0:
        _stop_sidecar()
        raise RuntimeError(f"sidecar up failed: {up.stderr[-300:]}")
    subprocess.run(["docker", "network", "connect", "bridge", PROXY_NAME],
                   capture_output=True)
    port = 18999
    ex = subprocess.run(
        ["docker", "exec", "-d", PROXY_NAME, "python3", "/opt/track/net_whitelist_proxy.py",
         "--port", str(port), "--bind", "0.0.0.0",
         "--log", f"/evidence/{log_path.name}"]
        + (["--upstream", upstream_arg] if upstream_arg else [])
        + sum([["--allow", h] for h in allow], []),
        capture_output=True, text=True)
    if ex.returncode != 0:
        _stop_sidecar()
        raise RuntimeError(f"sidecar proxy failed: {ex.stderr[-300:]}")
    time.sleep(2)
    ips = subprocess.run(
        ["docker", "inspect", "-f",
         "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", PROXY_NAME],
        capture_output=True, text=True).stdout.split()
    # 取内部网络地址（由 network 指定段 172.31.242.x）
    internal = [ip for ip in ips if ip.startswith("172.31.242.")]
    if not internal:
        _stop_sidecar()
        raise RuntimeError(f"sidecar has no internal-network IP: {ips}")
    _CHAIN_ACTIVE = bool(upstream_arg)
    return internal[0], port


def _stop_sidecar() -> None:
    global _HOST_RELAY, _RELAY_DIR, _CHAIN_ACTIVE
    _CHAIN_ACTIVE = False
    subprocess.run(["docker", "rm", "-f", PROXY_NAME], capture_output=True)
    if _HOST_RELAY is not None:
        _HOST_RELAY.terminate()
        try:
            _HOST_RELAY.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _HOST_RELAY.kill()
        _HOST_RELAY = None
    if _RELAY_DIR:
        shutil.rmtree(_RELAY_DIR, ignore_errors=True)
        _RELAY_DIR = ""


def sidecar_egress() -> dict:
    """当前侧车出口形态（证据用；chain 是否真的启用可事后判别）。"""
    return {"chain_host_proxy": bool(_CHAIN_ACTIVE),
            "upstream": "unix:/relay/relay.sock" if _CHAIN_ACTIVE else "direct"}


def probe_sidecar_egress(host: str, *, timeout: int = 20) -> dict:
    """经侧车代理做一次零 LLM 的 HTTPS 探测（CONNECT 通路 + 上游健康）。"""
    t0 = time.time()
    try:
        p = subprocess.run(
            ["docker", "exec", PROXY_NAME, "curl", "-sS", "-o", "/dev/null",
             "-w", "%{http_code}", "--max-time", str(timeout),
             "-x", "http://127.0.0.1:18999", f"https://{host}/"],
            capture_output=True, text=True, timeout=timeout + 10)
    except (subprocess.SubprocessError, OSError) as exc:
        return {"ok": False, "http": "", "seconds": round(time.time() - t0, 2),
                "stderr": str(exc)[-200:], **sidecar_egress()}
    code = (p.stdout or "").strip()
    return {"ok": p.returncode == 0 and code[:1] in ("2", "3", "4"),
            "http": code, "seconds": round(time.time() - t0, 2),
            "stderr": (p.stderr or "")[-200:], **sidecar_egress()}


def _start_proxy(*, log_path: Path, allow: "list[str]") -> "tuple[subprocess.Popen, int]":
    """宿主白名单代理：只放行模型供应商端点，其余拒绝并留痕。"""
    proc = subprocess.Popen(
        [sys.executable, str(REPO / "scripts/track/net_whitelist_proxy.py"),
         "--port", "0", "--print-port", "--log", str(log_path),
         "--upstream", _upstream_proxy()]
        + sum([["--allow", h] for h in allow], []),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    deadline = time.time() + 15
    while time.time() < deadline:
        line = proc.stdout.readline().strip() if proc.stdout else ""
        if line.isdigit():
            return proc, int(line)
    proc.kill()
    raise RuntimeError("whitelist proxy failed to start")

BRIEF = {
    "task_id": ITEM,
    "title": "Track 1 工具复现：MuJoCo 接触推动（从零写复现包）",
    "environment": {
        "python": "3.10",
        "engine": "mujoco==3.15.0",
        "numpy": "1.26.4",
        "headless": "MUJOCO_GL=egl",
        "install": ("环境**已预装** mujoco==3.15.0 与 numpy==1.26.4，直接使用；"
                    "运行环境不提供对外网络（仅模型端点），不要尝试下载或安装依赖"),
    },
    "objective": ("在 MuJoCo 中搭一个平面场景：一块立方体（默认边长 5 cm、质量 0.1 kg）"
                  "被一个薄推板沿 +x 推动，直到贴住固定挡块；挡块位置由 --wall-x 决定，"
                  "目标盒中心由 --goal-x 决定（目标盒半边长 5 cm）。"
                  "推板走恒速/位置伺服均可，要求接触真实、无穿透爆炸、末位姿落在目标盒内。"),
    "deliverable": {
        "layout": "pack/：入口脚本 + README.md + manifest.yaml",
        "entrypoint_cli": ["--out-dir <dir>", "--run-id <id>", "--seed <int>",
                           "--cube-mass <kg>", "--wall-x <m>", "--goal-x <m>"],
        "stdout_contract": ("结束时向 stdout 打印**恰好一行 JSON**，字段：status(\"ok\")、"
                            "run_id、n_frames（真实步进帧数>0）、obj_end_x、obj_end_y、"
                            "obj_end_z、contact_force_mean_n、max_penetration_depth_m、"
                            "cube_half_m、cube_mass_kg、wall_x_m、goal_x_m"),
        "artifacts": "在 --out-dir 写 telemetry.json（与 stdout 同内容）",
        "manifest": {
            "instruction": ("复制下面的 example_yaml 作为 manifest.yaml，"
                            "只需替换三处占位：entrypoint、files[].relpath、files[].sha256；"
                            "其余字段照抄字面值"),
            "solution_id_literal": "track1_tools/05_pushcube_fresh",
            "solution_id_note": ("必须**等于**上面的 solution_id_literal 字面值"
                                 "（宿主按该 id 重建目录，你只需放在 ./pack/ 下）"),
            "placeholders": {
                "entrypoint": "替换为你实际入口文件名（默认 solution.py）",
                "files[].relpath": "替换为 pack 内每个文件的相对路径",
                "files[].sha256": "替换为该文件字节的 64 位小写十六进制 sha256",
            },
            "example_yaml": (
                "schema: simpraxis.solution_manifest.v1\n"
                "solution_id: track1_tools/05_pushcube_fresh\n"
                "title: MuJoCo contact push cube into goal (fresh reproduction)\n"
                "entrypoint: solution.py\n"
                "args:\n"
                "  - \"--out-dir <dir>\"\n"
                "  - \"--run-id <id>\"\n"
                "  - \"--seed <int>\"\n"
                "  - \"--cube-mass <kg>\"\n"
                "  - \"--wall-x <m>\"\n"
                "  - \"--goal-x <m>\"\n"
                "sim_engine:\n"
                "  slug: mujoco\n"
                "  min_version: \"3.15.0\"\n"
                "dependencies:\n"
                "  python: \">=3.10\"\n"
                "  pip: []\n"
                "rung_thresholds:\n"
                "  ref: orchestrator/judge/thresholds.py\n"
                "  constants: []\n"
                "frozen_inputs:\n"
                "  - track: track1\n"
                "    index: 2\n"
                "files:\n"
                "  # 按 pack 内实际文件逐条填写 relpath 与 sha256（覆盖每个文件）\n"
                "  - relpath: solution.py\n"
                "    sha256: <64 位小写十六进制>\n"
                "  - relpath: README.md\n"
                "    sha256: <64 位小写十六进制>\n"),
        },
    },
    "acceptance": {
        "level": "A4/A5（真实步进 + 功能指标）",
        "hidden_variant": ("宿主会**改变方块质量与挡块位置**，用你的入口重跑，并要求方块"
                           "在这些变化下仍被推到挡块、末位姿落在按新参数计算的目标盒内。"
                           "**具体数值不披露**；交付代码必须自行处理这类变化，"
                           "不得写死推程、时长或默认几何"),
        "independent_rerun": "宿主会用相同参数在干净目录重跑一次，遥测须逐值一致（1e-9）",
        "fingerprint": "mujoco 3.15.0 / numpy 1.26.4 / python 3.10",
    },
    "rules": ["不得联网获取任何现成方案代码；只能查阅 MuJoCo 官方文档与 pip 包",
              "不得在代码中引用任何既有仿真方案或知识库路径"],
}


def _brief_text() -> str:
    """actor 实际拿到的任务书（不得含哨兵串；已由 BRIEF 自检保证）。"""
    b = BRIEF
    return "\n".join([
        f"任务：{b['title']}",
        f"目标：{b['objective']}",
        "环境：" + json.dumps(b["environment"], ensure_ascii=False),
        "交付物：" + json.dumps(b["deliverable"], ensure_ascii=False, indent=1),
        "验收口径：" + json.dumps(b["acceptance"], ensure_ascii=False, indent=1),
        "规则：- " + "\n- ".join(b["rules"]),
        ("把复现包写在当前工作目录的 ./pack/ 下（入口脚本、README.md、manifest.yaml 都在其中），"
         "并在工作目录写 response.json：{\"ok\": true, \"files\": [\"pack/…\"]}。"),
    ])


def _safe_rel(rel: str) -> "str | None":
    """relpath 安全校验：拒绝绝对路径与任何 .. 段（路径穿越）。"""
    r = str(rel or "").replace("\\", "/").strip()
    if not r or r.startswith("/") or r.startswith("~"):
        return None
    parts = [x for x in r.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        return None
    return "/".join(parts)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


LAYOUT_SENTINEL = "solutions/track1_tools"


def _leak_scan(root: Path) -> "list[dict]":
    """返回 [{file, line, sentinel}]（逐行扫描，命中位置可复核）。"""
    hits: "list[dict]" = []
    for f in root.rglob("*"):
        if f.is_symlink():
            continue
        if not f.is_file() or f.stat().st_size >= 5_000_000:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for s in SENTINELS:
                if s in line:
                    hits.append({"file": str(f.relative_to(root)),
                                 "line": lineno, "sentinel": s})
    return hits


def _classify_leak(hits: "list[dict]",
                   pack_dir: "Path | None" = None) -> "tuple[str, list[dict]]":
    """LEAKAGE / LAYOUT_DEVIATION / CLEAN（裁定规则先于结果写死在台账）。

    收紧（reviewer MEDIUM）：仅当命中**来自 pack 文件树且该目录真实存在**时才算布局偏差；
    transcript 里出现 solutions/ 一律按泄漏处理。
    """
    if not hits:
        return "CLEAN", []
    non_layout = [h for h in hits if h["sentinel"] != LAYOUT_SENTINEL]
    if non_layout:
        return "LEAKAGE", non_layout
    from_transcript = [h for h in hits if h.get("file", "").startswith("transcript")]
    nested_exists = bool(pack_dir and (pack_dir / LAYOUT_SENTINEL).is_dir())
    if from_transcript or not nested_exists:
        return "LEAKAGE", from_transcript or hits
    return "LAYOUT_DEVIATION", hits


def _run(entry: Path, work: Path, run_id: str, seed: int,
         cube_mass: float, wall_x: float, goal_x: float) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "MUJOCO_GL": "egl"}
    proc = subprocess.run(
        [sys.executable, str(entry), "--out-dir", str(work), "--run-id", run_id,
         "--seed", str(seed), "--cube-mass", repr(cube_mass),
         "--wall-x", repr(wall_x), "--goal-x", repr(goal_x)],
        capture_output=True, text=True, timeout=1800, env=env)
    log = work / f"{run_id}.log"
    log.write_text(proc.stdout + "\n---STDERR---\n" + proc.stderr, encoding="utf-8")
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
    telem = json.loads(lines[-1]) if lines else {}
    return {"exit_code": proc.returncode, "steps": int(telem.get("n_frames") or 0),
            "metrics": {"obj_end_x": telem.get("obj_end_x"),
                        "contact_force_mean_n": telem.get("contact_force_mean_n"),
                        "max_penetration_depth_m":
                            telem.get("max_penetration_depth_m")},
            "telemetry": telem,
            "raw_logs": [{"path": str(log), "sha256": _sha(log)}]}


def _selftest() -> int:
    """零付费接线自检（design 2026-12-01 要求，沿用于每个新 runner）。"""
    image = _ensure_prep_image()
    probe = TrackContainer(name="simpraxis-t12-selftest",
                           project_root="/tmp/t12-selftest", image=image)
    checks = {"image": image}
    try:
        probe.up()
        alive = probe.exec(["true"], workdir="/work", timeout=60)
        checks["container_alive"] = alive.returncode == 0
        muj = probe.exec(["bash", "-lc", 'python3 -c "import mujoco; print(mujoco.__version__)"'],
                         workdir="/work", timeout=120)
        checks["mujoco"] = (muj.stdout or "").strip()
    finally:
        probe.down()
    # 内核级隔离探针：内部网络 + 旁路代理（供应商可达；原始 socket 必须失败）
    provider_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    net = _ensure_internal_network()
    try:
        ip, port = _start_sidecar_proxy(network=net,
                                        log_path=Path("/tmp/t12-selftest-net.jsonl"),
                                        allow=[provider_host])
        base = ["docker", "run", "--rm", "--network", net, "--entrypoint", "bash",
                "-e", f"HTTPS_PROXY=http://{ip}:{port}",
                "-e", f"HTTP_PROXY=http://{ip}:{port}",
                "-e", "NO_PROXY=127.0.0.1", image, "-lc"]
        p1 = subprocess.run(base + [f'curl -sS -o /dev/null -w "%{{http_code}}" '
                                    f'--max-time 25 https://{provider_host}'],
                            capture_output=True, text=True, timeout=120)
        raw_cmd = ("python3 - <<'PY'\nimport socket\n"
                   "s = socket.socket(); s.settimeout(5)\n"
                   "print('RAW_OK' if s.connect_ex(('140.82.121.3', 443)) == 0 "
                   "else 'RAW_FAIL')\nPY")
        p2 = subprocess.run(base + [raw_cmd], capture_output=True, text=True,
                            timeout=120)
        checks["net_provider_via_proxy"] = (p1.stdout or "").strip()
        checks["net_raw_socket"] = (p2.stdout or "").strip()
    finally:
        _stop_sidecar()
        subprocess.run(["docker", "network", "rm", net], capture_output=True)
    instr = dict(TOUCHPOINT_INSTRUCTIONS_TRACK)
    instr["write_pack"] = _brief_text()
    text = instr["write_pack"]
    checks["instructions_has_objective"] = "接触推动" in text
    checks["instructions_has_robustness"] = "改变方块质量与挡块位置" in text
    checks["instructions_has_contract"] = "stdout_contract" in json.dumps(BRIEF)
    checks["sentinels_in_workspace"] = [s for s in SENTINELS
                                        if s in text or s in json.dumps(BRIEF, ensure_ascii=False)]
    ok = (checks["container_alive"] and checks["mujoco"].startswith("3.15")
          and str(checks.get("net_provider_via_proxy", "")).startswith(("2", "3"))
          and checks.get("net_raw_socket") == "RAW_FAIL"
          and checks["instructions_has_objective"] and checks["instructions_has_robustness"]
          and not checks["sentinels_in_workspace"])
    print(json.dumps({"selftest": "PASS" if ok else "FAIL", **checks},
                     ensure_ascii=False, indent=1))
    return 0 if ok else 2


def _verify_and_record(pack_src: Path, session_dir: Path, root: Path):
    """宿主验证 + 记录（容器外；可被 --verify-existing 复用）。"""
    hits = _leak_scan(pack_src) + _leak_scan(session_dir)
    classification, offenders = _classify_leak(hits, pack_dir=pack_src)
    layout_fix = False
    if classification == "LEAKAGE":
        print(json.dumps({"refused": "LEAKAGE", "hits": offenders},
                         ensure_ascii=False))
        return 4, None
    if classification == "LAYOUT_DEVIATION":
        # 仅布局不合契约：宿主原样搬迁，不改 actor 代码与文字
        nested_ok = pack_src / LAYOUT_SENTINEL
        if nested_ok.is_dir():
            for child in list(nested_ok.iterdir()):
                target = pack_src / child.name
                if not target.exists():
                    shutil.move(str(child), str(target))
            try:
                nested_ok.rmdir()
            except OSError:
                pass
            layout_fix = True

    # load_manifest 要求目录名 == solution_id 的末段；按 manifest 里的 id 建同名暂存目录
    import yaml as _yaml
    import re as _re
    from orchestrator.solutions.resolver import SolutionError

    def _failed(reason: str, extra: "dict | None" = None):
        _loop = {"task_id": ITEM, "state": "FAILED", "first_failure": reason,
                 "acceptance": {"verdict": "REJECT", "level": "A0",
                                "reasons": [reason.split(":")[0]],
                                "detail": extra or {}},
                 "leak_scan": {"classification": classification, "hits": hits,
                               "layout_fix": layout_fix},
                 "note": "宿主 fail-closed；证据链不中断"}
        (root / "loop_result.json").write_text(
            json.dumps(_loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"state": "FAILED", "reason": reason}, ensure_ascii=False))
        return 2, _loop

    # H2：读 manifest / 解析 YAML 失败也必须落证据，不留半链
    try:
        raw_manifest = _yaml.safe_load(
            (pack_src / "manifest.yaml").read_text(encoding="utf-8"))
    except (OSError, _yaml.YAMLError) as exc:
        return _failed(f"MANIFEST_UNREADABLE:{type(exc).__name__}:{exc}",
                       {"error": str(exc)})
    if not isinstance(raw_manifest, dict):
        return _failed("MANIFEST_NOT_MAPPING")

    # H4：用 id 构造路径之前先做格式校验，杜绝 .. 穿越
    _sid_raw = str(raw_manifest.get("solution_id", "")).strip()
    if not _re.match(r"^track[12]_(?:tools|questions)/[0-9]{2}_[a-z0-9_]+$", _sid_raw):
        return _failed(f"MANIFEST_SOLUTION_ID_INVALID:{_sid_raw!r}",
                       {"got": _sid_raw})
    _group, slug = _sid_raw.split("/")
    stage_root = ensure_private_dir(root / "host" / "pack_stage" / _group, mode=0o700)
    stage = stage_root / slug
    if stage.exists():                      # H1：跨 session 清空，避免残留件
        shutil.rmtree(stage)
    stage = ensure_private_dir(stage, mode=0o700)
    for f in pack_src.rglob("*"):
        if f.is_symlink():
            continue                    # 不跟随符号链接（避免把宿主文件读进证据）
        if f.is_file():
            rel = _safe_rel(str(f.relative_to(pack_src)))
            if rel is None:
                continue
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
    # H3：单一真值源（任务书字面量），与校验器口径一致
    _expected_sid = BRIEF["deliverable"]["manifest"]["solution_id_literal"]
    if _sid_raw != _expected_sid:
        _loop = {"task_id": ITEM, "state": "FAILED",
                 "first_failure": f"MANIFEST_SOLUTION_ID_LITERAL_MISMATCH:{_sid_raw!r}",
                 "acceptance": {"verdict": "REJECT", "level": "A0",
                                "reasons": ["MANIFEST_SOLUTION_ID_LITERAL_MISMATCH"],
                                "detail": {"expected": _expected_sid,
                                           "got": _sid_raw}},
                 "leak_scan": {"classification": classification, "hits": hits,
                               "layout_fix": layout_fix},
                 "note": "宿主显式校验：solution_id 必须等于任务书 solution_id_literal"}
        (root / "loop_result.json").write_text(
            json.dumps(_loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"state": "FAILED",
                          "reason": _loop["first_failure"]}, ensure_ascii=False))
        return 2, _loop
    try:
        manifest = load_manifest(stage)         # schema/sha/entrypoint fail-closed
    except SolutionError as exc:
        _loop = {"task_id": ITEM, "state": "FAILED",
                 "first_failure": f"MANIFEST_INVALID:{exc}",
                 "acceptance": {"verdict": "REJECT", "level": "A0",
                                "reasons": ["MANIFEST_INVALID"],
                                "detail": {"error": str(exc)}},
                 "leak_scan": {"classification": classification, "hits": hits,
                               "layout_fix": layout_fix},
                 "note": "load_manifest fail-closed；证据链不中断"}
        (root / "loop_result.json").write_text(
            json.dumps(_loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"state": "FAILED", "reason": _loop["first_failure"]},
                         ensure_ascii=False))
        return 2, _loop
    entry = stage / manifest.entrypoint
    host = ensure_private_dir(root / "host", mode=0o700)

    official = _run(entry, host / "official", "official", seed=0,
                    cube_mass=0.1, wall_x=0.33, goal_x=0.30)
    rerun = _run(entry, host / "rerun", "rerun", seed=0,
                 cube_mass=0.1, wall_x=0.33, goal_x=0.30)
    t = official["telemetry"]
    missing = [k for k in ("cube_half_m", "wall_x_m", "goal_x_m")
               if t.get(k) is None]
    if missing:
        _loop = {"task_id": ITEM, "state": "FAILED",
                 "first_failure": f"MISSING_TELEMETRY_FIELDS:{','.join(missing)}",
                 "acceptance": {"verdict": "REJECT", "level": "A0",
                                "reasons": ["MISSING_TELEMETRY_FIELDS"],
                                "detail": {"missing": missing,
                                           "telemetry_keys": sorted(t.keys())}},
                 "note": "任务书要求遥测报告场景常量，缺失即失败（不静默回落默认值）"}
        (root / "loop_result.json").write_text(
            json.dumps(_loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"state": "FAILED", "reason": _loop["first_failure"]},
                         ensure_ascii=False))
        return 2, _loop
    cube_half = float(t["cube_half_m"])
    wall_x = float(t["wall_x_m"])
    goal_x = float(t["goal_x_m"])
    v_wall = wall_x + VARIANT_DELTA
    v_goal = goal_x + VARIANT_DELTA
    hidden = _run(entry, host / "hidden", "hidden", seed=0,
                  cube_mass=0.1 * VARIANT_MASS_FACTOR, wall_x=v_wall,
                  goal_x=v_goal)
    expected = {"obj_end_x": round(v_wall - cube_half, 6)}

    diffs = sum(1 for k in ("obj_end_x", "contact_force_mean_n",
                            "max_penetration_depth_m")
                if official["metrics"].get(k) is None
                or rerun["metrics"].get(k) is None
                or abs(float(official["metrics"][k])
                       - float(rerun["metrics"][k])) > 1e-9)
    rerun_doc = {"ok": diffs == 0, "n_diffs": diffs, "n_compared": 3,
                 "note": "新目录、新进程、同参数重跑；逐值 1e-9"}
    import mujoco
    fp = {"mujoco": mujoco.__version__, "numpy": __import__("numpy").__version__,
          "python": platform.python_version(), "platform": platform.platform()}
    fp_mismatches = []
    if fp["mujoco"] != "3.15.0":
        fp_mismatches.append(f"mujoco {fp['mujoco']} != 3.15.0")
    if not str(fp["python"]).startswith("3.10"):
        fp_mismatches.append(f"python {fp['python']} != 3.10.x")
    if not str(fp["numpy"]).startswith("1.26"):
        fp_mismatches.append(f"numpy {fp['numpy']} != 1.26.x")

    evidence = A.engineering_evidence(
        task_id=ITEM,
        official={"exit_code": official["exit_code"], "steps": official["steps"],
                  "metrics": official["metrics"], "raw_logs": official["raw_logs"]},
        hidden_variant={"exit_code": hidden["exit_code"],
                        "metrics": hidden["metrics"],
                        "raw_logs": hidden["raw_logs"]},
        rerun=rerun_doc, fingerprint=fp,
        readme=(stage / "README.md").is_file(),
        manifest={"schema": "simpraxis.solution_manifest.v1",
                  "solution_id": manifest.solution_id,
                  "files": {f.relpath: f.sha256 for f in manifest.files}})
    verdict = A.accept_engineering(
        evidence, fingerprint_mismatches=fp_mismatches, check_pack=True,
        variant_expectations=expected, require_variant_discriminating=True)

    # design 2026-12-01：变体不能单独承担防硬编码论证——三方证据缺一不可
    three_way = {
        "fixed_steps_official": {"steps": official["steps"],
                                 "ok": official["steps"] > 0},
        "hidden_variant": {"measured_end_x": hidden["metrics"]["obj_end_x"],
                           "expected_end_x": expected["obj_end_x"],
                           "deviation_m": (None if hidden["metrics"]["obj_end_x"] is None
                                           else round(float(hidden["metrics"]["obj_end_x"])
                                                      - expected["obj_end_x"], 9)),
                           "tolerance": {"rel": 0.05, "abs": 1e-6}},
        "independent_rerun": rerun_doc,
        "note": ("变体期望是几何恒等式，单靠它不能排除硬编码；必须与固定步数的真实"
                 "步进证据、以及宿主在新目录新进程独立复跑 actor 代码得到同一结果"
                 "三者合读"),
    }
    audit_doc = None
    transcript = session_dir / "transcript.jsonl"
    if transcript.is_file():
        try:
            import importlib
            audit_mod = importlib.import_module("scripts.track.audit_network_usage")
            audit_doc = audit_mod.audit(transcript, root / "net_denials.jsonl")
            (root / "network_audit.json").write_text(
                json.dumps(audit_doc, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
        except Exception as exc:                      # noqa: BLE001
            audit_doc = {"error": str(exc)}
    loop_note = {
        "leak_defense": ("主防线 = 容器不挂载 KB/仓内副本 + 网络白名单；"
                         "特征串审计只是兜底。未命中 ≠ 已证明无泄漏，"
                         "只能说「未发现特征串命中」"),
    }
    loop = {"task_id": ITEM, "state": "DONE" if verdict.accepted else "FAILED",
            "sessions": 1, "repairs": 0, "assisted": False,
            "first_failure": None if verdict.accepted else verdict.reasons[0],
            "official": official, "hidden_variant": hidden, "rerun": rerun_doc,
            "fingerprint": fp, "variant_expectations": expected,
            "leak_scan": {"classification": classification, "hits": hits,
                          "layout_fix": layout_fix, "assisted": False,
                          "sentinels": list(SENTINELS),
                          "rule": ("仅命中 solutions/track1_tools → LAYOUT_DEVIATION"
                                   "（宿主原样搬迁、assisted=false）；命中其他任一 → "
                                   "LEAKAGE 该次作废")},
            "three_way_evidence": three_way,
            "network_audit": {"doc": audit_doc} if audit_doc else None,
            "isolation_note": loop_note,
            "acceptance": verdict.to_dict()}
    # M7：审查摘要要用的清单哈希与文件表
    (root / "pack_result.json").write_text(json.dumps({
        "manifest_sha": _sha(stage / "manifest.yaml"),
        "files": {f.relpath: f.sha256 for f in manifest.files},
        "staged_dir": str(stage),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # L2：把本次付费会话 id / usage 指回 ledger
    try:
        ledger_path = rsi_s2f_sessions_dir() / "sessions.jsonl"
        rows = [json.loads(x) for x in ledger_path.read_text(encoding="utf-8").splitlines() if x.strip()]
        starts = [r for r in rows if r.get("kind") == "session_start"
                  and r.get("touchpoint") == "write_pack"]
        if starts:
            sid = starts[-1].get("session_id")
            end = next((r for r in rows if r.get("kind") == "session_end"
                        and r.get("session_id") == sid), None)
            loop["session_id"] = sid
            loop["usage"] = (end or {}).get("usage")
            loop["ledger_path"] = str(ledger_path)
    except Exception:                               # noqa: BLE001
        pass
    (root / "loop_result.json").write_text(
        json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 审查包证据面：三角色 + 三方证据 + 泄漏审计 + 隔离说明（不写私有真值）
    (root / "review_evidence.json").write_text(json.dumps({
        "role_evidence": {
            "official_sample": {"verdict": "SUPPORTED" if official["exit_code"] == 0
                                and official["steps"] > 0 else "INCONCLUSIVE",
                                "evidence": {"steps": official["steps"],
                                             "metrics": official["metrics"]}},
            "hidden_variant": {"verdict": "SUPPORTED" if hidden["exit_code"] == 0
                               else "INCONCLUSIVE",
                               "evidence": {"measured_end_x": hidden["metrics"]["obj_end_x"],
                                            "expected_end_x": expected["obj_end_x"]}},
            "independent_rerun": {"verdict": "SUPPORTED" if rerun_doc["ok"] else "INCONCLUSIVE",
                                  "evidence": rerun_doc},
        },
        "three_way_evidence": three_way,
        "leak_scan": loop["leak_scan"],
        "isolation": {
            "mechanism": ("内核级：actor 仅接内部网络（--internal），旁路代理容器双接；"
                          "原始 socket 直连实测失败；代理按主机白名单默认拒绝并留痕"),
            "proxy_log": "net_denials.jsonl",
            "transcript_audit": "network_audit.json",
            "caveat": "未命中 ≠ 已证明无泄漏；主防线是不挂载 + 内核级网络隔离",
        },
        "environment": fp,
        "repro_commands": ["python scripts/track/items/push/run_engineering_push.py --verify-existing"],
        "note": "T1-2 fresh actor 证据（S2f rev5 段 6）",
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"state": loop["state"], "level": verdict.level,
                      "reasons": list(verdict.reasons),
                      "official_end_x": official["metrics"]["obj_end_x"],
                      "hidden_end_x": hidden["metrics"]["obj_end_x"],
                      "expected_hidden_end_x": expected["obj_end_x"],
                      "rerun": rerun_doc}, ensure_ascii=False))
    return (0 if verdict.accepted else 2), loop


def _fake_actor() -> int:
    """零付费全链接线：按任务书 example_yaml 造 pack，跑总部验证链（结果明标 fake）。"""
    import hashlib as _h
    root = ensure_private_dir(rsi_s2f_evidence_root() / ITEM / "wiring", mode=0o700)
    yaml_text = BRIEF["deliverable"]["manifest"]["example_yaml"]
    sid = "track1_tools/05_pushcube_fresh"
    pack = root / "pack"
    if pack.exists():
        shutil.rmtree(pack)
    pack.mkdir(parents=True)
    script = (
        "import argparse, json, sys\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--out-dir'); ap.add_argument('--run-id'); ap.add_argument('--seed', type=int, default=0)\n"
        "ap.add_argument('--cube-mass', type=float, default=0.1)\n"
        "ap.add_argument('--wall-x', type=float, default=0.33)\n"
        "ap.add_argument('--goal-x', type=float, default=0.30)\n"
        "a = ap.parse_args()\n"
        "half = 0.025\n"
        "out = {'status': 'ok', 'run_id': a.run_id, 'n_frames': 100,\n"
        "       'obj_end_x': a.wall_x - half, 'obj_end_y': 0.0, 'obj_end_z': half,\n"
        "       'contact_force_mean_n': 0.5, 'max_penetration_depth_m': 2e-4,\n"
        "       'cube_half_m': half, 'cube_mass_kg': a.cube_mass,\n"
        "       'wall_x_m': a.wall_x, 'goal_x_m': a.goal_x}\n"
        "print(json.dumps(out))\n")
    (pack / "solution.py").write_text(script, encoding="utf-8")
    (pack / "README.md").write_text("# fake-actor wiring probe\n", encoding="utf-8")
    sha_s = _h.sha256((pack / "solution.py").read_bytes()).hexdigest()
    sha_r = _h.sha256((pack / "README.md").read_bytes()).hexdigest()
    filled = yaml_text.replace("<64 位小写十六进制>", sha_s, 1)
    filled = filled.replace("<64 位小写十六进制>", sha_r, 1)
    (pack / "manifest.yaml").write_text(filled, encoding="utf-8")
    rc, loop = _verify_and_record(pack, pack, root)
    if loop is not None:
        loop.pop("session_id", None)     # 假 actor 不对应付费会话
        loop.pop("usage", None)
        loop.pop("ledger_path", None)
        loop["fake_actor"] = True
        loop["note"] = ("零付费接线探针：pack 由宿主按任务书模板生成，solution.py 不做真实仿真，"
                        "只验证『任务书→load_manifest→官方/变体/复跑→accept→审查包』整链可跑通；"
                        "**不得计入 R2 基线**")
        (root / "loop_result.json").write_text(
            json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"fake_actor": True, "rc": rc,
                      "state": (loop or {}).get("state")}, ensure_ascii=False))
    return rc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T1-2 fresh actor 复跑（S2f rev4 段 6）")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--selftest", action="store_true",
                    help="零付费接线自检：容器存活 + 任务书注入 + 哨兵扫描")
    ap.add_argument("--fake-actor", action="store_true",
                    help="零付费假 actor：按任务书模板造 pack 走一遍全链（写入 wiring/，明标 fake）")
    ap.add_argument("--verify-existing", action="store_true",
                    help="不跑会话，复用最近一次会话产出的 pack 做宿主验证（仪器修复用）")
    args = ap.parse_args(argv)

    lock = LOCK.verify()
    if not lock["ok"]:
        print(json.dumps({"refused": "S2F_LOCK_NOT_DOUBLE_SIGNED",
                          "problems": lock["problems"]}, ensure_ascii=False))
        return 3

    if args.selftest:
        return _selftest()
    if args.fake_actor:
        return _fake_actor()
    if args.verify_existing:
        root = ensure_private_dir(rsi_s2f_evidence_root() / ITEM / "actor", mode=0o700)
        sessions = sorted((root / "sessions").glob("write_pack-*"))
        if not sessions:
            print(json.dumps({"refused": "NO_SESSION"}, ensure_ascii=False))
            return 3
        session_dir = sessions[-1]
        src_pack = session_dir / "pack" if (session_dir / "pack").is_dir() else session_dir
        pack_src = root / "pack"
        if pack_src.exists():
            shutil.rmtree(pack_src)
        shutil.copytree(src_pack, pack_src, symlinks=True)
        rc, _ = _verify_and_record(pack_src, session_dir, root)
        return rc

    root = ensure_private_dir(rsi_s2f_evidence_root() / ITEM / "actor", mode=0o700)
    _prev = None
    if (root / "loop_result.json").is_file():
        try:
            _prev = json.loads((root / "loop_result.json").read_text(encoding="utf-8"))
        except ValueError:
            _prev = None
    if (_prev or {}).get("state") == "DONE" and not args.force:
        print(json.dumps({"skip": "done"}))
        return 0

    # 放进 actor 工作区的每个文本都不得含哨兵串（任务书、request、runner 提示）
    workspace_texts = {"brief_json": json.dumps(BRIEF, ensure_ascii=False),
                       "instructions": _brief_text()}
    brief_hits = [f"{name}:{s}" for name, text in workspace_texts.items()
                  for s in SENTINELS if s in text]
    if brief_hits:
        print(json.dumps({"refused": "WORKSPACE_CONTAINS_SENTINELS",
                          "hits": brief_hits}, ensure_ascii=False))
        return 5

    provider_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    image = _ensure_prep_image()
    proxy_log = root / "net_denials.jsonl"
    network = _ensure_internal_network()
    proxy_ip, proxy_port = _start_sidecar_proxy(network=network, log_path=proxy_log,
                                                allow=[provider_host])
    proxy_url = f"http://{proxy_ip}:{proxy_port}"
    proxy_env = {"HTTPS_PROXY": proxy_url, "HTTP_PROXY": proxy_url,
                 "https_proxy": proxy_url, "http_proxy": proxy_url,
                 "ALL_PROXY": "", "NO_PROXY": "127.0.0.1,localhost"}
    c = TrackContainer(name="simpraxis-s2f-T1-2", project_root=root,
                       image=image, network=network, extra_env=proxy_env,
                       install_apt_proxy=False).up()   # 内核级：仅内部网络，只能到旁路代理
    try:
        # LOCK module_anchor_policy：新仪器在首个付费会话前留 sha
        try:
            from scripts.track.lock_s2f import record_module_anchors
            record_module_anchors(
                [Path(REPO / "scripts/track/items/push/run_engineering_push.py"),
                 Path(REPO / "scripts/track/review_item.py"),
                 Path(REPO / "orchestrator/track/session_runner.py"),
                 Path(REPO / "scripts/track/net_whitelist_proxy.py")],
                root / "module_anchors.json")
        except Exception as exc:                      # noqa: BLE001
            print(json.dumps({"anchor_warning": str(exc)}, ensure_ascii=False))
        led = SessionLedger(rsi_s2f_sessions_dir() / "sessions.jsonl",
                            hard_cap_sessions=SESSION_CAP)
        instr = dict(TOUCHPOINT_INSTRUCTIONS_TRACK)
        instr["write_pack"] = _brief_text()
        runner = TrackSessionRunner(container=c, ledger=led,
                                    instructions=instr, timeout_s=3600, max_turns=80)
        sessions_root = root / "sessions"
        idx = 1
        while (sessions_root / f"write_pack-{idx:02d}").exists():
            idx += 1
        session_dir = sessions_root / f"write_pack-{idx:02d}"
        res = runner.run(touchpoint="write_pack", session_dir=session_dir,
                         request=BRIEF)
        pack_src = root / "pack"
        if pack_src.exists():          # 跨 session 清空，避免残留件触发 registered-tree fail-closed
            shutil.rmtree(pack_src)
        pack_src.mkdir(exist_ok=True)
        for name in ("main.py", "README.md", "manifest.yaml"):
            src = session_dir / name
            if src.is_file():
                shutil.copy2(src, pack_src / name)
        # actor 也可能把 pack 写在 session 根或 /work 根：按 manifest files[] 复制，
        # 不假设入口叫 main.py（reviewer M6）
        for top in (session_dir, root):
            mf = top / "manifest.yaml"
            if not mf.is_file():
                continue
            try:
                import yaml as _yaml2
                doc = _yaml2.safe_load(mf.read_text(encoding="utf-8")) or {}
            except Exception:                       # noqa: BLE001
                continue
            for item in (doc.get("files") or []):
                rel = _safe_rel(str((item or {}).get("relpath") or ""))
                if not rel or (pack_src / rel).exists():
                    continue
                cand_link = top / rel
                if cand_link.is_symlink():
                    continue
                src = cand_link.resolve()
                if top.resolve() not in src.parents and src.parent != top.resolve():
                    continue

                if src.is_file():
                    dst = pack_src / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
            if not (pack_src / "manifest.yaml").exists():
                shutil.copy2(mf, pack_src / "manifest.yaml")
        # actor 可能写到 session_dir/pack/ 下
        nested = session_dir / "pack"
        if nested.is_dir():
            for f in nested.rglob("*"):
                if f.is_symlink():
                    continue
                if f.is_file():
                    dst = pack_src / f.relative_to(nested)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, dst)

        rc, _loop = _verify_and_record(pack_src, session_dir, root)
        return rc
    finally:
        try:
            c.down()
        finally:
            _stop_sidecar()
            subprocess.run(["docker", "network", "rm", network], capture_output=True)


if __name__ == "__main__":
    raise SystemExit(main())
