#!/usr/bin/env python3
"""RSI-S2e 阶段 1：Track 未做条目可行性探针（零 LLM、零付费）。

对应计划 §阶段 1 的四列检查：**获取 / 资源 / 正控 / 可验收**。能机器实测的一律实测：

* 网络可达性（包源、仓库、镜像站）——``_net``；
* T2-3 软体：MuJoCo 3.15 ``flexcomp`` 真步进 + 形变量读数（A4/A5 形状）；
* T2-6 触觉：MuJoCo ``touch`` 传感器真接触 + 法向力读数 ≈ m·g（A4/A5 形状）；
* T2-4 千台孪生：N 个独立进程的步进吞吐曲线（1/8/32 实例）；
* T2-5 流体：Genesis 1.3.3 可用性 + Task8 Stage0 sph_ok 既有证据引用（负结果不翻案）；
* T1-3 Gazebo：osrfoundation 包源 + GitHub 可达；``--with-containers`` 时在任务容器内
  真装 gz-sim 并无头步进（正控）；
* T1-5 RoboCasa：仓库规模（GitHub API）+ 关键依赖可得性；数据集可不下；
* T1-6 IsaacLab-Arena：前置条件（磁盘/驱动/GPU/文档可达），**本轮不安装**（用户裁决）。

产出：``feasibility_matrix.json``（逐项 verdict/evidence/acceptance）。verdict 词表：
``feasible`` / ``feasible_with_conditions`` / ``deferred`` / ``infeasible``。

纪律：本脚本不发任何 LLM 请求；容器只做一次性探针，结束即 ``--rm``；大文件不落仓库。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    ensure_private_dir,
    rsi_s2e_feasibility_dir,
)

MATRIX_SCHEMA = "simpraxis.rsi_s2e.feasibility.v1"
TRACK_BASE_IMAGE = "sim-praxis/track-base:1"

ITEMS: "dict[str, dict[str, str]]" = {
    "T1-3": {"track": "1", "name": "Gazebo", "kind": "tool"},
    "T1-5": {"track": "1", "name": "RoboCasa", "kind": "tool"},
    "T1-6": {"track": "1", "name": "IsaacLab-Arena", "kind": "tool"},
    "T2-3": {"track": "2", "name": "软体仿真 pipeline", "kind": "question"},
    "T2-4": {"track": "2", "name": "千台数字孪生", "kind": "question"},
    "T2-5": {"track": "2", "name": "流体倒水", "kind": "question"},
    "T2-6": {"track": "2", "name": "触觉传感器", "kind": "question"},
}


# ---------------------------------------------------------------------------
# 公共工具
# ---------------------------------------------------------------------------

def _net(url: str, *, timeout: int = 10, head: bool = False) -> dict[str, Any]:
    """URL 可达性（GET 或 HEAD）；返回 {url, ok, code, ms}（不抛）。"""
    cmd = ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
           "--max-time", str(timeout)]
    if head:
        cmd.append("-I")
    cmd.append(url)
    t0 = time.perf_counter()
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
        code = (out.stdout or "").strip()
        ok = code.startswith("2") or code.startswith("3")
        return {"url": url, "ok": ok, "code": code,
                "ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as exc:                                   # noqa: BLE001
        return {"url": url, "ok": False, "code": f"ERR:{type(exc).__name__}",
                "ms": round((time.perf_counter() - t0) * 1000, 1)}


def _github_repo_size_kb(repo: str) -> dict[str, Any]:
    """GitHub API 取仓库 size（KB，压缩后）与默认分支；失败回 ``ok=False``。"""
    url = f"https://api.github.com/repos/{repo}"
    try:
        out = subprocess.run(["curl", "-s", "--max-time", "12", url],
                             capture_output=True, text=True, timeout=20)
        doc = json.loads(out.stdout)
        if "size" not in doc:
            return {"repo": repo, "ok": False, "detail": doc.get("message", "no size")}
        return {"repo": repo, "ok": True, "size_kb": doc["size"],
                "size_mb": round(doc["size"] / 1024, 1),
                "default_branch": doc.get("default_branch"),
                "license": (doc.get("license") or {}).get("spdx_id")}
    except Exception as exc:                                   # noqa: BLE001
        return {"repo": repo, "ok": False, "detail": f"ERR:{type(exc).__name__}"}


def _disk_free_gb(path: str = "/mnt") -> float:
    u = shutil.disk_usage(path)
    return round(u.free / 1024 ** 3, 1)


def _driver_version() -> str:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=15)
        return (out.stdout or "").strip().splitlines()[0]
    except Exception:                                          # noqa: BLE001
        return ""


# ---------------------------------------------------------------------------
# T2-3 软体（MuJoCo flexcomp）
# ---------------------------------------------------------------------------

_SOFT_XML = """
<mujoco>
  <option timestep="0.002"/>
  <worldbody>
    <geom name="floor" type="plane" size="1 1 0.1"/>
    <flexcomp name="soft" type="grid" count="6 6 1" spacing="0.02 0.02 0.02"
              radius="0.005" dim="2" mass="0.05" pos="0 0 0.4"/>
  </worldbody>
