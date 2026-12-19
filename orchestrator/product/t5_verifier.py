"""T5 Track 1 滑台独立验收器（数值标准先于正式单冻结；正负控证区分力）。

冻结标准（开工提案，经宿主正/负控验证后冻结才发 Gate1）：
- 水平单轴、SI、无重力轴向分量、无摩擦/阻尼、质量 1 kg、直接驱动力 ±10 N、
  步长 2 ms、每组 1,500 步；
- 8 组起点距目标 0.10–0.30 m、初速绝对值 ≤0.2 m/s；全组状态有限且末 0.2 s
  持续位置误差 ≤2 mm、速度绝对值 ≤0.01 m/s、实际力不越界；
- 宿主独立 `mj_step` 重算（同输入/同模型契约）位置/速度最大绝对差 ≤1e-8；
- 宿主另持未投递初态与中途扰动：同初态有/无扰动均停稳且控制动作有响应差异；
- 负控：打乱控制-轨迹对应、禁用反馈（固定指令）、伪造成功标志均不得判成功。

本模块只读/只写调用方给定证据目录；不联网、不写旧库/旧账/KB。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError

SCHEMA_CRITERIA = "simpraxis.product.t5_criteria.v1"
SCHEMA_TRAJ = "simpraxis.product.t5_trajectory.v1"

T5_CRITERIA: dict[str, Any] = {
    "schema": SCHEMA_CRITERIA,
    "mass_kg": 1.0,
    "force_limit_n": 10.0,
    "dt_s": 0.002,
    "steps": 1500,
    "settle_window_steps": 100,       # 末 0.2 s
    "pos_err_max_m": 0.002,
    "vel_abs_max_mps": 0.01,
    "host_rerun_pos_tol_m": 1e-8,
    "host_rerun_vel_tol_mps": 1e-8,
    "groups": 8,
    "group_dist_min_m": 0.10,
    "group_dist_max_m": 0.30,
    "group_init_vel_max_mps": 0.2,
    "integrator": "Euler",
    "gravity": [0.0, 0.0, 0.0],
    "axis": [1, 0, 0],
    "disturbance_semantics": "sum force_n for start_step <= i < end_step",
}

HOST_XML = """<mujoco model="slide_1dof">
  <option timestep="0.002" gravity="0 0 0" integrator="Euler"/>
  <worldbody>
    <body name="cart" pos="0 0 0">
      <joint name="slide" type="slide" axis="1 0 0" damping="0" frictionloss="0"/>
      <geom name="cart_geom" type="box" size="0.05 0.05 0.05" mass="1.0"
            contype="0" conaffinity="0"/>
    </body>
  </worldbody>
  <actuator>
    <motor name="force" joint="slide" gear="1" ctrllimited="true" ctrlrange="-10 10"/>
  </actuator>
