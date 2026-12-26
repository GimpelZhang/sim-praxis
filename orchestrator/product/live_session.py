"""B 批通用真实运行接线（SimPraxis 1.1）：隔离容器会话 + 看门狗 + 只读沙箱验证器。

- 真实会话复用 V1 已验方案 A：宿主侧鉴权 sidecar 代理 + 内部 Docker 网络；
  容器级 env 零凭据，claude 只拿代理 URL + 占位 token；真凭据仅在宿主侧。
- 长会话由既有 ``orchestrator.common.watched``（run-watched + watch-loop +
  toucher）托管，死亡/静默双签名落证据；``run_watched_command`` 需显式
  watchdog/ledger/pause 路径，无旧 phase 缺省。
- 设计会话产出的 verifier 视为不受信代码：只在一次性无网络容器里执行，
  ``--read-only``、只读挂载验证器与清理后的求解工作区副本、输出从 stdout
  解析；隐藏输入只进验证器容器，不进求解会话。
- 通用接线不包含任何题目专属内容（任务契约/验收方案/隐测属任务包）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import types
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from orchestrator.product import session_launch as SL
from orchestrator.product import tool_witness as TW
from orchestrator.product.errors import ProductError
from orchestrator.product.platform_profile import prepare_platform_runtime
from orchestrator.product.watchdog_adapter import run_watched_command

DEFAULT_IMAGE = "simpraxis/track-base:t12-mujoco315"
SIDECAR_IMAGE = "sim-praxis/track-base:1"
INTERNAL_NET = "simpraxis-s2e1-int"
INTERNAL_SUBNET = "172.31.244.0/24"
REPO_ROOT = Path(__file__).resolve().parents[2]

#: 用户 2026-12-20 授权（design 转达）：轮次上限 80→120，仅解绑过早的轮次截断；
#: 会话超时/活动时间预算不变。末 6 轮由宿主 hook 注入收尾打包指令。
DEFAULT_MAX_TURNS = 120
DEFAULT_WRAPUP_RESERVE_TURNS = 6
MAX_TURNS_AUTHORIZATION = (
    "用户 2026-12-20 批准（design 转达）：轮次上限 80→120；"
    "会话超时/活动时间预算不变；末 6 轮预留强制收尾打包")


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_internal_network() -> str:
    probe = subprocess.run(["docker", "network", "inspect", INTERNAL_NET],
                           capture_output=True, text=True)
    if probe.returncode == 0:
        return INTERNAL_NET
    made = subprocess.run(["docker", "network", "create", INTERNAL_NET,
                           "--internal", "--subnet", INTERNAL_SUBNET],
                          capture_output=True, text=True)
    if made.returncode != 0:
        raise ProductError("INTERNAL_NETWORK_FAILED",
                           (made.stderr or "")[-300:])
    return INTERNAL_NET


def loopback_proxy() -> str:
    for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        val = os.environ.get(key) or ""
        if val.startswith("http://127.0.0.1:") or \
                val.startswith("http://localhost:"):
            return val.split("//", 1)[1].rstrip("/")
    return ""


def _creds() -> tuple[str, str]:
    auth = os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""
    key = os.environ.get("ANTHROPIC_API_KEY") or ""
    if auth:
        return auth, "bearer"
    if key:
        return key, "x-api-key"
    return "", "bearer"


def _write_inputs(workspace: Path, input_files: Mapping[str, str]) -> None:
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(workspace, 0o700)
    inp = workspace / "input"
    if inp.exists():
        for p in sorted([inp, *inp.rglob("*")],
                        key=lambda x: len(x.parts), reverse=True):
            try:
                p.chmod(0o700 if p.is_dir() else 0o600)
            except OSError:
                pass
        shutil.rmtree(inp)
    inp.mkdir(parents=True, exist_ok=True, mode=0o700)
    for rel, text in input_files.items():
        if not rel or rel.startswith("/") or ".." in Path(rel).parts:
            raise ProductError("BAD_INPUT_PATH", rel)
        p = inp / rel
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        p.write_text(str(text), encoding="utf-8")
        p.chmod(0o444)
    for d in sorted((p for p in [inp, *inp.rglob("*")] if p.is_dir()),
                    key=lambda p: len(p.parts), reverse=True):
        try:
            d.chmod(0o555)
        except OSError:
            pass


def _proxy_stats(log_dir: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for f in sorted(log_dir.glob("*_auth_proxy.jsonl")):
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    allow = [r for r in rows if r.get("decision") == "allow"]
    deny = [r for r in rows if r.get("decision") == "deny"]
    return {"lines": len(rows), "allow": len(allow), "deny": len(deny),
            "deny_reasons": [r.get("reason") for r in deny[:10]],
            "statuses": [r.get("status") for r in allow[:20]]}


@dataclass
class LiveSessionSpec:
    session_id: str
    task_id: str
    phase: str
    workspace: Path
    prompt: str
    input_files: dict[str, str]
    evidence_root: Path
    timeout_s: int = 1800
    max_turns: int = DEFAULT_MAX_TURNS
    wrapup_reserve_turns: int = DEFAULT_WRAPUP_RESERVE_TURNS
    allowed_tools: str = "Bash,Read,Write,Edit"
    image: str = DEFAULT_IMAGE
    platform_profile: "str | None" = None
    model: str | None = None
    gpus: bool = True
    silence_s: int = 600


@dataclass
class LiveSessionResult:
    session_id: str
    task_id: str
    phase: str
    ok: bool
    rc: int | None
    timed_out: bool
    elapsed_s: float
    stdout_path: str
    stderr_path: str
    transcript: str
    watchdog: dict[str, Any] = field(default_factory=dict)
    proxy_stats: dict[str, Any] = field(default_factory=dict)
    cleanup: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def build_wrapup_hook_settings(*, max_turns: int,
                               reserve_turns: int = DEFAULT_WRAPUP_RESERVE_TURNS
                               ) -> tuple[dict[str, Any], str]:
    """宿主 PostToolUse hook：会话接近轮次上限时注入收尾打包指令。

    通过 --settings 注入，不依赖容器内文件；hook 从 stdin 读 transcript_path，
    统计 assistant 唯一 message id 数（=轮次数），在达到
    ``max_turns - reserve_turns`` 且尚未注入过时，输出 hookSpecificOutput
    additionalContext，要求用末段轮次完成契约交付物/result_summary 打包。
    """
    mt = int(max_turns)
    rs = int(reserve_turns)
    if mt <= 0 or rs < 0 or rs >= mt:
        raise ProductError("BAD_SESSION_LIMITS",
                           f"max_turns={mt} reserve_turns={rs} 非法")
    script = f"""import json, os, pathlib, sys
MAX_TURNS = {mt}
RESERVE = {rs}
THRESHOLD = MAX_TURNS - RESERVE

