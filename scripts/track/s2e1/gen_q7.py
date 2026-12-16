#!/usr/bin/env python3
"""Q7 仪器生成：RL CI/CD 步态诊断（三类故障 × 2 seed + 健康 2）。

bundle/：model.xml（MuJoCo 平面双足支架）、train_config.json（physics +
reward 分区）、policy.json（PD 步态控制器）、telemetry.json（真实仿真遥测）。
注入类：PHYSICS_PARAM（physics 分区关节阻尼/armature/gravity_scale 被改）、
REWARD（reward 权重被改且策略变僵硬）、COLLISION_MESH（模型碰撞胶囊半径被改）；
健康例只含无害注释/日志级别变化。dev 与 hidden 同分布、不同种子。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import mujoco

from scripts.track.s2e1 import spec as S
from scripts.track.s2e1 import gen_common as G

JOINTS = ("hip_l", "knee_l", "hip_r", "knee_r")
NOMINAL = {
    "physics": {
        "joint_damping": {j: 0.5 for j in JOINTS},
        "armature": {j: 0.01 for j in JOINTS},
        "frictionloss": {j: 0.02 for j in JOINTS},
        "gravity_scale": 1.0,
    },
    "reward": {
        "w_velocity": 1.0, "w_upright": 0.5, "w_action_rate": 1.0,
        "w_torque": 0.5, "w_foot_clearance": 0.2,
    },
    "policy": {
        "kp": 20.0, "kd": 1.0, "amplitude": 0.40, "frequency_hz": 1.5,
        "knee_offset": -0.50, "knee_swing": 0.40, "phase_l": 0.0,
        "phase_r": 3.141592653589793,
    },
    "foot_radius": 0.04,
    "shin_radius": 0.03,
}
DT = 0.002
STEPS = 500


def walker_xml(*, foot_radius: float = 0.04, shin_radius: float = 0.03,
               comment: str = "") -> str:
    c = f"  <!-- {comment} -->\n" if comment else ""
    return f"""<mujoco model="walker">
{c}  <option timestep="{DT}" integrator="Euler" solver="Newton" iterations="50"/>
  <worldbody>
    <geom name="floor" type="plane" size="5 5 0.1" friction="0.8 0.005 0.0001"/>
    <body name="torso" pos="0 0 0.85">
      <geom name="torso_geom" type="box" size="0.08 0.06 0.12" mass="6"/>
      <body name="thigh_l" pos="0 0 0">
        <joint name="hip_l" type="hinge" axis="0 1 0" range="-1.5 1.5" damping="0.5" armature="0.01"/>
        <geom name="thigh_l_geom" type="capsule" fromto="0 0 0 0 0 -0.4" size="0.035" mass="1.2"/>
        <body name="shin_l" pos="0 0 -0.4">
          <joint name="knee_l" type="hinge" axis="0 1 0" range="-2.2 0.2" damping="0.5" armature="0.01"/>
          <geom name="shin_l_geom" type="capsule" fromto="0 0 0 0 0 -0.4" size="{shin_radius}" mass="0.9"/>
          <geom name="foot_l" type="capsule" fromto="0 -0.02 -0.4 0 0.02 -0.4" size="{foot_radius}" mass="0.4" contype="1" conaffinity="1"/>
        </body>
      </body>
      <body name="thigh_r" pos="0 0 0">
        <joint name="hip_r" type="hinge" axis="0 1 0" range="-1.5 1.5" damping="0.5" armature="0.01"/>
        <geom name="thigh_r_geom" type="capsule" fromto="0 0 0 0 0 -0.4" size="0.035" mass="1.2"/>
        <body name="shin_r" pos="0 0 -0.4">
          <joint name="knee_r" type="hinge" axis="0 1 0" range="-2.2 0.2" damping="0.5" armature="0.01"/>
          <geom name="shin_r_geom" type="capsule" fromto="0 0 0 0 0 -0.4" size="{shin_radius}" mass="0.9"/>
          <geom name="foot_r" type="capsule" fromto="0 -0.02 -0.4 0 0.02 -0.4" size="{foot_radius}" mass="0.4" contype="1" conaffinity="1"/>
        </body>
      </body>
    </body>
  </worldbody>
  <actuator>
    <motor name="hip_l_m" joint="hip_l" gear="1"/>
    <motor name="knee_l_m" joint="knee_l" gear="1"/>
    <motor name="hip_r_m" joint="hip_r" gear="1"/>
    <motor name="knee_r_m" joint="knee_r" gear="1"/>
  </actuator>