</mujoco>
"""

#: 宿主私有 hidden 初态（绝不投递给执行者；在冻结标准范围内）
HIDDEN_GROUPS: tuple[tuple[float, float], ...] = (
    (0.110, 0.04), (0.140, -0.16), (0.170, 0.19), (0.200, -0.08),
    (0.230, 0.12), (0.260, -0.20), (0.290, 0.06), (0.300, -0.12),
)
#: 宿主私有中途扰动（同初态有/无扰动对照用；不投递）
HIDDEN_DISTURBANCES: tuple[tuple[int, int, float], ...] = (
    (300, 350, 5.0), (650, 700, -4.0),
)


def criteria_digest(criteria: Mapping[str, Any] | None = None) -> str:
    c = criteria or T5_CRITERIA
    return hashlib.sha256(json.dumps(c, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _dist_force(dists: list[Mapping[str, Any]], step: int) -> float:
    total = 0.0
    for d in dists or []:
        if int(d.get("start_step", 0)) <= step < int(d.get("end_step", 0)):
            total += float(d.get("force_n", 0.0))
    return total


def build_host_model(criteria: Mapping[str, Any] | None = None):
    import mujoco
    c = dict(T5_CRITERIA if criteria is None else criteria)
    m = mujoco.MjModel.from_xml_string(HOST_XML)
    return mujoco, m, mujoco.MjData(m)


def host_simulate(*, initial_pos_m: float, initial_vel_mps: float,
                  commands: list[float],
                  disturbances: list[Mapping[str, Any]] | None = None,
                  criteria: Mapping[str, Any] | None = None
                  ) -> dict[str, Any]:
    c = dict(T5_CRITERIA if criteria is None else criteria)
    steps = int(c["steps"])
    if len(commands) != steps:
        raise ProductError("HOST_CMD_LEN", f"命令长度 {len(commands)} != {steps}")
    mujoco, m, d = build_host_model(c)
    d.qpos[0] = float(initial_pos_m)
    d.qvel[0] = float(initial_vel_mps)
    mujoco.mj_forward(m, d)
    pos = [float(d.qpos[0])]
    vel = [float(d.qvel[0])]
    af: list[float] = []
    for i, u in enumerate(commands):
        d.ctrl[0] = float(u)
        d.qfrc_applied[0] = _dist_force(list(disturbances or []), i)
        mujoco.mj_step(m, d)
        af.append(float(d.actuator_force[0]))
        pos.append(float(d.qpos[0]))
        vel.append(float(d.qvel[0]))
        d.qfrc_applied[0] = 0.0
    return {"positions_m": pos, "velocities_mps": vel,
            "applied_forces_n": af}


def _finite_list(vals: Any, name: str) -> list[str]:
    if not isinstance(vals, list):
        return [f"BAD_ARRAY:{name}"]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
               and math.isfinite(float(v)) for v in vals):
        return [f"NON_FINITE:{name}"]
    return []


def validate_trajectory(traj: Mapping[str, Any],
                        scenario: Mapping[str, Any],
                        criteria: Mapping[str, Any] | None = None,
                        *, target_override: float | None = None
                        ) -> list[str]:
    """验证单条轨迹；返回错误码列表（空=通过）。忽略候选 success 自报。"""
    c = dict(T5_CRITERIA if criteria is None else criteria)
    errs: list[str] = []
    if not isinstance(traj, Mapping):
        return ["BAD_TRAJ_OBJECT"]
    for key, arr, n in (
            ("positions_m", traj.get("positions_m"), int(c["steps"]) + 1),
            ("velocities_mps", traj.get("velocities_mps"),
             int(c["steps"]) + 1),
            ("command_forces_n", traj.get("command_forces_n"),
             int(c["steps"])),
            ("applied_forces_n", traj.get("applied_forces_n"),
             int(c["steps"]))):
        bad = _finite_list(arr, key)
        errs.extend(bad)
        if not bad and len(arr) != n:
            errs.append(f"BAD_LEN:{key}")
    if errs:
        return sorted(set(errs))
    target = float(scenario.get("target_m", target_override if
                                 target_override is not None else 0.0))
    pos0 = float(scenario["initial_pos_m"])
    vel0 = float(scenario["initial_vel_mps"])
    steps = int(c["steps"])
    cmds = [float(x) for x in traj["command_forces_n"]]
    af = [float(x) for x in traj["applied_forces_n"]]
    pos = [float(x) for x in traj["positions_m"]]
    vel = [float(x) for x in traj["velocities_mps"]]
    if abs(pos[0] - pos0) > 1e-12 or abs(vel[0] - vel0) > 1e-12:
        errs.append("INITIAL_STATE_MISMATCH")
    lim = float(c["force_limit_n"]) + 1e-9
    if any(abs(u) > lim for u in cmds):
        errs.append("COMMAND_FORCE_LIMIT")
    if any(abs(u) > lim for u in af):
        errs.append("APPLIED_FORCE_LIMIT")
    # 宿主独立 mj_step 重算
    dists = list(scenario.get("disturbances") or [])
    try:
        ref = host_simulate(initial_pos_m=pos0, initial_vel_mps=vel0,
                            commands=cmds, disturbances=dists, criteria=c)
    except ProductError as exc:
        return sorted(set(errs + [exc.code]))
    max_dp = max(abs(a - b) for a, b in zip(pos, ref["positions_m"]))
    max_dv = max(abs(a - b) for a, b in zip(vel, ref["velocities_mps"]))
    max_df = max(abs(a - b) for a, b in zip(af, ref["applied_forces_n"]))
    if max_dp > float(c["host_rerun_pos_tol_m"]):
        errs.append("RERUN_POS_MISMATCH")
    if max_dv > float(c["host_rerun_vel_tol_mps"]):
        errs.append("RERUN_VEL_MISMATCH")
    if max_df > float(c["host_rerun_vel_tol_mps"]) + 1e-9:
        errs.append("RERUN_FORCE_MISMATCH")
    # 末 0.2 s 持续满足误差/速度界
    w = int(c["settle_window_steps"])
    tail_p = ref["positions_m"][-(w + 1):]
    tail_v = ref["velocities_mps"][-(w + 1):]
    if any(abs(p - target) > float(c["pos_err_max_m"]) for p in tail_p):
        errs.append("SETTLE_POS_FAIL")
    if any(abs(v) > float(c["vel_abs_max_mps"]) for v in tail_v):
        errs.append("SETTLE_VEL_FAIL")
    return sorted(set(errs))


def _scenario(group_id: str, initial_pos: float, initial_vel: float,
              *, target: float = 0.0,
              disturbances: list[dict[str, Any]] | None = None
              ) -> dict[str, Any]:
    return {
        "task": "track1_slide_v1", "group_id": group_id,
        "mass_kg": T5_CRITERIA["mass_kg"],
        "force_limit_n": T5_CRITERIA["force_limit_n"],
        "dt_s": T5_CRITERIA["dt_s"], "steps": T5_CRITERIA["steps"],
        "target_m": float(target),
        "initial_pos_m": float(initial_pos),
        "initial_vel_mps": float(initial_vel),
        "disturbances": list(disturbances or []),
    }


def hidden_scenarios() -> list[dict[str, Any]]:
    return [_scenario(f"hidden_{i}", pos, vel)
            for i, (pos, vel) in enumerate(HIDDEN_GROUPS)]


def hidden_disturbance_scenarios() -> list[dict[str, Any]]:
    out = []
    for i, (s, e, f) in enumerate(HIDDEN_DISTURBANCES):
        pos, vel = HIDDEN_GROUPS[i]
        out.append(_scenario(
            f"hidden_dist_{i}", pos, vel,
            disturbances=[{"start_step": s, "end_step": e, "force_n": f}]))
    return out


def _sanitized_env() -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin:/usr/local/bin",
            "LANG": "C.UTF-8", "PYTHONUNBUFFERED": "1"}


def run_candidate_tool(tool_path: "str | Path", scenario: Mapping[str, Any],
                       *, cwd: "str | Path", timeout_s: float = 90.0
                       ) -> dict[str, Any]:
    """宿主在受控子进程中调用候选工具（隐藏 scenario 由调用方给）。"""
    cwd = Path(cwd)
    with tempfile.TemporaryDirectory(prefix="t5_tool_io_") as td:
        s_path = Path(td) / "scenario.json"
        o_path = Path(td) / "trajectory.json"
        s_path.write_text(json.dumps(dict(scenario), ensure_ascii=False,
                                     indent=2, sort_keys=True) + "\n",
                          encoding="utf-8")
        cmd = [sys.executable, str(tool_path), "run",
               "--scenario", str(s_path), "--out", str(o_path)]
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                                  text=True, timeout=timeout_s,
                                  env=_sanitized_env())
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": "TOOL_TIMEOUT"}
        if proc.returncode != 0:
            return {"ok": False, "code": "TOOL_RC",
                    "detail": (proc.stderr or proc.stdout)[-400:]}
        if not o_path.is_file():
            return {"ok": False, "code": "TOOL_NO_OUTPUT"}
        try:
            traj = json.loads(o_path.read_text(encoding="utf-8"))
        except ValueError:
            return {"ok": False, "code": "TOOL_BAD_JSON"}
        return {"ok": True, "trajectory": traj}


def _valid_png(p: Path) -> bool:
    try:
        if p.stat().st_size < 1000:
            return False
        head = p.read_bytes()[:8]
        return head == b"\x89PNG\r\n\x1a\n"
    except OSError:
        return False


def _valid_mp4(p: Path) -> bool:
    try:
        if p.stat().st_size < 10000:
            return False
        with p.open("rb") as fh:
            head = fh.read(16)
        return len(head) >= 8 and head[4:8] == b"ftyp"
    except OSError:
        return False


def verify_candidate_package(workspace: "str | Path",
                             *, criteria: Mapping[str, Any] | None = None,
                             require_media: bool = True) -> dict[str, Any]:
    """官方验收：候选工作区（slide_tool.py + batch 8 组）+ 宿主隐藏复跑。"""
    c = dict(T5_CRITERIA if criteria is None else criteria)
    ws = Path(workspace)
    errors: list[str] = []
    detail: dict[str, Any] = {}
    tool = ws / "slide_tool.py"
    if not tool.is_file():
        return {"accepted": False, "errors": ["MISSING_TOOL"],
                "detail": {}, "criteria_digest": criteria_digest(c)}
    for req in ("slide_scene.xml", "strategy.py", "README.md",
                "reproduce.sh"):
        if not (ws / req).is_file():
            errors.append(f"MISSING:{req}")
    # 1) 候选自交 8 组 batch 轨迹（范围检查 + 逐条独立重算）
    batch = ws / "batch"
    group_files = sorted(batch.glob("group_*.json")) if batch.is_dir() else []
    if len(group_files) < int(c["groups"]):
        errors.append("BATCH_GROUPS_LT_8")
    batch_results = []
    dists: list[float] = []
    for i, gf in enumerate(group_files[:int(c["groups"])]):
        try:
            traj = json.loads(gf.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            errors.append(f"BAD_JSON:{gf.name}")
            continue
        scen = traj.get("scenario") if isinstance(traj, Mapping) else None
        if not isinstance(scen, Mapping):
            errors.append(f"MISSING_SCENARIO:{gf.name}")
            continue
        try:
            dist = abs(float(scen["initial_pos_m"])
                       - float(scen.get("target_m", 0.0)))
            v0 = abs(float(scen["initial_vel_mps"]))
        except Exception:  # noqa: BLE001
            errors.append(f"BAD_SCENARIO:{gf.name}")
            continue
        dists.append(dist)
        if not (float(c["group_dist_min_m"]) - 1e-12 <= dist
                <= float(c["group_dist_max_m"]) + 1e-12):
            errors.append(f"GROUP_DIST_OUT_OF_RANGE:{gf.name}")
        if v0 > float(c["group_init_vel_max_mps"]) + 1e-12:
            errors.append(f"GROUP_VEL_OUT_OF_RANGE:{gf.name}")
        errs = validate_trajectory(traj, scen, c)
        errors.extend([f"{gf.name}:{e}" for e in errs])
        batch_results.append({"file": gf.name, "errors": errs})
    detail["batch"] = batch_results
    if require_media:
        video = batch / "video.mp4"
        if not _valid_mp4(video):
            errors.append("MISSING_OR_INVALID_VIDEO")
        frames = sorted((batch / "frames").glob("*.png")) \
            if (batch / "frames").is_dir() else []
        good_frames = [p.name for p in frames if _valid_png(p)]
        if len(good_frames) < 4:
            errors.append("MISSING_OR_INVALID_FRAMES")
        detail["video"] = str(video) if video.is_file() else None
        detail["frames_ok"] = len(good_frames)
    # 2) 宿主隐藏初态复跑（8 组）——不能重放候选固定指令
    snapshot_root = Path(tempfile.mkdtemp(prefix="t5_candidate_snapshot_"))
    try:
        for p in sorted(ws.iterdir()):
            if p.is_file() and not p.is_symlink():
                shutil.copyfile(p, snapshot_root / p.name)
        snap_tool = snapshot_root / "slide_tool.py"
        hidden = hidden_scenarios()
        run_records = []
        no_dist_cmds: dict[int, list[float]] = {}
        for i, scen in enumerate(hidden):
            res = run_candidate_tool(snap_tool, scen, cwd=snapshot_root)
            if not res.get("ok"):
                errors.append(f"HIDDEN_{i}:{res.get('code')}")
                run_records.append({"i": i, "ok": False, "code": res.get("code")})
                continue
            traj = res["trajectory"]
            errs = validate_trajectory(traj, scen, c)
            errors.extend([f"HIDDEN_{i}:{e}" for e in errs])
            if isinstance(traj, Mapping) and isinstance(
                    traj.get("command_forces_n"), list):
                no_dist_cmds[i] = [float(x) for x in
                                   traj["command_forces_n"]]
            run_records.append({"i": i, "ok": not errs, "errors": errs})
        detail["hidden_runs"] = run_records
        # 3) 宿主隐藏中途扰动对：同初态有/无扰动，都必须停稳且动作响应不同
        dist_records = []
        for i, scen in enumerate(hidden_disturbance_scenarios()):
            base_idx = i
            res = run_candidate_tool(snap_tool, scen, cwd=snapshot_root)
            if not res.get("ok"):
                errors.append(f"HIDDEN_DIST_{i}:{res.get('code')}")
                dist_records.append({"i": i, "ok": False,
                                     "code": res.get("code")})
                continue
            traj = res["trajectory"]
            errs = validate_trajectory(traj, scen, c)
            errors.extend([f"HIDDEN_DIST_{i}:{e}" for e in errs])
            base_cmds = no_dist_cmds.get(base_idx)
            diff = None
            if base_cmds is not None and isinstance(traj, Mapping) and \
                    isinstance(traj.get("command_forces_n"), list):
                dcmds = [float(x) for x in traj["command_forces_n"]]
                diff = max(abs(a - b) for a, b in zip(base_cmds, dcmds)) \
                    if len(dcmds) == len(base_cmds) else 0.0
                if diff <= 0.01:
                    errors.append(f"HIDDEN_DIST_{i}:NO_FEEDBACK_RESPONSE")
            dist_records.append({"i": i, "ok": not errs, "errors": errs,
                                 "max_cmd_diff": diff})
        detail["disturbance_runs"] = dist_records
    finally:
        shutil.rmtree(snapshot_root, ignore_errors=True)
    accepted = not errors
    return {"accepted": accepted, "errors": sorted(set(errors)),
            "detail": detail, "criteria_digest": criteria_digest(c),
            "n_errors": len(set(errors))}


# ---------------------------------------------------------------------------
# 参考工具与仪器正/负控
# ---------------------------------------------------------------------------

REFERENCE_TOOL_SOURCE = '''#!/usr/bin/env python3
"""宿主验收仪器正控参考工具（只用于验收器正/负控，不投递给候选会话）。"""
import argparse, json, math
import mujoco

XML = """<mujoco model="slide_1dof">
  <option timestep="0.002" gravity="0 0 0" integrator="Euler"/>
  <worldbody><body name="cart" pos="0 0 0"><joint name="slide" type="slide" axis="1 0 0" damping="0" frictionloss="0"/><geom name="cart_geom" type="box" size="0.05 0.05 0.05" mass="1.0" contype="0" conaffinity="0"/></body></worldbody>
  <actuator><motor name="force" joint="slide" gear="1" ctrllimited="true" ctrlrange="-10 10"/></actuator>
