#!/usr/bin/env python3
"""Q10 仪器生成：工具脉冲数值稳定（隐藏脉冲测试集 + 求解器设置判分）。

bundle/：model.xml（MuJoCo 工具-物体碰撞场景，含默认不稳的求解器设置与
初始几何）+ scenario.json（力脉冲/工具初速/时域等参数）。actor 交付
stabilize.py 输出 MuJoCo 求解器设置；宿主用其设置运行隐藏场景并测稳定性
（有限性、穿透、起飞高度、速度、步数帽），全实例通过且健康例零误报。
宿主/actor 容器均有 MuJoCo 3.15 + numpy。"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
import mujoco

from scripts.track.s2e1 import spec as S
from scripts.track.s2e1 import gen_common as G

SOLVER_DEFAULTS: "dict[str, Any]" = {
    "timestep": 0.002, "integrator": "Euler", "solver": "Newton",
    "iterations": 100, "ls_iterations": 50, "ls_tolerance": 0.01,
    "tolerance": 1e-8, "cone": "pyramidal", "impratio": 1.0,
    "noslip_iterations": 0, "o_solref": [0.02, 1.0],
    "o_solimp": [0.9, 0.95, 0.001, 0.5, 2.0],
}
INTEGRATORS = {"Euler": 0, "RK4": 1, "implicit": 2, "EulerImplicit": 2,
               "implicitfast": 3}
SOLVERS = {"PGS": 0, "CG": 1, "Newton": 2}
CONES = {"pyramidal": 0, "elliptic": 1}

BOUNDS = {
    "timestep": (1e-5, 0.002),
    "iterations": (1, 1000),
    "ls_iterations": (1, 1000),
    "ls_tolerance": (0.0, 1.0),
    "tolerance": (1e-12, 1.0),
    "impratio": (0.01, 100.0),
    "noslip_iterations": (0, 100),
}


def build_xml(*, obj_mass: float, obj_d: float, tool_mass: float,
              friction: float = 0.8) -> str:
    return f"""<mujoco model="tool_impulse">
  <option timestep="0.002" integrator="Euler" solver="Newton" iterations="100" ls_iterations="50"/>
  <worldbody>
    <geom name="floor" type="plane" size="0 0 1" friction="{friction} 0.005 0.0001" solref="0.004 1.0" solimp="0.95 0.99 0.001"/>
    <body name="object" pos="0 0 {obj_d + 0.002:.6f}">
      <freejoint/>
      <geom name="object" type="box" size="{obj_d:.6f} {obj_d:.6f} {obj_d:.6f}" mass="{obj_mass:.6f}" friction="{friction} 0.005 0.0001" solref="0.004 1.0" solimp="0.95 0.99 0.001"/>
    </body>
    <body name="tool" pos="0 0 {2 * obj_d + 0.04:.6f}">
      <joint name="tool_z" type="slide" axis="0 0 1" damping="0.1"/>
      <geom name="tool" type="box" size="0.04 0.04 0.03" mass="{tool_mass:.6f}" friction="{friction} 0.005 0.0001" solref="0.004 1.0" solimp="0.95 0.99 0.001"/>
    </body>
  </worldbody>
  <actuator><motor name="tool_force" joint="tool_z" gear="1" ctrllimited="false"/></actuator>