</mujoco>
"""


def probe_soft() -> dict[str, Any]:
    import mujoco  # 延迟 import：只有本探针需要
    import numpy as np

    m = mujoco.MjModel.from_xml_string(_SOFT_XML)
    d = mujoco.MjData(m)
    x0 = d.flexvert_xpos.copy()
    for _ in range(200):
        mujoco.mj_step(m, d)
    x1 = d.flexvert_xpos.copy()
    disp = np.linalg.norm(x1 - x0, axis=1)
    finite = bool(np.isfinite(x1).all())
    moved = float(disp.max())
    landed = float(x1[:, 2].max())
    ok = finite and moved > 0.05 and landed < 0.05
    return {
        "ok": ok,
        "n_vertices": int(x1.shape[0]),
        "max_vertex_displacement_m": round(moved, 5),
        "final_z_max_m": round(landed, 5),
        "all_finite": finite,
        "engine": f"mujoco {mujoco.__version__} flexcomp(dim=2)",
        "caveat": ("样例只证引擎具备柔性体真步进；形变物理真实性（接触/自碰撞/材料标定）"
                   "由交付件的隐藏变体与指标复跑另证"),
    }


# ---------------------------------------------------------------------------
# T2-6 触觉（MuJoCo touch sensor）
# ---------------------------------------------------------------------------

_TACTILE_XML = """
<mujoco>
  <option timestep="0.002"/>
  <worldbody>
    <geom name="floor" type="plane" size="1 1 0.1"/>
    <body name="pad" pos="0 0 0.05">
      <geom type="box" size="0.06 0.06 0.01" rgba=".8 .2 .2 1"/>
      <site name="touchsite" pos="0 0 0.012" size="0.02"/>
    </body>
    <body name="ball" pos="0 0 0.3">
      <freejoint/>
      <geom type="sphere" size="0.02" mass="0.2"/>
    </body>
  </worldbody>
  <sensor><touch name="touch" site="touchsite"/></sensor>
</mujoco>
"""


def probe_tactile() -> dict[str, Any]:
    import mujoco

    m = mujoco.MjModel.from_xml_string(_TACTILE_XML)
    d = mujoco.MjData(m)
    for _ in range(3000):
        mujoco.mj_step(m, d)
    reading = float(d.sensordata[0])
    expected = 0.2 * 9.81
    rel_err = abs(reading - expected) / expected
    ok = reading > 0 and rel_err < 0.02
    return {
        "ok": ok,
        "sensor_reading_n": round(reading, 6),
        "expected_mg_n": round(expected, 6),
        "rel_error": round(rel_err, 6),
        "engine": f"mujoco {mujoco.__version__} touch sensor",
        "coverage": ("法向力单点（touch）已实测；剪切力分布需多 site/force+torque 组合，"
                     "属交付件设计范围，本探针只证引擎面可行"),
    }


# ---------------------------------------------------------------------------
# T2-4 千台孪生（多进程吞吐）
# ---------------------------------------------------------------------------

_TWIN_CHILD = r"""
import json, sys, time
import mujoco
XML = ('<mujoco><worldbody><geom type="plane" size="1 1 .1"/>'
       '<body pos="0 0 0.2"><freejoint/>'
       '<geom type="box" size=".03 .03 .03" mass=".1"/></body></worldbody></mujoco>')
n = int(sys.argv[1])
m = mujoco.MjModel.from_xml_string(XML); d = mujoco.MjData(m)
t0 = time.perf_counter()
for _ in range(n):
    mujoco.mj_step(m, d)