def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return
    tp = str(payload.get("transcript_path") or "")
    if not tp or not os.path.isfile(tp):
        return
    seen = set()
    turns = 0
    try:
        with open(tp, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("type") != "assistant":
                    continue
                msg = rec.get("message") or {{}}
                mid = msg.get("id") or rec.get("uuid") or (str(turns) + ":" + str(len(seen)))
                if mid not in seen:
                    seen.add(mid)
                    turns += 1
    except Exception:
        return
    if turns < THRESHOLD or turns >= MAX_TURNS:
        return
    sid = str(payload.get("session_id") or "unknown")
    home = pathlib.Path(os.environ.get("HOME") or "/tmp")
    try:
        home.mkdir(parents=True, exist_ok=True)
    except Exception:
        return
    statep = home / ".simpraxis_wrapup_state.json"
    try:
        state = json.loads(statep.read_text(encoding="utf-8")) if statep.is_file() else {{}}
    except Exception:
        state = {{}}
    prev = (state.get(sid) or {{}}).get("injected_turn", -1)
    if isinstance(prev, int) and prev >= turns:
        return
    remaining = MAX_TURNS - turns
    msg = (
        "【宿主收尾指令】已用到第 " + str(turns) + "/" + str(MAX_TURNS) +
        " 轮，接近轮次上限；剩余 " + str(remaining) + " 轮（末 " + str(RESERVE) +
        " 轮）专用于收尾打包：立即停止新的探索/调试/大规模实验，将现有真实产出"
        "整理为契约要求的最终交付物（如 result_summary.json、候选清单、报告、"
        "媒体/视频与复跑入口），核对文件存在/可复跑并如实写明限制，禁止伪造结果。")
    state[sid] = {{"injected_turn": turns, "max_turns": MAX_TURNS,
                     "reserve": RESERVE, "remaining": remaining}}
    try:
        statep.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True),
                          encoding="utf-8")
        with (home / ".simpraxis_wrapup_journal.jsonl").open("a", encoding="utf-8") as jf:
            jf.write(json.dumps({{"session_id": sid, "turn": turns,
                                   "max_turns": MAX_TURNS, "reserve": RESERVE,
                                   "remaining": remaining}}, ensure_ascii=False,
                                  sort_keys=True) + "\\n")
    except Exception:
        pass
    print(json.dumps({{"hookSpecificOutput": {{
        "hookEventName": "PostToolUse", "additionalContext": msg}}}},
        ensure_ascii=False))

if __name__ == "__main__":
    main()