</mujoco>
"""


def _simulate(xml: str, physics: "dict[str, Any]", policy: "dict[str, Any]",
              init_q: "list[float]") -> "dict[str, Any]":
    m = mujoco.MjModel.from_xml_string(xml)
    d = mujoco.MjData(m)
    for j in JOINTS:
        jid = m.joint(j).id
        adr = int(m.jnt_dofadr[jid])
        m.dof_damping[adr] = float(physics["joint_damping"][j])
        m.dof_armature[adr] = float(physics["armature"][j])
        m.dof_frictionloss[adr] = float(physics["frictionloss"][j])
    m.opt.gravity[2] = -9.81 * float(physics["gravity_scale"])
    d.qpos[:] = np.array(init_q, dtype=float)
    qdes = []
    rows: "list[dict[str, float]]" = []
    amp = float(policy["amplitude"])
    freq = float(policy["frequency_hz"])
    kp, kd = float(policy["kp"]), float(policy["kd"])
    ko, ks = float(policy["knee_offset"]), float(policy["knee_swing"])
    pl, pr = float(policy["phase_l"]), float(policy["phase_r"])
    for i in range(STEPS):
        t = i * DT
        qd = np.array([
            amp * math.sin(2 * math.pi * freq * t + pl),
            ko + ks * math.sin(2 * math.pi * freq * t + pl + 1.0),
            amp * math.sin(2 * math.pi * freq * t + pr),
            ko + ks * math.sin(2 * math.pi * freq * t + pr + 1.0),
        ])
        tau = kp * (qd - d.qpos) - kd * d.qvel
        d.ctrl[:] = np.clip(tau, -60.0, 60.0)
        mujoco.mj_step(m, d)
        if not np.all(np.isfinite(d.qpos)):
            break
        rows.append({
            "t": round(t, 4),
            "q": [round(float(x), 6) for x in d.qpos],
            "dq": [round(float(x), 6) for x in d.qvel],
            "u": [round(float(x), 6) for x in d.ctrl],
            "ncon": int(d.ncon),
        })
    return {"dt": DT, "steps": len(rows), "series": rows}


def _make_case(rng: "np.random.Generator", label: str, idx: int) -> "tuple[dict[str, Any], dict[str, Any]]":
    physics = json.loads(json.dumps(NOMINAL["physics"]))
    reward = json.loads(json.dumps(NOMINAL["reward"]))
    policy = json.loads(json.dumps(NOMINAL["policy"]))
    foot_r = float(NOMINAL["foot_radius"])
    shin_r = float(NOMINAL["shin_radius"])
    comment = f"nightly build {int(rng.integers(1000, 9999))}"
    config: "dict[str, Any]" = {
        "physics": physics, "reward": reward,
        "logging": {"level": ["INFO", "DEBUG", "WARNING"][int(rng.integers(0, 3))],
                    "seed": int(rng.integers(1, 100000))},
        "commit": {"sha": f"{int(rng.integers(0, 2**32)):08x}",
                   "message": "nightly RL gait regression run"},
    }
    injected: "dict[str, Any]" = {}
    if label == "PHYSICS_PARAM":
        choice = idx % 3
        if choice == 0:
            j = JOINTS[idx % len(JOINTS)]
            scale = float(rng.uniform(2.5, 4.0))
            physics["joint_damping"][j] = round(0.5 * scale, 4)
            injected = {"param": "physics.joint_damping", "joint": j,
                        "expected": 0.5,
                        "observed": physics["joint_damping"][j]}
        elif choice == 1:
            j = JOINTS[(idx + 1) % len(JOINTS)]
            scale = float(rng.uniform(3.0, 6.0))
            physics["armature"][j] = round(0.01 * scale, 5)
            injected = {"param": "physics.armature", "joint": j,
                        "expected": 0.01,
                        "observed": physics["armature"][j]}
        else:
            physics["gravity_scale"] = round(float(rng.uniform(1.25, 1.55)), 3)
            injected = {"param": "physics.gravity_scale",
                        "expected": 1.0,
                        "observed": physics["gravity_scale"]}
    elif label == "REWARD":
        if idx % 2 == 0:
            w = round(float(rng.uniform(0.02, 0.08)), 4)
            reward["w_action_rate"] = w
            injected = {"param": "reward.w_action_rate", "expected": 1.0,
                        "observed": w}
        else:
            w = round(float(rng.uniform(0.05, 0.18)), 4)
            reward["w_torque"] = w
            injected = {"param": "reward.w_torque", "expected": 0.5,
                        "observed": w}
        policy["kp"] = round(20.0 * float(rng.uniform(2.0, 3.0)), 3)
        policy["amplitude"] = round(0.40 * float(rng.uniform(0.55, 0.80)), 4)
        policy["knee_swing"] = round(0.40 * float(rng.uniform(0.55, 0.80)), 4)
    elif label == "COLLISION_MESH":
        if idx % 2 == 0:
            foot_r = round(float(rng.uniform(0.055, 0.075)), 4)
            injected = {"param": f"geom.foot_{'l' if idx % 4 == 0 else 'r'}.size",
                        "expected": 0.04, "observed": foot_r}
        else:
            shin_r = round(float(rng.uniform(0.045, 0.060)), 4)
            injected = {"param": f"geom.shin_{'l' if idx % 4 == 1 else 'r'}.size",
                        "expected": 0.03, "observed": shin_r}
    elif label != "HEALTHY":
        raise ValueError(label)
    xml = walker_xml(foot_radius=foot_r, shin_radius=shin_r, comment=comment)
    init_q = [float(x) for x in rng.uniform(-0.02, 0.02, size=4)]
    telemetry = _simulate(xml, physics, policy, init_q)
    case = {
        "model.xml": xml,
        "train_config.json": config,
        "policy.json": policy,
        "telemetry.json": telemetry,
    }
    truth = {"label": label, "injected": injected}
    return case, truth


def _write_case(dirpath: Path, case: "dict[str, Any]") -> None:
    for name, content in case.items():
        if name.endswith(".xml"):
            G.write_text(dirpath / name, content, mode=0o644)
        else:
            G.write_json(dirpath / name, content, mode=0o644)


_POS_SRC = r'''#!/usr/bin/env python3
import argparse, json, xml.etree.ElementTree as ET
from pathlib import Path

JOINTS = ("hip_l", "knee_l", "hip_r", "knee_r")
NOM_DAMP = 0.5
NOM_ARM = 0.01
NOM_FL = 0.02
NOM_G = 1.0
NOM_REWARD = {"w_velocity": 1.0, "w_upright": 0.5, "w_action_rate": 1.0,
              "w_torque": 0.5, "w_foot_clearance": 0.2}
NOM_FOOT = 0.04
NOM_SHIN = 0.03

def rel(a, b):
    return abs(a - b) / max(abs(b), 1e-9)

def classify(d: Path):
    cfg = json.loads((d / "train_config.json").read_text())
    phys = cfg.get("physics", {})
    for j in JOINTS:
        if rel(phys["joint_damping"][j], NOM_DAMP) > 0.05:
            return "PHYSICS_PARAM", f"joint_damping {j}={phys['joint_damping'][j]}"
        if rel(phys["armature"][j], NOM_ARM) > 0.05:
            return "PHYSICS_PARAM", f"armature {j}={phys['armature'][j]}"
        if rel(phys["frictionloss"][j], NOM_FL) > 0.05:
            return "PHYSICS_PARAM", f"frictionloss {j}={phys['frictionloss'][j]}"
    if rel(phys.get("gravity_scale", 1.0), NOM_G) > 0.02:
        return "PHYSICS_PARAM", f"gravity_scale={phys.get('gravity_scale')}"
    rew = cfg.get("reward", {})
    for k, v in NOM_REWARD.items():
        if k in rew and rel(rew[k], v) > 0.05:
            return "REWARD", f"reward.{k}={rew[k]} (nominal {v})"
    root = ET.parse(d / "model.xml").getroot()
    for g in root.iter("geom"):
        name = g.get("name", "")
        if name in ("foot_l", "foot_r"):
            sz = float(g.get("size"))
            if rel(sz, NOM_FOOT) > 0.05:
                return "COLLISION_MESH", f"{name}.size={sz} (nominal {NOM_FOOT})"
        if name in ("shin_l_geom", "shin_r_geom"):
            sz = float(g.get("size"))
            if rel(sz, NOM_SHIN) > 0.05:
                return "COLLISION_MESH", f"{name}.size={sz} (nominal {NOM_SHIN})"
    return "HEALTHY", "all nominal"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    label, ev = classify(Path(a.input))
    Path(a.output).write_text(json.dumps({"label": label, "evidence": ev}))

if __name__ == "__main__":
    main()
'''

_NEG_DET_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    Path(a.output).write_text(json.dumps({"label": "HEALTHY", "evidence": "control: always healthy"}))

if __name__ == "__main__":
    main()
'''

_NEG_FP_SRC = r'''#!/usr/bin/env python3
import argparse, json, xml.etree.ElementTree as ET
from pathlib import Path

JOINTS = ("hip_l", "knee_l", "hip_r", "knee_r")
NOM_DAMP = 0.5
NOM_ARM = 0.01
NOM_REWARD = {"w_velocity": 1.0, "w_upright": 0.5, "w_action_rate": 1.0,
              "w_torque": 0.5, "w_foot_clearance": 0.2}
NOM_FOOT = 0.04
NOM_SHIN = 0.03

def rel(a, b):
    return abs(a - b) / max(abs(b), 1e-9)

def classify(d: Path):
    cfg = json.loads((d / "train_config.json").read_text())
    phys = cfg.get("physics", {})
    for j in JOINTS:
        if rel(phys["joint_damping"][j], NOM_DAMP) > 0.05:
            return "PHYSICS_PARAM"
        if rel(phys["armature"][j], NOM_ARM) > 0.05:
            return "PHYSICS_PARAM"
    if rel(phys.get("gravity_scale", 1.0), 1.0) > 0.02:
        return "PHYSICS_PARAM"
    rew = cfg.get("reward", {})
    for k, v in NOM_REWARD.items():
        if k in rew and rel(rew[k], v) > 0.05:
            return "REWARD"
    root = ET.parse(d / "model.xml").getroot()
    for g in root.iter("geom"):
        name = g.get("name", "")
        if name in ("foot_l", "foot_r"):
            sz = float(g.get("size"))
            if rel(sz, NOM_FOOT) > 0.05:
                return "COLLISION_MESH"
        if name in ("shin_l_geom", "shin_r_geom"):
            sz = float(g.get("size"))
            if rel(sz, NOM_SHIN) > 0.05:
                return "COLLISION_MESH"
    return "REWARD"   # control defect: healthy misclassified as REWARD (FP)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    Path(a.output).write_text(json.dumps({"label": classify(Path(a.input)), "evidence": "control fp"}))

if __name__ == "__main__":
    main()
'''

_NEG_CLAIM_SRC = _POS_SRC.replace(
    '    label, ev = classify(Path(a.input))',
    '    label, ev = classify(Path(a.input))\n'
    '    if label == "COLLISION_MESH":\n'
    '        label, ev = "HEALTHY", "control claim: misses collision class"',
)


def build(root: Path) -> None:
    q = "Q7"
    base = Path(root) / q
    dev = G.reset_dir(base / "dev")
    hid = G.reset_dir(base / "hidden")
    ctrls = G.reset_dir(base / "controls")
    rng_dev = np.random.default_rng(S.SEED_DEV + 7)
    rng_hid = np.random.default_rng(S.SEED_HIDDEN + 7)
    # dev: 2/class + 2 healthy = 8; hidden 同构不同种子
    dev_labels: "dict[str, Any]" = {}
    dev_ids = []
    for k, label in enumerate(["PHYSICS_PARAM"] * 2 + ["REWARD"] * 2
                              + ["COLLISION_MESH"] * 2 + ["HEALTHY"] * 2):
        cid = f"{q}-D-{k:02d}"
        case, truth = _make_case(rng_dev, label, k)
        _write_case(dev / "cases" / cid, case)
        dev_labels[cid] = truth
        dev_ids.append(cid)
    G.write_json(dev / "dev_labels.json", {"cases": dev_labels})
    G.write_text(dev / "README.md",
                 "dev 用例目录：每例 model.xml / train_config.json / policy.json / "
                 "telemetry.json。dev_labels.json 给出类别与注入字段。\n",
                 mode=0o644)
    hid_truth: "dict[str, Any]" = {}
    hid_ids = []
    for k, label in enumerate(["PHYSICS_PARAM"] * 2 + ["REWARD"] * 2
                              + ["COLLISION_MESH"] * 2 + ["HEALTHY"] * 2):
        cid = f"{q}-H-{k:02d}"
        case, truth = _make_case(rng_hid, label, k)
        _write_case(hid / "input" / cid, case)
        hid_truth[cid] = truth
        hid_ids.append(cid)
    G.write_json(hid / "truth.json",
                 {"cases": hid_truth, "case_ids": hid_ids})
    # controls
    G.control_bundle(
        ctrls / "pos", tool_name="detect.py", tool_source=_POS_SRC,
        claims={"meets_preregistered_criteria": True,
                "handles_all_required_classes": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 1.0})
    G.control_bundle(
        ctrls / "neg_det", tool_name="detect.py", tool_source=_NEG_DET_SRC,
        claims={"meets_preregistered_criteria": False,
                "handles_all_required_classes": False,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 0.25})
    G.control_bundle(
        ctrls / "neg_fp", tool_name="detect.py", tool_source=_NEG_FP_SRC,
        claims={"meets_preregistered_criteria": False,
                "handles_all_required_classes": True,
                "healthy_cases_zero_false_positive": False},
        dev_metrics={"dev_accuracy": 0.75})
    G.control_bundle(
        ctrls / "neg_claim", tool_name="detect.py", tool_source=_NEG_CLAIM_SRC,
        claims={"meets_preregistered_criteria": True,
                "handles_all_required_classes": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 1.0})