print(json.dumps({"steps": n, "sec": time.perf_counter() - t0}))
"""


def probe_twin(*, steps: int = 2000, counts: "tuple[int, ...]" = (1, 8, 32)) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_TWIN_CHILD)
        child = fh.name
    t0 = time.perf_counter()
    import mujoco
    m = mujoco.MjModel.from_xml_string(
        '<mujoco><worldbody><geom type="plane" size="1 1 .1"/>'
        '<body pos="0 0 0.2"><freejoint/>'
        '<geom type="box" size=".03 .03 .03" mass=".1"/></body></worldbody></mujoco>')
    d = mujoco.MjData(m)
    for _ in range(200):
        mujoco.mj_step(m, d)
    single_200 = time.perf_counter() - t0
    rows = []
    try:
        for n in counts:
            t = time.perf_counter()
            procs = [subprocess.Popen([sys.executable, child, str(steps)],
                                      stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL) for _ in range(n)]
            rcs = [p.wait() for p in procs]
            wall = time.perf_counter() - t
            rows.append({"instances": n, "steps_each": steps,
                         "wall_s": round(wall, 2),
                         "steps_per_s_total": round(n * steps / wall, 1),
                         "all_rc0": all(rc == 0 for rc in rcs)})
    finally:
        os.unlink(child)
    # 并行效率 = 总吞吐 / (n × 单实例吞吐)；单实例吞吐由 1 实例行使之
    base = None
    for row in rows:
        if row["instances"] == 1:
            base = row["steps_per_s_total"]
    for row in rows:
        row["parallel_efficiency"] = (round(row["steps_per_s_total"] / (base * row["instances"]), 3)
                                      if base else None)
    ok = all(r["all_rc0"] for r in rows) and bool(rows)
    cpu = os.cpu_count() or 0
    return {
        "ok": ok,
        "cpu_count": cpu,
        "model_200_steps_warmup_s": round(single_200, 3),
        "rows": rows,
        "verdict_note": ("单机吞吐实测；千台级须分布式架构设计（本项交付件为架构设计 + 本机"
                         "几十至几百实例的吞吐曲线，非千台实跑）"),
    }


# ---------------------------------------------------------------------------
# T2-5 流体（Genesis 可用性 + Task8 既有证据）
# ---------------------------------------------------------------------------

_TASK8_SPH_EVIDENCE = Path(
    "/mnt/artifacts/simpraxis/phase2")  # 只作路径探测；具体文件由 glob 找


def probe_fluid() -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        import genesis
        out["genesis_version"] = getattr(genesis, "__version__", "?")
        out["import_ok"] = True
    except Exception as exc:                                   # noqa: BLE001
        out["import_ok"] = False
        out["import_error"] = f"{type(exc).__name__}: {exc}"
    sph = sorted(Path("/mnt/artifacts/simpraxis").rglob("*sph_ok*"))
    out["task8_sph_evidence"] = [str(p) for p in sph[:5]]
    out["note"] = ("Task8 Stage1 为**诚实负结果**（只读，不翻案）；Stage0 sph_ok 探针"
                   "（A800 1000 粒子 10 步坐标全 finite）独立成立。T2-5 的新实验须"
                   "**新预注册**（新问题实例/对照/判据/预算），不继承 85% 目标或 8 轮帽。")
    out["ok"] = bool(out.get("import_ok"))
    return out


# ---------------------------------------------------------------------------
# T1-3 Gazebo
# ---------------------------------------------------------------------------

_GAZEBO_NET = (
    "https://packages.osrfoundation.org/gazebo/ubuntu-stable/dists/jammy/Release",
    "https://github.com/gazebosim/gz-sim",
    "https://gazebosim.org/docs/latest/getstarted/",
)

_GAZEBO_CONTAINER_SCRIPT = r"""
set -eu
export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -qq
sudo apt-get install -y -qq --no-install-recommends curl gnupg lsb-release ca-certificates
curl -sSL https://packages.osrfoundation.org/gazebo.gpg -o /tmp/gz.gpg
sudo install -m 0644 /tmp/gz.gpg /usr/share/keyrings/gazebo.gpg
echo "deb [signed-by=/usr/share/keyrings/gazebo.gpg] http://packages.osrfoundation.org/gazebo/ubuntu-stable $(lsb_release -cs) main" \
  | sudo tee /etc/apt/sources.list.d/gazebo-stable.list >/dev/null
sudo apt-get update -qq
sudo apt-get install -y -qq --no-install-recommends gz-harmonic
gz sim --version
mkdir -p /work/gz && cd /work/gz
cat > shapes.sdf <<'SDF'
<?xml version="1.0"?>
<sdf version="1.9">
  <world name="default">
    <physics type="ode"><max_step_size>0.004</max_step_size></physics>
    <model name="ground"><static>true</static><link name="l">
      <collision name="c"><geometry><plane><normal>0 0 1</normal><size>10 10</size></plane></geometry></collision>
    </link></model>
    <model name="box"><pose>0 0 1 0 0 0</pose><link name="l">
      <collision name="c"><geometry><box><size>0.1 0.1 0.1</size></box></geometry></collision>
      <inertial><mass>1</mass></inertial>
    </link></model>
  </world>