"""
    encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
    cmd = ("python3 -c \"import base64;exec(base64.b64decode("
           f"'{encoded}'))\"")
    settings = {"hooks": {"PostToolUse": [{
        "matcher": ".*", "hooks": [{
            "type": "command", "command": cmd, "timeout": 15}]}]}}
    return settings, script


def run_live_session(spec: LiveSessionSpec) -> LiveSessionResult:
    """在隔离容器内运行一个真实 Claude Code 会话（看门狗托管；清理兜底）。"""
    model = spec.model or os.environ.get("ANTHROPIC_MODEL", "")
    base_url = os.environ.get("ANTHROPIC_BASE_URL", "")
    host = urlparse(base_url).hostname or ""
    token, auth_scheme = _creds()
    if not model or not host or not token:
        raise ProductError("LIVE_ENV_MISSING",
                           "缺 ANTHROPIC_MODEL/BASE_URL/凭据（值不回显）")
    if spec.session_id not in ("",) and any(
            c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
            for c in spec.session_id):
        raise ProductError("BAD_SESSION_ID", spec.session_id)
    ev = Path(spec.evidence_root)
    ev.mkdir(parents=True, exist_ok=True, mode=0o700)
    sess_ev = ev / "sessions"
    sess_ev.mkdir(parents=True, exist_ok=True, mode=0o700)
    wd_root = ev / "watchdog" / spec.session_id
    wd_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    ledger = wd_root / "ledger.jsonl"
    pause = wd_root / "pause_state.json"
    for p in (ledger, pause):
        if not p.exists():
            p.write_text("", encoding="utf-8")
            p.chmod(0o600)
    # 平台配置驱动的只读资产/缓存挂载 + 每会话独立可写 HOME/XDG；
    # 缺缓存/校验失败在启动任何容器前 fail-closed 阻塞。
    platform = prepare_platform_runtime(
        spec.platform_profile,
        writable_root=ev / "platform_homes" / spec.session_id,
        expected_image=spec.image)
    if spec.platform_profile:
        pr_p = sess_ev / f"{spec.session_id}_platform_runtime.json"
        pr_p.write_text(json.dumps(platform.to_dict(), ensure_ascii=False,
                                   indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
        pr_p.chmod(0o600)
    _write_inputs(Path(spec.workspace),
                  {**dict(spec.input_files), "TASK.md": spec.prompt})
    (session_view := Path(spec.workspace).parent / "input_view_placeholder")
    del session_view
    net = ensure_internal_network()
    proxy_handle = None
    container = None
    proxy_ok = False
    rc: int | None = None
    timed_out = False
    wd: dict[str, Any] = {}
    t0 = time.time()
    error = ""
    run_dir = None
    container_name = f"simpraxis-b-{spec.task_id.replace('pt-', '')[-8:]}-{spec.session_id[:20]}"
    container_name = "".join(c if c.isalnum() or c in "-_" else "-"
                             for c in container_name)[:60]
    try:
        log_dir = sess_ev / "proxy_logs"
        log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        proxy_log = log_dir / f"{spec.session_id}.jsonl"
        sidecar_name = "simpraxis-b-auth-" + uuid.uuid4().hex[:8]
        proxy_handle = SL.start_auth_sidecar_proxy(
            network=net, log_path=proxy_log,
            upstream_base_url=base_url, allow_hosts=[host],
            real_token=token, auth_scheme=auth_scheme,
            relay_script=REPO_ROOT / "scripts" / "track" / "net_relay.py",
            host_proxy_hostport=loopback_proxy(),
            proxy_script=Path(SL.__file__).resolve(),
            sidecar_name=sidecar_name, sidecar_image=SIDECAR_IMAGE)
        proxy_url = proxy_handle["proxy_url"]
        extra_env = {**platform.env,
            "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl",
            "NVIDIA_DRIVER_CAPABILITIES": "graphics,utility,compute,display",
            "PYTHONUNBUFFERED": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1"}
        hook_settings, hook_script = build_wrapup_hook_settings(
            max_turns=spec.max_turns,
            reserve_turns=spec.wrapup_reserve_turns)
        limits_doc = {
            "schema": "simpraxis.product.session_limits.v1",
            "session_id": spec.session_id,
            "max_turns": int(spec.max_turns),
            "wrapup_reserve_turns": int(spec.wrapup_reserve_turns),
            "wrapup_threshold": int(spec.max_turns) - int(
                spec.wrapup_reserve_turns),
            "turn_cap_authorization": MAX_TURNS_AUTHORIZATION,
            "wrapup_hook": {"event": "PostToolUse",
                            "script_sha256": sha256_bytes(
                                hook_script.encode("utf-8"))},
            "time_budget_note": "超时/活动时间预算不变（仅轮次上限调整）"}
        lim_p = sess_ev / f"{spec.session_id}_session_limits.json"
        lim_p.write_text(json.dumps(limits_doc, ensure_ascii=False,
                                    indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")
        lim_p.chmod(0o600)
        claude_cmd = [
            "/opt/claude", "-p", spec.prompt, "--model", model,
            "--output-format", "text", "--max-turns", str(spec.max_turns),
            "--settings", json.dumps(hook_settings, ensure_ascii=False,
                                     separators=(",", ":")),
            "--allowedTools", spec.allowed_tools,
            "--permission-mode", "acceptEdits"]
        create_argv = SL.container_create_argv(
            name=container_name, image=spec.image, workspace=spec.workspace,
            network=net, gpus=spec.gpus,
            claude_bin=SL.default_claude_bin(), extra_env=extra_env,
            volumes=platform.volumes)
        exec_argv = SL.claude_exec_argv(
            container=container_name, claude_argv=claude_cmd,
            proxy_url=proxy_url, model=model, workdir="/work")
        actor_argv = SL.actor_shell_argv(
            container=container_name, shell_argv=["sh", "-lc", "env"])
        assertion = SL.assert_launch_spec_clean(
            create_argv=create_argv, claude_exec=exec_argv,
            actor_shell=actor_argv, real_secret=token)
        assertion.update({
            "schema": "simpraxis.product.live_argv_assertion.v1",
            "session_id": spec.session_id,
            "real_token_in_any_argv": False,
            "claude_token_is_placeholder": True,
            "container_env_has_credential": False})
        (sess_ev / f"{spec.session_id}_argv_assertion.json").write_text(
            json.dumps(assertion, ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n", encoding="utf-8")
        container = SL.ProductContainer(
            name=container_name, image=spec.image, workspace=spec.workspace,
            network=net, gpus=spec.gpus,
            claude_bin=SL.default_claude_bin(), extra_env=extra_env,
            volumes=platform.volumes)
        container.up()
        r_env = subprocess.run(
            ["docker", "exec", container_name, "sh", "-lc", "env"],
            capture_output=True, text=True, timeout=30)
        anth = [x.split("=", 1)[0] for x in r_env.stdout.splitlines()
                if x.startswith("ANTHROPIC_")]
        actor_clean = not anth and token not in r_env.stdout
        if not actor_clean:
            raise ProductError("ACTOR_ENV_CREDENTIAL_LEAK",
                               "独立 actor shell 看到 ANTHROPIC_* 或真凭据")
        proxy_ok = True
        max_ticks = max(20, int(spec.timeout_s / 15) + 10)
        try:
            wd = run_watched_command(
                name=f"{spec.session_id}", cmd=exec_argv,
                watchdog_root=wd_root, ledger_path=ledger,
                pause_state_path=pause, cwd=str(REPO_ROOT),
                silence_s=int(spec.silence_s), poll_s=15.0,
                max_ticks=max_ticks, timeout_s=float(spec.timeout_s),
                text_mode=True, proxy_log_path=proxy_log)
        except ProductError as exc:
            if exc.code == "WATCHDOG_TIMEOUT":
                timed_out = True
                error = "timeout"
                wd = {
                    "run_dir": getattr(exc, "run_dir", None),
                    "exit_code": getattr(exc, "exit_code", None),
                    "exit_code_path": getattr(exc, "exit_code_path", None),
                    "stdout_path": getattr(exc, "stdout_path", None),
                    "stderr_path": getattr(exc, "stderr_path", None),
                    "run_watched_rc": getattr(exc, "run_watched_rc", None),
                    "watch_loop_rc": getattr(exc, "watch_loop_rc", None),
                    "timed_out": True,
                }
            else:
                raise
        if wd and wd.get("run_dir"):
            run_dir = Path(str(wd.get("run_dir")))
        rc_val = wd.get("exit_code")
        if rc_val is None and run_dir and (run_dir / "exit_code").is_file():
            try:
                rc_val = int((run_dir / "exit_code").read_text().strip())
            except ValueError:
                rc_val = None
        rc = rc_val if isinstance(rc_val, int) else None
    except Exception as exc:  # noqa: BLE001
        error = error or f"{type(exc).__name__}: {exc}"
    finally:
        cleanup: dict[str, Any] = {}
        if container is not None:
            try:
                container.down()
                cleanup["container_down"] = True
            except Exception as exc:  # noqa: BLE001
                cleanup["container_down"] = False
                cleanup["container_error"] = f"{type(exc).__name__}: {exc}"
        if proxy_handle is not None:
            try:
                SL.stop_auth_sidecar_proxy(proxy_handle)
                cleanup["proxy_stopped"] = True
            except Exception as exc:  # noqa: BLE001
                cleanup["proxy_stopped"] = False
                cleanup["proxy_error"] = f"{type(exc).__name__}: {exc}"
        try:
            rem = subprocess.run(
                ["docker", "ps", "-a", "--format", "{{.Names}}"],
                capture_output=True, text=True, timeout=20)
            cleanup["container_absent_after"] = container_name not in \
                rem.stdout.splitlines()
        except Exception:  # noqa: BLE001
            cleanup["container_absent_after"] = None
    elapsed = round(time.time() - t0, 2)
    transcript = ""
    out_p = sess_ev / f"{spec.session_id}.stdout.txt"
    err_p = sess_ev / f"{spec.session_id}.stderr.txt"
    if run_dir and run_dir.is_dir():
        raw_out = (run_dir / "stdout").read_bytes() if (run_dir / "stdout").is_file() else b""
        raw_err = (run_dir / "stderr").read_bytes() if (run_dir / "stderr").is_file() else b""
        out_p.write_bytes(raw_out)
        err_p.write_bytes(raw_err)
        transcript = raw_out.decode("utf-8", errors="replace")
        try:
            out_p.chmod(0o600)
            err_p.chmod(0o600)
        except OSError:
            pass
        shutil.copytree(run_dir, sess_ev / f"{spec.session_id}_watchdog_run",
                        dirs_exist_ok=True)
    else:
        out_p.write_text("", encoding="utf-8")
        err_p.write_text("", encoding="utf-8")
    ok = (not timed_out and error == "" and rc == 0 and proxy_ok
          and bool(transcript.strip()))
    res = LiveSessionResult(
        session_id=spec.session_id, task_id=spec.task_id, phase=spec.phase,
        ok=ok, rc=rc, timed_out=timed_out, elapsed_s=elapsed,
        stdout_path=str(out_p), stderr_path=str(err_p),
        transcript=transcript, watchdog={
            "run_watched_rc": wd.get("run_watched_rc"),
            "watch_loop_rc": wd.get("watch_loop_rc"),
            "exit_code": wd.get("exit_code"),
            "exit_code_path": wd.get("exit_code_path"),
            "run_dir": wd.get("run_dir"),
            "timed_out": bool(wd.get("timed_out", timed_out)),
            "silence_signature": wd.get("watch_loop_rc") == 4,
            "death_signature": wd.get("watch_loop_rc") == 3,
        },
        proxy_stats=_proxy_stats(sess_ev / "proxy_logs") if (sess_ev / "proxy_logs").is_dir() else {},
        cleanup=cleanup, error=error)
    (sess_ev / f"{spec.session_id}_result.json").write_text(
        json.dumps(res.to_dict(), ensure_ascii=False, indent=2,
                   sort_keys=True) + "\n", encoding="utf-8")
    return res


def sanitize_copy_workspace(src: "str | Path", dst: "str | Path",
                            *, max_total_bytes: int = 2 * 1024 ** 3
                            ) -> dict[str, Any]:
    """把求解/控制工作区复制为无符号链接、无越界的纯常规文件副本。"""
    s = Path(src)
    d = Path(dst)
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, mode=0o700)
    files: list[dict[str, Any]] = []
    total = 0
    base = s.resolve()
    if not s.is_dir():
        return {"files": [], "bytes": 0, "rejected": ["not_a_directory"]}
    rejected: list[str] = []
    for p in sorted(s.rglob("*")):
        rel = str(p.relative_to(s))
        try:
            if p.is_symlink():
                rejected.append(f"symlink:{rel}")
                continue
            if not p.is_file():
                continue
            rp = p.resolve()
            rp.relative_to(base)
        except (OSError, ValueError):
            rejected.append(f"escape:{rel}")
            continue
        size = p.stat().st_size
        total += size
        if total > max_total_bytes:
            rejected.append("size_cap_exceeded")
            break
        out = d / rel
        out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(p, out)
        out.chmod(0o600)
        files.append({"relpath": rel, "bytes": size,
                      "sha256": sha256_file(out)})
    if rejected:
        raise ProductError("WORKSPACE_UNSAFE",
                           "; ".join(rejected[:5]))
    return {"files": files, "bytes": total, "rejected": []}


def _parse_verifier_output(stdout: str) -> "dict[str, Any] | None":
    for line in reversed([x.strip() for x in stdout.splitlines() if x.strip()]):
        try:
            obj = json.loads(line)
        except ValueError:
            if line.startswith("{") and line.endswith("}"):
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
            else:
                continue
        if isinstance(obj, dict) and "accepted" in obj:
            return obj
    return None


def _host_protocol_command(hidden_doc: Mapping[str, Any]
                           ) -> "str | list[str] | None":
    """从 hidden_inputs.host_run_protocol 解析宿主运行的命令（通用）。

    优先显式 ``command``（str 或 argv list）；否则从 ``steps`` 中取
    以 ``run:`` 开头的行（兼容 C1 design 的 prose steps 协议）。
    """
    proto = hidden_doc.get("host_run_protocol")
    if not isinstance(proto, Mapping):
        return None
    cmd = proto.get("command")
    if isinstance(cmd, str) and cmd.strip():
        return cmd.strip()
    if isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd):
        return list(cmd)
    for line in proto.get("steps") or []:
        m = re.match(r"^\s*run:\s*(.+?)\s*$", str(line))
        if m:
            return m.group(1)
    return None


def _subst_host_command(cmd: "str | list[str]",
                        hidden_doc: Mapping[str, Any]) -> "str | list[str]":
    hc = hidden_doc.get("hidden_case") if isinstance(
        hidden_doc.get("hidden_case"), Mapping) else {}
    hi = hidden_doc.get("hidden_initial_state") if isinstance(
        hidden_doc.get("hidden_initial_state"), Mapping) else {}

    def repl(match: "re.Match[str]") -> str:
        key = match.group(1).strip()
        if key == "workspace":
            return "/workspace"
        if key in ("hidden_state.json", "hidden_state"):
            return "/host_run/hidden_state.json"
        if key == "hidden_case.json":
            return "/host_run/hidden_case.json"
        if key.startswith("hidden_case."):
            return str(hc.get(key[len("hidden_case."):], ""))
        if key.startswith("hidden_initial_state."):
            return str(hi.get(key[len("hidden_initial_state."):], ""))
        return match.group(0)

    if isinstance(cmd, list):
        return [re.sub(r"<([^<>]+)>", repl, x) for x in cmd]
    return re.sub(r"<([^<>]+)>", repl, cmd)


def _has_unresolved(text: Any) -> bool:
    return bool(re.search(r"<[A-Za-z0-9_.-]+>", str(text or "")))


def _host_run_cases(hidden_doc: Mapping[str, Any]
                    ) -> "tuple[list[dict[str, Any]] | None, str]":
    """解析单/多隐藏用例：返回 (cases, error_code)。

    每项 {"case_id", "state", "meta", "ctx"}；多例来自
    ``hidden_initial_state.cases`` 映射（配合 ``host_run_protocol.runs`` /
    ``hidden_cases`` 决定顺序与元数据），单例沿用 ``hidden_initial_state.state``。
    """
    hi = hidden_doc.get("hidden_initial_state")
    if not isinstance(hi, Mapping):
        return None, "host_run_hidden_state_missing"
    proto = hidden_doc.get("host_run_protocol")
    proto = proto if isinstance(proto, Mapping) else {}
    base_hc = dict(hidden_doc.get("hidden_case")) if isinstance(
        hidden_doc.get("hidden_case"), Mapping) else {}
    hc_list = hidden_doc.get("hidden_cases")
    hc_list = hc_list if isinstance(hc_list, list) else []
    runs = proto.get("runs")
    runs = runs if isinstance(runs, list) else []
    cases_map = hi.get("cases")
    if isinstance(cases_map, Mapping) and cases_map:
        def _collect(src):
            seen: set[str] = set()
            metas: dict[str, dict[str, Any]] = {}
            for r in src:
                if not isinstance(r, Mapping) or \
                        not str(r.get("case_id") or "").strip():
                    return None, None, "host_run_case_invalid"
                cid0 = str(r["case_id"])
                if cid0 in seen:
                    return None, None, "host_run_duplicate_case"
                seen.add(cid0)
                if cid0 not in cases_map:
                    return None, None, "host_run_hidden_state_missing"
                metas[cid0] = dict(r)
            return seen, metas, ""
        seen_hc, meta_hc, err = _collect(hc_list)
        if err:
            return None, err
        seen_runs, meta_runs, err = _collect(runs)
        if err:
            return None, err
        # 跨表相同 case_id：元数据一致则合并去重；任一共享键不同即冲突拒绝
        for cid in sorted(seen_hc & seen_runs):
            a, b = meta_hc[cid], meta_runs[cid]
            for k in sorted(set(a) & set(b)):
                if k == "case_id":
                    continue
                if a[k] != b[k]:
                    return None, "host_run_case_conflict"
        meta_by: dict[str, dict[str, Any]] = {}
        for cid in seen_hc:
            meta_by[cid] = dict(meta_hc[cid])
        for cid in seen_runs:
            if cid in meta_by:
                for k, v in meta_runs[cid].items():
                    if k not in meta_by[cid]:
                        meta_by[cid][k] = v
            else:
                meta_by[cid] = dict(meta_runs[cid])
        order: list[str] = []
        for src in (runs, hc_list):
            for r in src:
                if isinstance(r, Mapping) and r.get("case_id") and \
                        str(r["case_id"]) not in order:
                    order.append(str(r["case_id"]))
        for cid in sorted(str(k) for k in cases_map):
            if cid not in order:
                order.append(cid)
        out: list[dict[str, Any]] = []
        for cid in order:
            st = cases_map.get(cid)
            if not isinstance(st, Mapping):
                return None, "host_run_hidden_state_missing"
            meta = dict(base_hc)
            meta.update(meta_by.get(cid, {}))
            meta["case_id"] = cid
            if not meta.get("run_dir_rel"):
                meta["run_dir_rel"] = f"runs/{cid}"
            ctx = dict(hidden_doc)
            ctx["hidden_case"] = meta
            ctx["hidden_initial_state"] = {
                "cases": cases_map, "state": st}
            out.append({"case_id": cid, "state": st, "meta": meta,
                        "ctx": ctx})
        return out, ""
    st0 = hi.get("state")
    if not isinstance(st0, Mapping):
        return None, "host_run_hidden_state_missing"
    meta0 = dict(base_hc)
    if runs and isinstance(runs[0], Mapping):
        meta0.update({k: v for k, v in runs[0].items() if k != "case_id"})
        meta0.setdefault("case_id", runs[0].get("case_id") or "hidden")
    if not meta0.get("case_id"):
        meta0["case_id"] = "hidden"
    ctx0 = dict(hidden_doc)
    ctx0["hidden_case"] = meta0
    ctx0["hidden_initial_state"] = {"state": st0}
    return ([{"case_id": str(meta0["case_id"]), "state": st0,
              "meta": meta0, "ctx": ctx0}], "")


HOST_RUN_LOG_ARCHIVE_MAX_BYTES = 2 * 1024 * 1024


def _archive_host_run_logs(ws_copy: Path, expected_rel: str,
                           host_run_evidence_dir: "str | Path | None",
                           case_id: str, multi: bool, *,
                           stdout: str = "", stderr: str = "",
                           extra: Mapping[str, Any] | None = None
                           ) -> list[dict[str, Any]]:
    """宿主机复跑失败时归档运行目录 *.log + stdout/stderr（限量，不写死文件名）。"""
    if host_run_evidence_dir is None:
        return []
    dest = Path(host_run_evidence_dir) / case_id if multi else \
        Path(host_run_evidence_dir)
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    archived: list[dict[str, Any]] = []
    remaining = HOST_RUN_LOG_ARCHIVE_MAX_BYTES

    def _save(name: str, data: bytes) -> None:
        nonlocal remaining
        clipped = data[:max(0, remaining)]
        remaining -= len(clipped)
        p = dest / name
        p.write_bytes(clipped)
        p.chmod(0o600)
        archived.append({
            "name": name, "original_bytes": len(data),
            "archived_bytes": len(clipped),
            "sha256": hashlib.sha256(clipped).hexdigest(),
            "truncated": len(clipped) < len(data)})

    run_dir = ws_copy / expected_rel
    if run_dir.is_dir():
        for p in sorted(run_dir.glob("*.log")):
            if p.is_file() and not p.is_symlink():
                try:
                    _save(p.name, p.read_bytes())
                except OSError:
                    continue
    _save("host_run.stdout.txt", (stdout or "").encode("utf-8", "replace"))
    _save("host_run.stderr.txt", (stderr or "").encode("utf-8", "replace"))
    if extra:
        _save("host_run_failure.json", json.dumps(
            dict(extra), ensure_ascii=False, sort_keys=True, default=str
        ).encode("utf-8"))
    return archived


def run_verifier_container(*, verifier_dir: "str | Path",
                           workspace_dir: "str | Path",
                           hidden_inputs: Mapping[str, Any] | None = None,
                           image: str = DEFAULT_IMAGE,
                           platform_profile: "str | Path | None" = None,
                           timeout_s: int = 900, gpus: bool = True,
                           run_host_protocol: bool = True,
                           host_run_evidence_dir: "str | Path | None" = None,
                           aggregate_doc: Mapping[str, Any] | None = None,
                           public_contract: Mapping[str, Any] | None = None,
                           aggregate_rebuilt: bool = False,
                           task_id: str = "",
                           toolchain: str = ""
                           ) -> dict[str, Any]:
    """在一次性只读无网络容器中执行设计会话产出的 verifier。"""
    vd = Path(verifier_dir)
    if not (vd / "verify.py").is_file():
        return {"accepted": False, "verifier_error": "verify.py missing",
                "rc": None, "stdout": "", "stderr": ""}
    # 隐藏输入只写入验证器挂载目录（宿主保管区）；求解会话永不可见
    if hidden_inputs is not None:
        hp = vd / "hidden_inputs.json"
        hp.write_text(json.dumps(dict(hidden_inputs), ensure_ascii=False,
                                 indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
        hp.chmod(0o600)
    tmp_src = Path(workspace_dir)
    cleaned = Path(tempfile.mkdtemp(prefix="simpraxis_verify_ws_"))
    try:
        try:
            sanitize_copy_workspace(tmp_src, cleaned / "ws")
        except ProductError as exc:
            return {"accepted": False, "verifier_error": exc.code,
                    "detail": exc.detail, "rc": None, "stdout": "",
                    "stderr": ""}
        platform = prepare_platform_runtime(
            platform_profile,
            writable_root=cleaned / "platform_runtime",
            expected_image=image)
        # ---- L3 host-run protocol（在隔离容器内用隐藏初态跑求解方工具）----
        hidden_doc: dict[str, Any] | None = None
        hp = vd / "hidden_inputs.json"
        if hidden_inputs is not None:
            hidden_doc = dict(hidden_inputs)
        elif hp.is_file():
            try:
                hidden_doc = json.loads(hp.read_text(encoding="utf-8"))
            except Exception:
                hidden_doc = None
        host_run_info: dict[str, Any] | None = None
        host_tool_evidence: dict[str, Any] | None = None
        tw_profile = TW.profile_for(toolchain) if run_host_protocol else ""
        if run_host_protocol and isinstance(hidden_doc, Mapping):
            proto = hidden_doc.get("host_run_protocol")
            raw_cmd = _host_protocol_command(hidden_doc)
            if raw_cmd is not None:
                cases, cerr = _host_run_cases(hidden_doc)
                if cases is None:
                    return {"accepted": False, "verifier_error": cerr}
                ws_copy = cleaned / "ws"
                hs_root = cleaned / "host_run_inputs"
                hs_root.mkdir(parents=True, exist_ok=True, mode=0o700)
                run_records: list[dict[str, Any]] = []
                seen_expected: set[str] = set()
                multi = len(cases) > 1
                tw_cases: list[dict[str, Any]] = []
                for idx, case in enumerate(cases):
                    cid = str(case["case_id"])
                    ctx = case["ctx"]
                    sub = _subst_host_command(raw_cmd, ctx)
                    if (isinstance(sub, str) and _has_unresolved(sub)) or (
                            isinstance(sub, list) and any(
                                _has_unresolved(x) for x in sub)):
                        return {"accepted": False,
                                "verifier_error":
                                    "host_run_unresolved_placeholder",
                                "case_id": cid, "command": sub,
                                "host_run": {"command": sub,
                                             "case_id": cid}}
                    raw_expected = ""
                    if isinstance(proto, Mapping):
                        raw_expected = str(proto.get(
                            "expected_hidden_run_dir_rel") or "")
                    if raw_expected:
                        expected_rel = _subst_host_command(
                            raw_expected, ctx)
                    else:
                        expected_rel = str(
                            case["meta"].get("run_dir_rel") or "")
                        if expected_rel:
                            expected_rel = _subst_host_command(
                                expected_rel, ctx)
                    if expected_rel and _has_unresolved(expected_rel):
                        return {"accepted": False,
                                "verifier_error":
                                    "host_run_expected_dir_unresolved",
                                "case_id": cid,
                                "expected_rel": expected_rel,
                                "host_run": {"expected_rel": expected_rel,
                                             "case_id": cid}}
                    if not expected_rel:
                        return {"accepted": False,
                                "verifier_error":
                                    "host_run_expected_dir_missing",
                                "case_id": cid}
                    if Path(expected_rel).is_absolute() or \
                            ".." in Path(expected_rel).parts:
                        return {"accepted": False,
                                "verifier_error":
                                    "host_run_expected_dir_invalid",
                                "case_id": cid,
                                "expected_rel": expected_rel}
                    if expected_rel in seen_expected:
                        return {"accepted": False,
                                "verifier_error":
                                    "host_run_expected_dir_duplicate",
                                "case_id": cid,
                                "expected_rel": expected_rel}
                    seen_expected.add(expected_rel)
                    exp_abs = (ws_copy / expected_rel).resolve()
                    try:
                        exp_abs.relative_to(ws_copy.resolve())
                    except ValueError:
                        return {"accepted": False,
                                "verifier_error":
                                    "host_run_expected_dir_invalid",
                                "case_id": cid,
                                "expected_rel": expected_rel}
                    if exp_abs.exists():
                        return {"accepted": False,
                                "verifier_error": "host_run_path_exists",
                                "case_id": cid,
                                "expected_rel": expected_rel}
                    hs_dir = (hs_root if not multi else
                              hs_root / f"case_{idx:02d}_{cid}")
                    hs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                    (hs_dir / "hidden_state.json").write_text(
                        json.dumps(case["state"], ensure_ascii=False,
                                   indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
                    (hs_dir / "hidden_state.json").chmod(0o600)
                    (hs_dir / "hidden_case.json").write_text(
                        json.dumps(case["meta"], ensure_ascii=False,
                                   indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
                    (hs_dir / "hidden_case.json").chmod(0o600)
                    cname = TW.unique_container_name()
                    ms_prep = None
                    if tw_profile == "maniskill":
                        ms_prep = TW.prepare_maniskill(sub, cleaned, cid)
                        if ms_prep is None:
                            return {
                                "accepted": False,
                                "verifier_error":
                                    "host_tool_observer_instrument",
                                "detail": "ManiSkill 宿主复跑命令无法被启动器"
                                          "包住（未识别 python 入口；不静默放行）",
                                "case_id": cid, "command": sub}
                    h_argv = ["docker", "run", "--rm", "--name", cname,
                              "--network", "none",
                              "--user", "1000:1000", "--cap-drop", "ALL",
                              "--security-opt", "no-new-privileges",
                              "--read-only",
                              "--tmpfs", "/tmp:rw,size=536870912"]
                    if gpus:
                        h_argv += ["--gpus", "all", "-e", "MUJOCO_GL=egl",
                                   "-e", "PYOPENGL_PLATFORM=egl",
                                   "-e", "NVIDIA_DRIVER_CAPABILITIES="
                                          "graphics,utility,compute,display"]
                    h_env = {**platform.env,
                             "PYTHONDONTWRITEBYTECODE": "1"}
                    # 默认给宿主复跑容器可写 HOME（Gazebo 等引擎需写日志/
                    # 缓存）；平台清单显式设 HOME 时以清单为准。
                    if not str(h_env.get("HOME") or "").strip():
                        h_env["HOME"] = "/tmp"
                    if ms_prep is not None:
                        h_env.update(ms_prep["env"])
                    for k, v in h_env.items():
                        h_argv += ["-e", f"{k}={v}"]
                    for vol in platform.volumes:
                        h_argv += ["--volume", vol]
                    if ms_prep is not None:
                        for vol in ms_prep["volumes"]:
                            h_argv += ["--volume", vol]
                    h_argv += ["--volume",
                               f"{ws_copy.resolve()}:/workspace:rw",
                               "--volume",
                               f"{hs_dir.resolve()}:/host_run:ro",
                               "-w", "/workspace",
                               "--entrypoint", "/bin/sh", image, "-c",
                               ms_prep["command"] if ms_prep is not None
                               else (sub if isinstance(sub, str)
                                     else " ".join(sub))]

                    def _rm_force() -> None:
                        try:
                            subprocess.run(
                                ["docker", "rm", "-f", cname],
                                capture_output=True, text=True, timeout=15)
                        except Exception:  # noqa: BLE001
                            pass

                    ht0 = time.time()
                    timed_out = False
                    witness = None
                    if tw_profile in ("gazebo", "maniskill"):
                        w_ev = TW.make_evidence_dir(
                            host_run_evidence_dir, cleaned, cid, multi, idx)
                        obs_box: dict[str, Any] = {}
                        obs_thread = None
                        if tw_profile == "gazebo":
                            def _obs() -> None:
                                try:
                                    obs_box["obs"] = TW.observe_gazebo(
                                        cname, case_id=cid,
                                        evidence_dir=w_ev,
                                        timeout_s=timeout_s)
                                except Exception as exc:  # noqa: BLE001
                                    obs_box["obs"] = {
                                        "observer_errors": [
                                            f"{type(exc).__name__}: {exc}"],
                                        "evidence_dir": str(w_ev)}
                            obs_thread = threading.Thread(
                                target=_obs, daemon=True)
                        proc = None
                        out_s = err_s = ""
                        try:
                            proc = subprocess.Popen(
                                h_argv, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
                            if obs_thread is not None:
                                obs_thread.start()
                            try:
                                out_s, err_s = proc.communicate(
                                    timeout=timeout_s)
                            except subprocess.TimeoutExpired:
                                timed_out = True
                                _rm_force()
                                try:
                                    proc.kill()
                                except Exception:  # noqa: BLE001
                                    pass
                                try:
                                    out_s, err_s = proc.communicate(
                                        timeout=10)
                                except Exception:  # noqa: BLE001
                                    out_s, err_s = "", ""
                        finally:
                            _rm_force()
                            if obs_thread is not None:
                                obs_thread.join(timeout=15)
                        if timed_out:
                            logs = _archive_host_run_logs(
                                ws_copy, expected_rel, host_run_evidence_dir,
                                cid, multi, stdout=out_s, stderr=err_s,
                                extra={"case_id": cid, "command": sub,
                                       "timeout_s": timeout_s,
                                       "reason": "timeout"})
                            hres = {"case_id": cid, "command": sub,
                                    "timeout_s": timeout_s,
                                    "elapsed_s": round(time.time() - ht0, 2),
                                    "expected_rel": expected_rel,
                                    "logs": logs}
                            if logs:
                                hres["evidence_dir"] = str(
                                    Path(host_run_evidence_dir) / cid
                                    if multi else Path(host_run_evidence_dir))
                            return {"accepted": False,
                                    "verifier_error": "host_run_timeout",
                                    "case_id": cid,
                                    "host_run": ({**hres,
                                                  "runs": run_records}
                                                 if multi else hres)}
                        hproc = types.SimpleNamespace(
                            returncode=int(proc.returncode if proc.returncode
                                           is not None else 1),
                            stdout=out_s or "", stderr=err_s or "")
                    else:
                        try:
                            hproc = subprocess.run(
                                h_argv, capture_output=True, text=True,
                                timeout=timeout_s)
                        except subprocess.TimeoutExpired:
                            _rm_force()
                            logs = _archive_host_run_logs(
                                ws_copy, expected_rel, host_run_evidence_dir,
                                cid, multi, extra={"case_id": cid,
                                                   "command": sub,
                                                   "timeout_s": timeout_s,
                                                   "reason": "timeout"})
                            hres = {"case_id": cid, "command": sub,
                                    "timeout_s": timeout_s,
                                    "elapsed_s": round(time.time() - ht0, 2),
                                    "expected_rel": expected_rel,
                                    "logs": logs}
                            if logs:
                                hres["evidence_dir"] = str(
                                    Path(host_run_evidence_dir) / cid
                                    if multi else Path(host_run_evidence_dir))
                            return {"accepted": False,
                                    "verifier_error": "host_run_timeout",
                                    "case_id": cid,
                                    "host_run": ({**hres,
                                                  "runs": run_records}
                                                 if multi else hres)}
                    hres = {"case_id": cid, "command": sub,
                            "rc": hproc.returncode,
                            "elapsed_s": round(time.time() - ht0, 2),
                            "expected_rel": expected_rel,
                            "stdout_tail": (hproc.stdout or "")[-2000:],
                            "stderr_tail": (hproc.stderr or "")[-2000:]}
                    if tw_profile in ("gazebo", "maniskill") and \
                            hproc.returncode == 0 and exp_abs.is_dir():
                        if tw_profile == "gazebo":
                            obs = obs_box.get("obs") or {
                                "observer_errors": ["observer no result"]}
                            witness = TW.evaluate_gazebo(
                                obs, exp_abs, public_contract)
                        else:
                            witness = TW.evaluate_maniskill(
                                ms_prep["witness_path"], exp_abs,
                                public_contract)
                            try:
                                wdir = w_ev / "tool_witness"
                                wdir.mkdir(parents=True, exist_ok=True,
                                          mode=0o700)
                                shutil.copyfile(
                                    ms_prep["witness_path"],
                                    wdir / "engine_witness.jsonl")
                                (wdir / "engine_witness.jsonl").chmod(0o600)
                                witness["evidence_dir"] = str(wdir)
                            except OSError:
                                pass
                        if witness.get("case_id") is None:
                            witness["case_id"] = cid
                        hres["tool_witness"] = witness
                        tw_cases.append(witness)
                        hres["tool_witness_dir"] = witness.get("evidence_dir")
                    if hproc.returncode != 0:
                        hres["logs"] = _archive_host_run_logs(
                            ws_copy, expected_rel, host_run_evidence_dir,
                            cid, multi, stdout=hproc.stdout or "",
                            stderr=hproc.stderr or "",
                            extra={"case_id": cid, "command": sub,
                                   "rc": hproc.returncode,
                                   "reason": "nonzero_rc"})
                        if hres["logs"]:
                            hres["evidence_dir"] = str(
                                Path(host_run_evidence_dir) / cid
                                if multi else Path(host_run_evidence_dir))
                        return {"accepted": False,
                                "verifier_error": "host_run_failed",
                                "case_id": cid,
                                "host_run": ({**hres, "runs": run_records}
                                             if multi else hres)}
                    if not exp_abs.is_dir():
                        hres["logs"] = _archive_host_run_logs(
                            ws_copy, expected_rel, host_run_evidence_dir,
                            cid, multi, stdout=hproc.stdout or "",
                            stderr=hproc.stderr or "",
                            extra={"case_id": cid, "command": sub,
                                   "rc": hproc.returncode,
                                   "reason": "output_missing"})
                        if hres["logs"]:
                            hres["evidence_dir"] = str(
                                Path(host_run_evidence_dir) / cid
                                if multi else Path(host_run_evidence_dir))
                        return {"accepted": False,
                                "verifier_error":
                                    "host_run_output_missing",
                                "case_id": cid,
                                "host_run": ({**hres, "runs": run_records}
                                             if multi else hres)}
                    if witness is not None:
                        if witness.get("instrument_error"):
                            return {
                                "accepted": False,
                                "verifier_error":
                                    "host_tool_observer_instrument",
                                "detail": str(witness["instrument_error"]),
                                "case_id": cid,
                                "host_run": ({**hres, "runs": run_records}
                                             if multi else hres),
                                "tool_witness": witness}
                        if not witness.get("ok"):
                            reason = str(witness.get("reason") or
                                         "工具证明未通过")
                            if host_run_evidence_dir is not None:
                                try:
                                    hed = Path(host_run_evidence_dir)
                                    hed.mkdir(parents=True, exist_ok=True,
                                              mode=0o700)
                                    dest = hed / cid if multi else hed
                                    shutil.copytree(exp_abs, dest,
                                                    dirs_exist_ok=True)
                                    hres["evidence_dir"] = str(dest)
                                except Exception as exc:  # noqa: BLE001
                                    hres["evidence_copy_error"] = str(exc)
                            return {
                                "accepted": False, "verdict": "negative",
                                "verifier_error": None,
                                "checks": [{
                                    "id": "HOST_TOOL.PROOF", "ok": False,
                                    "category": "target",
                                    "public_message": reason}],
                                "public_feedback": [reason],
                                "metrics": {"checks_total": 1,
                                            "checks_failed": 1,
                                            "host_tool_ok": False},
                                "host_run": ({**hres, "runs": run_records}
                                             if multi else hres),
                                "host_tool_evidence": {
                                    "ok": False, "cases": tw_cases}}
                    if host_run_evidence_dir is not None:
                        try:
                            hed = Path(host_run_evidence_dir)
                            hed.mkdir(parents=True, exist_ok=True,
                                      mode=0o700)
                            dest = hed / cid if multi else hed
                            shutil.copytree(exp_abs, dest,
                                            dirs_exist_ok=True)
                            hres["evidence_dir"] = str(dest)
                        except Exception as exc:  # noqa: BLE001
                            hres["evidence_copy_error"] = (
                                f"{type(exc).__name__}: {exc}")
                    run_records.append(hres)
                if multi:
                    host_run_info = {
                        "runs": run_records,
                        "rc": 0,
                        "expected_rels": [r["expected_rel"]
                                          for r in run_records],
                        "elapsed_s": round(sum(r["elapsed_s"]
                                               for r in run_records), 2)}
                else:
                    host_run_info = run_records[0]
                if tw_cases:
                    host_tool_evidence = {
                        "ok": all(bool(c.get("ok")) for c in tw_cases),
                        "cases": tw_cases,
                        "label": "已核实",
                        "scope_labels": {"host_rerun": "已核实",
                                         "solver_public": "求解方自测"}}
        agg_path = None
        agg_doc = dict(aggregate_doc) if isinstance(aggregate_doc, Mapping) \
            else None
        hidden_records: list[dict[str, Any]] = []
        for rrec in (locals().get("run_records") or []):
            rp = cleaned / "ws" / str(rrec.get("expected_rel") or "") / \
                "records" / "episodes.jsonl"
            if rp.is_file():
                for line in rp.read_text(encoding="utf-8",
                                         errors="replace").splitlines():
                    try:
                        obj = json.loads(line) if line.strip() else None
                    except ValueError:
                        obj = None
                    if isinstance(obj, dict):
                        hidden_records.append(obj)
        if agg_doc is not None and hidden_records and public_contract is not None:
            from orchestrator.product import delivery_host as _DH
            agg_doc = _DH.build_aggregate(
                tmp_src, task_id=task_id or str(agg_doc.get("task_id", "")),
                public_contract=public_contract,
                host_runs=[{"role": "hidden", "records": hidden_records}],
                require_candidates=False)
        if agg_doc is not None:
            agg_path = cleaned / "derived" / "aggregate.json"
            agg_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            agg_path.write_text(
                json.dumps(agg_doc, ensure_ascii=False, indent=2,
                           sort_keys=True) + "\n", encoding="utf-8")
            agg_path.chmod(0o600)
        argv = ["docker", "run", "--rm", "--network", "none",
                "--user", "1000:1000", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--read-only",
                "--tmpfs", "/tmp:rw,size=536870912"]
        if gpus:
            argv += ["--gpus", "all", "-e", "MUJOCO_GL=egl",
                     "-e", "PYOPENGL_PLATFORM=egl"]
        for k in ("NVIDIA_DRIVER_CAPABILITIES",):
            if gpus:
                argv += ["-e",
                         f"{k}=graphics,utility,compute,display"]
        for k, v in platform.env.items():
            argv += ["-e", f"{k}={v}"]
        for vol in platform.volumes:
            argv += ["--volume", vol]
        argv += ["--volume", f"{vd.resolve()}:/verify:ro",
                 "--volume", f"{(cleaned / 'ws').resolve()}:/workspace:ro"]
        if agg_path is not None:
            argv += ["--volume",
                     f"{agg_path.resolve()}:/derived/aggregate.json:ro"]
        argv += ["--entrypoint", "python", image,
                 "/verify/verify.py", "--workspace", "/workspace",
                 "--hidden", "/verify/hidden_inputs.json"]
        try:
            proc = subprocess.run(argv, capture_output=True, text=True,
                                  timeout=timeout_s)
            rc = proc.returncode
            out, err = proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            return {"accepted": False, "verifier_error": "verifier_timeout",
                    "rc": None, "stdout": "", "stderr": ""}
        parsed = _parse_verifier_output(out or "")
        if parsed is None:
            return {"accepted": False,
                    "verifier_error": "verifier_output_invalid_json",
                    "rc": rc, "stdout": (out or "")[-2000:],
                    "stderr": (err or "")[-2000:]}
        parsed = dict(parsed)
        parsed["rc"] = rc
        parsed["stderr_tail"] = (err or "")[-1000:]
        if agg_path is not None:
            parsed["aggregate_path"] = "/derived/aggregate.json"
            parsed["aggregate_sha256"] = sha256_bytes(
                agg_path.read_bytes())
        if tw_profile and not (
                isinstance(host_tool_evidence, Mapping) and
                host_tool_evidence.get("ok") is True):
            return {"accepted": False,
                    "verifier_error": "host_tool_evidence_missing",
                    "detail": ("指定工具链必须有至少一个隐藏宿主复跑用例并通过"
                               "宿主外部工具证明（host_tool_evidence.ok）"),
                    "host_run": host_run_info}
        if host_run_info is not None:
            parsed["host_run"] = host_run_info
        if host_tool_evidence is not None:
            parsed["host_tool_evidence"] = host_tool_evidence
            parsed["evidence_scope"] = {
                "host_rerun_verified": [c.get("case_id") for c in
                                        host_tool_evidence.get("cases") or []],
                "host_rerun_label": "已核实",
                "solver_self_run_label": "求解方自测",
                "note": ("仅宿主复跑过的隐藏场景经工具运行证明核实；"
                         "求解方自己跑的公开场景为求解方自测")}
        elif not tw_profile:
            parsed["tool_proof_note"] = "未做工具证明（当前工具链暂无宿主外部证明）"
            parsed["evidence_scope"] = {
                "host_rerun_verified": [],
                "host_rerun_label": "已核实",
                "solver_self_run_label": "求解方自测",
                "tool_proof_note": "未做工具证明（当前工具链暂无宿主外部证明）",
                "note": "当前工具链未做宿主外部工具证明"}
        return parsed
    finally:
        shutil.rmtree(cleaned, ignore_errors=True)