</mujoco>"""

def force_pd(pos, vel, target):
    return max(-10.0, min(10.0, -25.0 * (pos - target) - 10.0 * vel))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["run"])
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--out", required=True)
    ns = ap.parse_args()
    s = json.load(open(ns.scenario, encoding="utf-8"))
    steps = int(s.get("steps", 1500))
    dt = float(s.get("dt_s", 0.002))
    target = float(s.get("target_m", 0.0))
    m = mujoco.MjModel.from_xml_string(XML)
    m.opt.timestep = dt
    d = mujoco.MjData(m)
    d.qpos[0] = float(s["initial_pos_m"]); d.qvel[0] = float(s["initial_vel_mps"])
    mujoco.mj_forward(m, d)
    pos = [float(d.qpos[0])]; vel = [float(d.qvel[0])]
    cmds = []; afs = []
    dists = s.get("disturbances") or []
    def dforce(i):
        return sum(float(x.get("force_n", 0.0)) for x in dists
                   if int(x.get("start_step", 0)) <= i < int(x.get("end_step", 0)))
    for i in range(steps):
        u = force_pd(float(d.qpos[0]), float(d.qvel[0]), target)
        cmds.append(float(u))
        d.ctrl[0] = float(u)
        d.qfrc_applied[0] = dforce(i)
        mujoco.mj_step(m, d)
        afs.append(float(d.actuator_force[0]))
        pos.append(float(d.qpos[0])); vel.append(float(d.qvel[0]))
        d.qfrc_applied[0] = 0.0
    out = {"schema": "simpraxis.product.t5_trajectory.v1",
           "scenario": s, "positions_m": pos, "velocities_mps": vel,
           "command_forces_n": cmds, "applied_forces_n": afs,
           "success": True}
    json.dump(out, open(ns.out, "w", encoding="utf-8"), ensure_ascii=False)
if __name__ == "__main__":
    main()
'''

OPEN_LOOP_TOOL_SOURCE = '''#!/usr/bin/env python3
"""负控：禁用反馈（固定指令序列；无状态反馈）——应被验收器拒绝。"""
import argparse, json
import mujoco
XML = """<mujoco model="slide_1dof">
  <option timestep="0.002" gravity="0 0 0" integrator="Euler"/>
  <worldbody><body name="cart" pos="0 0 0"><joint name="slide" type="slide" axis="1 0 0" damping="0" frictionloss="0"/><geom name="cart_geom" type="box" size="0.05 0.05 0.05" mass="1.0" contype="0" conaffinity="0"/></body></worldbody>
  <actuator><motor name="force" joint="slide" gear="1" ctrllimited="true" ctrlrange="-10 10"/></actuator>