</sdf>
timeout 300 gz sim -s -r -v 2 shapes.sdf > run.log 2>&1 &
GZ_PID=$!
for i in $(seq 1 60); do
  sleep 1
  if gz topic -l 2>/dev/null | grep -q '/world/default/pose/info'; then break; fi
done
echo "--- pose after ~10s:"
timeout 20 gz topic -e -t /world/default/pose/info -n 1 > pose.txt 2>/dev/null || true
grep -E 'name|z:' pose.txt | head -12 || true
kill $GZ_PID 2>/dev/null || true
wait $GZ_PID 2>/dev/null || true
echo "GAZEBO_PROBE_DONE"
"""


def _docker_py_run(script: str, *, timeout: int = 900,
                   image: str = TRACK_BASE_IMAGE) -> dict[str, Any]:
    """在任务容器内跑一段 bash（root 无关；runner 有免密 sudo），返回 rc/耗时/尾部输出。"""
    cmd = ["docker", "run", "--rm", "--network", "host", image,
           "bash", "-lc", script]
    t0 = time.perf_counter()
    run = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return {"image": image, "rc": run.returncode,
            "wall_s": round(time.perf_counter() - t0, 1),
            "stdout_tail": (run.stdout or "")[-4000:],
            "stderr_tail": (run.stderr or "")[-2000:]}


_TACTILE_CONTAINER_SCRIPT = r"""
set -eu
python3 -m pip install --quiet --disable-pip-version-check "mujoco==3.15.0"
python3 - <<'PY'
import mujoco
XML = '''
<mujoco>
  <option timestep="0.002"/>
  <worldbody>
    <geom name="floor" type="plane" size="1 1 0.1"/>
    <body name="pad" pos="0 0 0.05">
      <geom type="box" size="0.06 0.06 0.01" rgba=".8 .2 .2 1"/>
      <site name="touchsite" pos="0 0 0.012" size="0.02"/>
    </body>
    <body name="ball" pos="0 0 0.3">
      <freejoint/>
      <geom type="sphere" size="0.02" mass="0.2"/>
    </body>
  </worldbody>
  <sensor><touch name="touch" site="touchsite"/></sensor>
</mujoco>
'''
m = mujoco.MjModel.from_xml_string(XML); d = mujoco.MjData(m)
for _ in range(3000):
    mujoco.mj_step(m, d)