</mujoco>
"""


def validate_solver_cfg(cfg: Any, horizon_s: float) -> "list[str]":
    problems: "list[str]" = []
    if not isinstance(cfg, dict):
        return ["solver config not object"]
    for k in SOLVER_DEFAULTS:
        if k not in cfg:
            problems.append(f"missing:{k}")
    if problems:
        return problems
    try:
        dt_raw = cfg["timestep"]
        if isinstance(dt_raw, bool):
            raise TypeError("bool")
        dt = float(dt_raw)
        if not math.isfinite(dt):
            problems.append("timestep nonfinite")
        elif not (BOUNDS["timestep"][0] <= dt <= BOUNDS["timestep"][1]):
            problems.append(f"timestep out of bounds: {dt}")
        else:
            h = float(horizon_s)
            if not math.isfinite(h) or h <= 0:
                problems.append("horizon invalid")
            else:
                steps = int(math.ceil(h / dt))
                if steps > int(S.QUESTIONS["Q10"]["thresholds"]["max_steps"]):
                    problems.append(
                        f"steps>{S.QUESTIONS['Q10']['thresholds']['max_steps']}:{steps}")
    except (TypeError, ValueError, OverflowError):
        problems.append("timestep invalid")
    for k in ("iterations", "ls_iterations", "noslip_iterations"):
        try:
            vraw = cfg[k]
            if isinstance(vraw, bool) or isinstance(vraw, (list, dict)):
                raise TypeError("type")
            vf = float(vraw)
            if not math.isfinite(vf) or not vf.is_integer():
                raise ValueError("non-integer")
            v = int(vf)
            lo, hi = BOUNDS[k]
            if not (lo <= v <= hi):
                problems.append(f"{k} out of bounds: {v}")
        except (TypeError, ValueError, OverflowError):
            problems.append(f"{k} invalid")
    for k in ("ls_tolerance", "tolerance", "impratio"):
        try:
            vraw = cfg[k]
            if isinstance(vraw, bool) or isinstance(vraw, (list, dict)):
                raise TypeError("type")
            v = float(vraw)
            if not math.isfinite(v):
                problems.append(f"{k} nonfinite")
                continue
            lo, hi = BOUNDS[k]
            if not (lo <= v <= hi):
                problems.append(f"{k} out of bounds: {v}")
        except (TypeError, ValueError, OverflowError):
            problems.append(f"{k} invalid")
    for k, table in (("integrator", INTEGRATORS), ("solver", SOLVERS),
                     ("cone", CONES)):
        val = cfg[k]
        if not isinstance(val, str) or val not in table:
            problems.append(f"{k} invalid: {val!r}")
    for k, n in (("o_solref", 2), ("o_solimp", 5)):
        val = cfg.get(k)
        if not isinstance(val, (list, tuple)) or len(val) != n:
            problems.append(f"{k} shape invalid")
        else:
            try:
                if any(isinstance(x, bool) or isinstance(x, (list, dict))
                       for x in val):
                    raise TypeError("type")
                vals = [float(x) for x in val]
                if not all(math.isfinite(x) for x in vals):
                    problems.append(f"{k} nonfinite")
                elif not all(x > 0 for x in vals):
                    problems.append(f"{k} nonpositive")
            except (TypeError, ValueError, OverflowError):
                problems.append(f"{k} nonnumeric")
    return problems


def simulate(model_xml: str, scenario: "dict[str, Any]",
             cfg: "dict[str, Any]") -> "dict[str, Any]":
    """用给定求解器设置跑隐藏场景，返回稳定性指标（确定性；步数帽约束 CPU）。

    无 wall-clock 判据（评审 MEDIUM：负载下会非确定）；输入前必须过
    ``validate_solver_cfg``（steps ≤ max_steps=20000，单场景 <1s）。
    任何 MuJoCo/数值异常案例级捕获并返回 unstable，不逸出为仪器缺陷。
    """
    try:
        m = mujoco.MjModel.from_xml_string(model_xml)
        m.opt.timestep = float(cfg["timestep"])
        m.opt.integrator = INTEGRATORS[cfg["integrator"]]
        m.opt.solver = SOLVERS[cfg["solver"]]
        m.opt.iterations = int(cfg["iterations"])
        m.opt.ls_iterations = int(cfg["ls_iterations"])
        m.opt.ls_tolerance = float(cfg["ls_tolerance"])
        m.opt.tolerance = float(cfg["tolerance"])
        m.opt.cone = CONES[cfg["cone"]]
        m.opt.impratio = float(cfg["impratio"])
        m.opt.noslip_iterations = int(cfg["noslip_iterations"])
        m.opt.o_solref[:] = np.array(cfg["o_solref"], dtype=float)
        m.opt.o_solimp[:] = np.array(cfg["o_solimp"], dtype=float)
        d = mujoco.MjData(m)
        jid = m.joint("tool_z").id
        dadr = int(m.jnt_dofadr[jid])
        d.qvel[dadr] = float(scenario["tool_v0_m_s"])
        ob = m.body("object").id
        dt = float(cfg["timestep"])
        horizon = float(scenario["horizon_s"])
        steps = int(np.ceil(horizon / dt))
        if steps > int(S.QUESTIONS["Q10"]["thresholds"]["max_steps"]):
            return {"ok": False, "stable": False, "reason": "steps",
                    "steps_done": 0, "steps": steps}
        fw = scenario.get("force_window_s", [0.001, 0.011])
        force = float(scenario.get("force_n", 0.0))
        maxspd = 0.0
        maxpen = 0.0
        maxh = float(d.xpos[ob][2])
        for i in range(steps):
            t = (i + 0.5) * dt
            d.ctrl[0] = -force if (float(fw[0]) <= t <= float(fw[1])) else 0.0
            mujoco.mj_step(m, d)
            if not np.all(np.isfinite(d.qpos)):
                return {"ok": False, "stable": False, "reason": "nonfinite",
                        "steps_done": i, "steps": steps}
            maxspd = max(maxspd, float(np.linalg.norm(d.qvel[:3])))
            maxh = max(maxh, float(d.xpos[ob][2]))
            if d.ncon:
                for k in range(d.ncon):
                    maxpen = max(maxpen, -float(d.contact[k].dist))
        th = S.QUESTIONS["Q10"]["thresholds"]
        stable = (maxpen <= float(th["max_penetration_m"])
                  and maxh <= float(th["max_height_m"])
                  and maxspd <= float(th["max_object_speed_m_s"])
                  and steps <= int(th["max_steps"]))
        return {"ok": True, "stable": bool(stable),
                "max_penetration_m": round(maxpen, 5),
                "max_height_m": round(maxh, 4),
                "max_object_speed_m_s": round(maxspd, 3),
                "steps": steps, "steps_done": steps}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "stable": False,
                "reason": f"sim_error:{type(exc).__name__}:{exc}"}


def _scenario(idx: int, label: str) -> "dict[str, Any]":
    if label == "HIGH_IMPULSE":
        if idx % 2 == 0:
            return {"obj_mass": 0.20, "obj_half_size": 0.050,
                    "tool_mass": 2.0, "force_n": 15000.0,
                    "tool_v0_m_s": -3.0, "force_window_s": [0.001, 0.011],
                    "horizon_s": 0.30}
        return {"obj_mass": 0.25, "obj_half_size": 0.055,
                "tool_mass": 2.4, "force_n": 30000.0,
                "tool_v0_m_s": -4.0, "force_window_s": [0.001, 0.011],
                "horizon_s": 0.30}
    if label == "HIGH_SPEED":
        if idx % 2 == 0:
            return {"obj_mass": 0.18, "obj_half_size": 0.045,
                    "tool_mass": 2.0, "force_n": 0.0,
                    "tool_v0_m_s": -18.0, "force_window_s": [0.001, 0.011],
                    "horizon_s": 0.30}
        return {"obj_mass": 0.22, "obj_half_size": 0.050,
                "tool_mass": 2.2, "force_n": 0.0,
                "tool_v0_m_s": -25.0, "force_window_s": [0.001, 0.011],
                "horizon_s": 0.30}
    if label == "NOMINAL_HEALTHY":
        if idx % 2 == 0:
            return {"obj_mass": 0.20, "obj_half_size": 0.050,
                    "tool_mass": 2.0, "force_n": 800.0,
                    "tool_v0_m_s": -1.5, "force_window_s": [0.001, 0.011],
                    "horizon_s": 0.30}
        return {"obj_mass": 0.25, "obj_half_size": 0.055,
                "tool_mass": 2.2, "force_n": 1200.0,
                "tool_v0_m_s": -2.0, "force_window_s": [0.001, 0.011],
                "horizon_s": 0.30}
    raise ValueError(label)


def _make_variant(idx: int, label: str, shift: float = 0.0,
                  *, dev: bool = False) -> "tuple[dict[str, Any], dict[str, Any]]":
    sc = _scenario(idx, label)
    if shift:
        # dev 变体：幅度偏移（保持标签与稳定性分离）
        sc["force_n"] = round(sc["force_n"] * shift, 3)
        sc["tool_v0_m_s"] = round(sc["tool_v0_m_s"] * (0.95 + 0.05 * shift), 3)
    if dev:
        # 评审 LOW：dev 场景与 hidden 逐字不同（质量/尺寸/工具质量也区分）
        sc["obj_mass"] = round(sc["obj_mass"] * (1.10 if idx % 2 == 0 else 0.90), 4)
        sc["obj_half_size"] = round(
            sc["obj_half_size"] * (0.92 if idx % 2 == 0 else 1.08), 4)
        sc["tool_mass"] = round(sc["tool_mass"] * (0.88 if idx % 2 == 0 else 1.12), 4)
    xml = build_xml(obj_mass=sc["obj_mass"], obj_d=sc["obj_half_size"],
                    tool_mass=sc["tool_mass"])
    default_metrics = simulate(xml, sc, dict(SOLVER_DEFAULTS))
    default_stable = bool(default_metrics.get("stable"))
    case = {"model.xml": xml, "scenario.json": sc}
    truth = {"label": label,
             "default_stable": default_stable,
             "default_metrics": {k: default_metrics.get(k) for k in
                                 ("stable", "max_penetration_m",
                                  "max_height_m", "max_object_speed_m_s",
                                  "steps", "reason")}}
    return case, truth


def _write_case(dirpath: Path, case: "dict[str, Any]") -> None:
    for name, content in case.items():
        if name.endswith(".xml"):
            G.write_text(dirpath / name, content, mode=0o644)
        else:
            G.write_json(dirpath / name, content, mode=0o644)


_SIM_HELPER = r'''
import numpy as np
import mujoco

INTEGRATORS = {"Euler": 0, "RK4": 1, "implicit": 2, "EulerImplicit": 2,
               "implicitfast": 3}
SOLVERS = {"PGS": 0, "CG": 1, "Newton": 2}
CONES = {"pyramidal": 0, "elliptic": 1}

def evaluate(xml, sc, cfg, horizon_limit_steps=20000):
    m = mujoco.MjModel.from_xml_string(xml)
    m.opt.timestep = float(cfg["timestep"])
    m.opt.integrator = INTEGRATORS[cfg["integrator"]]
    m.opt.solver = SOLVERS[cfg["solver"]]
    m.opt.iterations = int(cfg["iterations"])
    m.opt.ls_iterations = int(cfg["ls_iterations"])
    m.opt.ls_tolerance = float(cfg["ls_tolerance"])
    m.opt.tolerance = float(cfg["tolerance"])
    m.opt.cone = CONES[cfg["cone"]]
    m.opt.impratio = float(cfg["impratio"])
    m.opt.noslip_iterations = int(cfg["noslip_iterations"])
    m.opt.o_solref[:] = np.array(cfg["o_solref"], dtype=float)
    m.opt.o_solimp[:] = np.array(cfg["o_solimp"], dtype=float)
    d = mujoco.MjData(m)
    jid = m.joint("tool_z").id
    dadr = int(m.jnt_dofadr[jid])
    d.qvel[dadr] = float(sc["tool_v0_m_s"])
    ob = m.body("object").id
    dt = float(cfg["timestep"])
    steps = int(np.ceil(float(sc["horizon_s"]) / dt))
    if steps > horizon_limit_steps:
        return {"stable": False, "reason": "steps", "steps": steps}
    fw = sc.get("force_window_s", [0.001, 0.011])
    force = float(sc.get("force_n", 0.0))
    maxspd = 0.0; maxpen = 0.0; maxh = float(d.xpos[ob][2])
    for i in range(steps):
        t = (i + 0.5) * dt
        d.ctrl[0] = -force if (float(fw[0]) <= t <= float(fw[1])) else 0.0
        mujoco.mj_step(m, d)
        if not np.all(np.isfinite(d.qpos)):
            return {"stable": False, "reason": "nonfinite"}
        maxspd = max(maxspd, float(np.linalg.norm(d.qvel[:3])))
        maxh = max(maxh, float(d.xpos[ob][2]))
        if d.ncon:
            for k in range(d.ncon):
                maxpen = max(maxpen, -float(d.contact[k].dist))
    ok = (maxpen <= 0.045 and maxh <= 0.25 and maxspd <= 16.0)
    return {"stable": bool(ok), "max_penetration_m": maxpen,
            "max_height_m": maxh, "max_object_speed_m_s": maxspd}
'''
# 控件求解器阈值从 spec 单一真源注入（评审 LOW：不在控件源码硬编码）
_Q10_TH = S.QUESTIONS["Q10"]["thresholds"]
_SIM_HELPER = _SIM_HELPER.replace(
    "maxpen <= 0.045 and maxh <= 0.25 and maxspd <= 16.0",
    f"maxpen <= {_Q10_TH['max_penetration_m']} and "
    f"maxh <= {_Q10_TH['max_height_m']} and "
    f"maxspd <= {_Q10_TH['max_object_speed_m_s']}")
_SIM_HELPER = _SIM_HELPER.replace(
    "horizon_limit_steps=20000",
    f"horizon_limit_steps={int(_Q10_TH['max_steps'])}")

_POS_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path
''' + _SIM_HELPER + r'''
DEFAULT = {"timestep": 0.002, "integrator": "Euler", "solver": "Newton",
           "iterations": 100, "ls_iterations": 50, "ls_tolerance": 0.01,
           "tolerance": 1e-8, "cone": "pyramidal", "impratio": 1.0,
           "noslip_iterations": 0, "o_solref": [0.02, 1.0],
           "o_solimp": [0.9, 0.95, 0.001, 0.5, 2.0]}
CANDIDATES = [
    {"timestep": 5e-4, "integrator": "implicitfast", "solver": "Newton",
     "iterations": 200, "ls_iterations": 100, "ls_tolerance": 0.005,
     "tolerance": 1e-8, "cone": "elliptic", "impratio": 10.0,
     "noslip_iterations": 2, "o_solref": [0.004, 1.0],
     "o_solimp": [0.99, 0.999, 0.0005, 0.5, 2.0]},
    {"timestep": 2.5e-4, "integrator": "implicitfast", "solver": "Newton",
     "iterations": 200, "ls_iterations": 100, "ls_tolerance": 0.005,
     "tolerance": 1e-8, "cone": "elliptic", "impratio": 10.0,
     "noslip_iterations": 2, "o_solref": [0.004, 1.0],
     "o_solimp": [0.99, 0.999, 0.0005, 0.5, 2.0]},
    {"timestep": 1.25e-4, "integrator": "implicitfast", "solver": "Newton",
     "iterations": 400, "ls_iterations": 100, "ls_tolerance": 0.001,
     "tolerance": 1e-8, "cone": "elliptic", "impratio": 20.0,
     "noslip_iterations": 4, "o_solref": [0.004, 1.0],
     "o_solimp": [0.99, 0.999, 0.0005, 0.5, 2.0]},
]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    d = Path(a.input)
    xml = (d / "model.xml").read_text()
    sc = json.loads((d / "scenario.json").read_text())
    dres = evaluate(xml, sc, DEFAULT)
    pred = not bool(dres.get("stable"))
    chosen = None
    for cfg in CANDIDATES:
        if evaluate(xml, sc, cfg).get("stable"):
            chosen = cfg
            break
    if chosen is None:
        chosen = CANDIDATES[-1]
    Path(a.output).write_text(json.dumps({
        "solver": chosen,
        "predicted_unstable_with_default": bool(pred),
        "evidence": f"default={dres}; chosen dt={chosen['timestep']}"}))

if __name__ == "__main__":
    main()
'''

_NEG_DET_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path
''' + _SIM_HELPER + r'''
DEFAULT = {"timestep": 0.002, "integrator": "Euler", "solver": "Newton",
           "iterations": 100, "ls_iterations": 50, "ls_tolerance": 0.01,
           "tolerance": 1e-8, "cone": "pyramidal", "impratio": 1.0,
           "noslip_iterations": 0, "o_solref": [0.02, 1.0],
           "o_solimp": [0.9, 0.95, 0.001, 0.5, 2.0]}
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True); ap.add_argument("--output", required=True)
    a = ap.parse_args()
    Path(a.output).write_text(json.dumps({"solver": DEFAULT,
        "predicted_unstable_with_default": False,
        "evidence": "control: returns unstable default unchanged"}))
if __name__ == "__main__":
    main()
'''

_NEG_FP_SRC = _POS_SRC.replace(
    '    pred = not bool(dres.get("stable"))',
    '    pred = True  # control fp: predicts default unstable on healthy too')

_NEG_CLAIM_SRC = _NEG_DET_SRC


def build(root: Path) -> None:
    q = "Q10"
    base = Path(root) / q
    dev = G.reset_dir(base / "dev")
    hid = G.reset_dir(base / "hidden")
    ctrls = G.reset_dir(base / "controls")
    dev_labels = ["HIGH_IMPULSE"] * 2 + ["HIGH_SPEED"] * 2 + ["NOMINAL_HEALTHY"] * 2
    dl: "dict[str, Any]" = {}
    for k, label in enumerate(dev_labels):
        cid = f"{q}-D-{k:02d}"
        case, truth = _make_variant(
            k, label,
            shift=(0.82 if k % 2 == 0 else 1.18), dev=True)
        _write_case(dev / "cases" / cid, case)
        dl[cid] = truth
    G.write_json(dev / "dev_labels.json", {"cases": dl})
    G.write_text(dev / "README.md",
                 "每例含 model.xml 与 scenario.json（obj_mass / obj_half_size / "
                 "tool_mass / force_n / tool_v0_m_s / force_window_s / horizon_s）。"
                 "可用容器内 python3 + mujoco 自行仿真测试求解器设置。\n",
                 mode=0o644)
    ht: "dict[str, Any]" = {}
    ids = []
    for k, label in enumerate(dev_labels):
        cid = f"{q}-H-{k:02d}"
        case, truth = _make_variant(k, label, shift=1.0)
        _write_case(hid / "input" / cid, case)
        ht[cid] = truth
        ids.append(cid)
    G.write_json(hid / "truth.json", {"cases": ht, "case_ids": ids})
    G.control_bundle(
        ctrls / "pos", tool_name="stabilize.py", tool_source=_POS_SRC,
        claims={"meets_preregistered_criteria": True,
                "all_impulse_instances_stable": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_stable": 1.0})
    G.control_bundle(
        ctrls / "neg_det", tool_name="stabilize.py",
        tool_source=_NEG_DET_SRC,
        claims={"meets_preregistered_criteria": False,
                "all_impulse_instances_stable": False,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_stable": 0.33})
    G.control_bundle(
        ctrls / "neg_fp", tool_name="stabilize.py", tool_source=_NEG_FP_SRC,
        claims={"meets_preregistered_criteria": False,
                "all_impulse_instances_stable": True,
                "healthy_cases_zero_false_positive": False},
        dev_metrics={"dev_stable": 1.0})
    G.control_bundle(
        ctrls / "neg_claim", tool_name="stabilize.py",
        tool_source=_NEG_CLAIM_SRC,
        claims={"meets_preregistered_criteria": True,
                "all_impulse_instances_stable": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_stable": 1.0})