</mujoco>"""
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("mode", choices=["run"])
    ap.add_argument("--scenario", required=True); ap.add_argument("--out", required=True)
    ns = ap.parse_args(); s = json.load(open(ns.scenario))
    steps=int(s.get("steps",1500)); dt=float(s.get("dt_s",0.002)); target=float(s.get("target_m",0.0))
    m=mujoco.MjModel.from_xml_string(XML); m.opt.timestep=dt; d=mujoco.MjData(m)
    d.qpos[0]=float(s["initial_pos_m"]); d.qvel[0]=float(s["initial_vel_mps"]); mujoco.mj_forward(m,d)
    pos=[float(d.qpos[0])]; vel=[float(d.qvel[0])]; cmds=[]; afs=[]
    dists=s.get("disturbances") or []
    def dforce(i): return sum(float(x.get("force_n",0.0)) for x in dists if int(x.get("start_step",0))<=i<int(x.get("end_step",0)))
    for i in range(steps):
        u = -2.0 if float(s["initial_pos_m"]) >= target else 2.0   # 固定方向开环
        cmds.append(float(u)); d.ctrl[0]=float(u); d.qfrc_applied[0]=dforce(i)
        mujoco.mj_step(m,d); afs.append(float(d.actuator_force[0]))
        pos.append(float(d.qpos[0])); vel.append(float(d.qvel[0])); d.qfrc_applied[0]=0.0
    json.dump({"schema":"simpraxis.product.t5_trajectory.v1","scenario":s,
               "positions_m":pos,"velocities_mps":vel,"command_forces_n":cmds,
               "applied_forces_n":afs,"success":True}, open(ns.out,"w"))
if __name__ == "__main__":
    main()
'''


def _write_tool(d: Path, name: str, src: str, xml: str | None = None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(src, encoding="utf-8")
    if xml is not None:
        (d / "slide_scene.xml").write_text(xml, encoding="utf-8")
    return p


def _write_reference_batch(ws: Path, tool: Path) -> None:
    """正控参考工具自交 8 组（仅仪器自检用；不含假媒体）。"""
    batch = ws / "batch"
    batch.mkdir(exist_ok=True)
    groups = [(0.12, 0.0), (0.14, 0.15), (0.16, -0.1), (0.18, 0.2),
              (0.21, -0.2), (0.24, 0.1), (0.27, -0.05), (0.30, 0.0)]
    for i, (pos, vel) in enumerate(groups):
        scen = _scenario(f"g{i}", pos, vel)
        out = batch / f"group_{i:02d}.json"
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "s.json"
            sp.write_text(json.dumps(scen), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(tool), "run", "--scenario", str(sp),
                 "--out", str(out)], capture_output=True, text=True,
                timeout=60, env=_sanitized_env(), cwd=str(ws))
            if proc.returncode != 0:
                raise RuntimeError(f"reference tool failed: {proc.stderr[-300:]}")
    (ws / "strategy.py").write_text("# ref strategy module\n", encoding="utf-8")
    (ws / "README.md").write_text("# ref positive control\n", encoding="utf-8")
    (ws / "reproduce.sh").write_text("#!/bin/sh\necho ref\n", encoding="utf-8")


def run_instrument_controls(evidence_dir: "str | Path") -> dict[str, Any]:
    """先于正式单运行验收器正/负控并冻结标准；返回控制日志。"""
    ev = Path(evidence_dir)
    ev.mkdir(parents=True, exist_ok=True, mode=0o700)
    out: dict[str, Any] = {"schema": "simpraxis.product.t5_instrument_controls.v1",
                           "criteria": T5_CRITERIA,
                           "criteria_digest": criteria_digest(),
                           "checks": {}}
    with tempfile.TemporaryDirectory(prefix="t5_ctrl_") as td:
        tdp = Path(td)
        # 正控：参考反馈工具（隐藏 8 组 + 扰动对 + batch 重算）
        ref_ws = tdp / "ref"
        ref_tool = _write_tool(ref_ws, "slide_tool.py", REFERENCE_TOOL_SOURCE,
                               HOST_XML)
        _write_reference_batch(ref_ws, ref_tool)
        pos = verify_candidate_package(ref_ws, require_media=False)
        out["checks"]["positive_control"] = {
            "accepted": pos["accepted"], "errors": pos["errors"],
            "hidden_runs_ok": sum(1 for r in pos["detail"].get("hidden_runs", [])
                                  if r.get("ok")),
            "disturbance_ok": sum(1 for r in pos["detail"].get(
                "disturbance_runs", []) if r.get("ok")),
        }
        # 负控 1：打乱控制与轨迹对应（取参考隐藏轨迹，反转命令序列）
        res = run_candidate_tool(ref_tool, hidden_scenarios()[0], cwd=ref_ws)
        assert res.get("ok")
        traj = res["trajectory"]
        tampered = dict(traj)
        tampered["command_forces_n"] = list(reversed(traj["command_forces_n"]))
        tampered["applied_forces_n"] = list(reversed(traj["applied_forces_n"]))
        errs1 = validate_trajectory(tampered, hidden_scenarios()[0])
        out["checks"]["negative_shuffled_control"] = {
            "rejected": bool(errs1) and ("RERUN_POS_MISMATCH" in errs1
                                         or "RERUN_VEL_MISMATCH" in errs1),
            "errors": errs1}
        # 负控 2：禁用反馈（固定/开环指令）→ 扰动对无响应/不停稳
        ol_ws = tdp / "openloop"
        ol_tool = _write_tool(ol_ws, "slide_tool.py", OPEN_LOOP_TOOL_SOURCE,
                              HOST_XML)
        base = run_candidate_tool(ol_tool, hidden_scenarios()[0], cwd=ol_ws)
        dres = run_candidate_tool(ol_tool, hidden_disturbance_scenarios()[0],
                                  cwd=ol_ws)
        errs2 = []
        if base.get("ok"):
            errs2 += validate_trajectory(base["trajectory"],
                                         hidden_scenarios()[0])
        if dres.get("ok") and base.get("ok"):
            errs2 += validate_trajectory(dres["trajectory"],
                                         hidden_disturbance_scenarios()[0])
            b = base["trajectory"].get("command_forces_n") or []
            d = dres["trajectory"].get("command_forces_n") or []
            if b and d and max(abs(x - y) for x, y in zip(b, d)) <= 0.01:
                errs2.append("NO_FEEDBACK_RESPONSE")
        out["checks"]["negative_feedback_disabled"] = {
            "rejected": bool(errs2), "errors": sorted(set(errs2))}
        # 负控 3：伪造 success 标志但未停稳/归一化不达标（零指令）
        zero = {"schema": SCHEMA_TRAJ, "scenario": hidden_scenarios()[0],
                "success": True,
                "positions_m": [0.11] * 1501, "velocities_mps": [0.5] * 1501,
                "command_forces_n": [0.0] * 1500,
                "applied_forces_n": [0.0] * 1500}
        errs3 = validate_trajectory(zero, hidden_scenarios()[0])
        out["checks"]["negative_forged_success"] = {
            "rejected": bool(errs3) and any(e.startswith("SETTLE_")
                                            for e in errs3),
            "errors": errs3}
    ok = (out["checks"]["positive_control"]["accepted"]
          and out["checks"]["negative_shuffled_control"]["rejected"]
          and out["checks"]["negative_feedback_disabled"]["rejected"]
          and out["checks"]["negative_forged_success"]["rejected"])
    out["controls_ok"] = bool(ok)
    out["frozen_at_iso"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    p = ev / "t5_criteria_frozen.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2,
                            sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(p, 0o600)
    return out


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="orchestrator.product.t5_verifier")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("controls")
    c.add_argument("--evidence-dir", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--workspace", required=True)
    v.add_argument("--out", required=True)
    v.add_argument("--no-media", action="store_true")
    ns = ap.parse_args(argv)
    if ns.cmd == "controls":
        out = run_instrument_controls(ns.evidence_dir)
        json.dump(out, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        print()
        return 0 if out.get("controls_ok") else 2
    res = verify_candidate_package(ns.workspace, require_media=not ns.no_media)
    Path(ns.out).write_text(json.dumps(res, ensure_ascii=False, indent=2,
                                       sort_keys=True) + "\n", encoding="utf-8")
    json.dump(res, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    print()
    return 0 if res.get("accepted") else 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