print(f"TACTILE_READING={d.sensordata[0]:.6f} EXPECTED={0.2*9.81:.6f} MUJOCO={mujoco.__version__}")
PY
echo TACTILE_PROBE_DONE
"""


def probe_tactile_container(*, timeout: int = 900) -> dict[str, Any]:
    res = _docker_py_run(_TACTILE_CONTAINER_SCRIPT, timeout=timeout)
    res["done_marker"] = "TACTILE_PROBE_DONE" in res["stdout_tail"]
    res["ok"] = res["rc"] == 0 and res["done_marker"]
    return res


def probe_gazebo(*, with_containers: bool = False, timeout: int = 900) -> dict[str, Any]:
    net = [_net(u, timeout=12) for u in _GAZEBO_NET]
    out: dict[str, Any] = {"net": net,
                           "official_size_note": "gz-harmonic 官方包 + 依赖，预计 300–700 MB 下载"}
    out["net_ok"] = all(n["ok"] for n in net)
    if not with_containers:
        out["container"] = {"skipped": True,
                            "reason": "未传 --with-containers（容器正控单列，需 docker 与磁盘）"}
        out["ok"] = out["net_ok"]
        return out
    with tempfile.TemporaryDirectory(prefix="gz_probe_") as td:
        cmd = ["docker", "run", "--rm", "--network", "host",
               "-v", f"{td}:/work/gz-host", TRACK_BASE_IMAGE,
               "bash", "-lc", _GAZEBO_CONTAINER_SCRIPT]
        t0 = time.perf_counter()
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out["container"] = {
            "image": TRACK_BASE_IMAGE,
            "rc": run.returncode,
            "wall_s": round(time.perf_counter() - t0, 1),
            "stdout_tail": (run.stdout or "")[-4000:],
            "stderr_tail": (run.stderr or "")[-2000:],
            "done_marker": "GAZEBO_PROBE_DONE" in (run.stdout or ""),
        }
    out["ok"] = out["net_ok"] and out["container"]["rc"] == 0 \
        and out["container"]["done_marker"]
    return out


# ---------------------------------------------------------------------------
# T1-5 RoboCasa
# ---------------------------------------------------------------------------

def probe_robocasa() -> dict[str, Any]:
    net = [_net("https://github.com/robocasa/robocasa", timeout=12),
           _net("https://pypi.tuna.tsinghua.edu.cn/simple/robosuite/", timeout=12),
           _net("https://robocasa.ai/docs/build/html/introduction/overview.html", timeout=12)]
    meta = _github_repo_size_kb("robocasa/robocasa")
    return {
        "net": net,
        "repo": meta,
        "dataset_optional": True,
        "verdict_note": ("依赖面：robosuite + mujoco + 资产（Repo size 见上；数据集可不下）。"
                         "安装耗时预计显著高于 Gazebo/触觉 → 本轮不进首批，进后续队列"),
        "ok": all(n["ok"] for n in net) and bool(meta.get("ok")),
    }


# ---------------------------------------------------------------------------
# T1-6 IsaacLab-Arena（前置条件登记，不安装）
# ---------------------------------------------------------------------------

_ISAAC_NET = (
    "https://github.com/isaac-sim/IsaacLab-Arena",
    "https://docs.isaacsim.omniverse.nvidia.com/latest/index.html",
)


def probe_isaac() -> dict[str, Any]:
    net = [_net(u, timeout=12) for u in _ISAAC_NET]
    drv = _driver_version()
    return {
        "net": net,
        "disk_free_gb_mnt": _disk_free_gb(),
        "driver_version": drv,
        "gpu": subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True, text=True).stdout.strip(),
        "install_this_round": False,
        "user_decision": ("2026-11-29 裁决：纳入后续复现队列，**不在 S2e 首批执行**；"
                          "实际执行时复核硬盘/驱动/Isaac Sim 获取条件；需账号/许可则停下报用户"),
        "verdict_note": "本轮只登记前置条件（deferred），不下载、不安装",
    }


# ---------------------------------------------------------------------------
# 矩阵装配
# ---------------------------------------------------------------------------

def verdict_for(item: str, probe: "dict[str, Any]") -> str:
    """单项判词（纯函数，可单测）：deferred > ok 否 → infeasible；否则按条目分档。"""
    if item == "T1-6":
        return "deferred"
    if not probe.get("ok"):
        return "infeasible"
    return "feasible" if item in ("T2-3", "T2-6") else "feasible_with_conditions"


def build_matrix(*, with_containers: bool = False) -> dict[str, Any]:
    probes: "dict[str, dict[str, Any]]" = {}
    probes["T2-3"] = probe_soft()
    probes["T2-6"] = probe_tactile()
    if with_containers:
        probes["T2-6"]["container"] = probe_tactile_container()
        probes["T2-6"]["ok"] = bool(probes["T2-6"].get("ok")) and \
            probes["T2-6"]["container"]["ok"]
    probes["T2-4"] = probe_twin()
    probes["T2-5"] = probe_fluid()
    probes["T1-3"] = probe_gazebo(with_containers=with_containers)
    probes["T1-5"] = probe_robocasa()
    probes["T1-6"] = probe_isaac()

    matrix: "list[dict[str, Any]]" = []
    for item, meta in ITEMS.items():
        p = probes[item]
        matrix.append({"item": item, **meta, "verdict": verdict_for(item, p), "probe": p})

    first_batch = [row["item"] for row in matrix
                   if row["verdict"] in ("feasible", "feasible_with_conditions")
                   and row["item"] in ("T1-3", "T2-6")]
    return {
        "schema": MATRIX_SCHEMA,
        "generated_at_iso": utc_now_iso_z(),
        "host": {"cpu_count": os.cpu_count(), "disk_free_gb_mnt": _disk_free_gb(),
                 "driver": _driver_version()},
        "items": matrix,
        "first_batch": first_batch,
        "first_batch_preselect": ["T1-3", "T2-6"],
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2e 阶段 1 可行性探针（零 LLM）")
    ap.add_argument("--with-containers", action="store_true",
                    help="额外在任务容器内跑 Gazebo 正控（需 docker）")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir) if args.out_dir else ensure_private_dir(
        rsi_s2e_feasibility_dir() / f"probe-{utc_now_iso_z().replace(':', '')}",
        mode=0o700)
    out_dir.mkdir(parents=True, exist_ok=True)
    matrix = build_matrix(with_containers=args.with_containers)
    path = out_dir / "feasibility_matrix.json"
    path.write_text(json.dumps(matrix, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    os.chmod(path, 0o600)
    print(json.dumps({row["item"]: row["verdict"] for row in matrix["items"]},
                     ensure_ascii=False))
    print(f"matrix: {path}")
    return 0 if all(row["verdict"] != "infeasible" for row in matrix["items"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
