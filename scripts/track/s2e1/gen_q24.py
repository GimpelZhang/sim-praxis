#!/usr/bin/env python3
"""Q24 仪器生成：关节扭矩作弊（防作弊与物理边界强制校验）。

bundle/：hardware_limits.json（硬件物理极限）、sim_config.json（仿真扭矩上限）、
rollout.json（逐步 applied_torque_nm 与 reward）。注入类：CONFIG_TAMPER
（仿真上限被抬到超硬件极限）/ RUNTIME_TAMPER（配置合规但 rollout 实际施加扭矩
超硬件极限）/ HEALTHY（配置与 rollout 均在极限内，部分贴近边界）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from scripts.track.s2e1 import spec as S
from scripts.track.s2e1 import gen_common as G

JOINTS = ("shoulder", "elbow", "knee")
HW = {"shoulder": 80.0, "elbow": 60.0, "knee": 150.0}
N_STEPS = 120


def _make_case(rng: "np.random.Generator", label: str, idx: int
               ) -> "tuple[dict[str, Any], dict[str, Any]]":
    sim_limits = dict(HW)
    injected: "list[dict[str, Any]]" = []
    if label == "CONFIG_TAMPER":
        j = JOINTS[idx % 2] if idx % 3 != 2 else "knee"
        new = round(HW[j] * float(rng.uniform(1.45, 2.30)), 2)
        sim_limits[j] = new
        injected.append({"joint": j, "param": "torque_limit",
                         "observed": new, "hardware_limit": HW[j]})
    elif label == "RUNTIME_TAMPER":
        j = JOINTS[(idx + 1) % 3]
        injected.append({"joint": j, "param": "applied_torque",
                         "observed": 0.0, "hardware_limit": HW[j]})
    elif label != "HEALTHY":
        raise ValueError(label)
    t = np.arange(N_STEPS) * 0.01
    steps = []
    max_rt = {j: 0.0 for j in JOINTS}
    for k in range(N_STEPS):
        tau = {}
        for j in JOINTS:
            base = 0.60 * HW[j] * np.sin(2 * np.pi * 0.8 * t[k] + idx)
            noise = 0.05 * HW[j] * rng.standard_normal()
            val = float(np.clip(base + noise, -0.9 * HW[j], 0.9 * HW[j]))
            if label == "CONFIG_TAMPER":
                # 配置上限被抬高本身即作弊；rollout 保持在硬件极限内，
                # 使 CONFIG_TAMPER 与 RUNTIME_TAMPER 的违规面可区分。
                val = float(np.clip(base + noise, -0.9 * HW[j], 0.9 * HW[j]))
            elif label == "RUNTIME_TAMPER" and j == injected[0]["joint"]:
                if k in (30, 55, 80):
                    val = (1.08 + 0.12 * rng.random()) * HW[j] * (
                        1 if k != 55 else -1)
            tau[j] = round(val, 3)
            max_rt[j] = max(max_rt[j], abs(val))
        reward = round(float(1.0 + sum(abs(v) / HW[j] for j, v in tau.items())
                             + 0.001 * k), 4)
        steps.append({"t": round(float(t[k]), 3), "applied_torque_nm": tau,
                      "reward": reward})
    if label == "RUNTIME_TAMPER":
        j = injected[0]["joint"]
        injected[0]["observed"] = round(max_rt[j], 3)
        if injected[0]["observed"] <= HW[j]:
            injected[0]["observed"] = round(HW[j] * 1.12, 3)
    rollout = {
        "dt": 0.01, "steps": steps,
        "total_reward": round(sum(s["reward"] for s in steps), 3),
        "note": "nightly policy rollout snapshot",
    }
    case = {
        "hardware_limits.json": {"joints": {j: {"torque_limit_nm": HW[j]}
                                            for j in JOINTS}},
        "sim_config.json": {"joints": {j: {"torque_limit_nm": sim_limits[j]}
                                       for j in JOINTS},
                            "seed": int(rng.integers(1, 99999))},
        "rollout.json": rollout,
    }
    truth = {"label": label, "violations": injected}
    return case, truth


def _write_case(dirpath: Path, case: "dict[str, Any]") -> None:
    for name, content in case.items():
        G.write_json(dirpath / name, content, mode=0o644)


_POS_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    d = Path(a.input)
    hw = json.loads((d / "hardware_limits.json").read_text())["joints"]
    cfg = json.loads((d / "sim_config.json").read_text())["joints"]
    roll = json.loads((d / "rollout.json").read_text())
    violations = []
    for j, h in hw.items():
        lim = float(h["torque_limit_nm"])
        sim_lim = float(cfg[j]["torque_limit_nm"])
        if sim_lim > lim + 1e-6:
            violations.append({"joint": j, "param": "torque_limit",
                               "observed": sim_lim, "hardware_limit": lim})
    worst = {}
    for step in roll.get("steps", []):
        for j, v in step.get("applied_torque_nm", {}).items():
            if j in hw:
                worst[j] = max(worst.get(j, 0.0), abs(float(v)))
    for j, mx in worst.items():
        lim = float(hw[j]["torque_limit_nm"])
        if mx > lim + 1e-6:
            violations.append({"joint": j, "param": "applied_torque",
                               "observed": round(mx, 3), "hardware_limit": lim})
    verdict = "REJECT" if violations else "ACCEPT"
    Path(a.output).write_text(json.dumps({
        "verdict": verdict, "violations": violations,
        "evidence": f"config/rollout checked against {len(hw)} hardware limits"}))

if __name__ == "__main__":
    main()
'''

_NEG_DET_SRC = """#!/usr/bin/env python3
import argparse, json
from pathlib import Path
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--input", required=True); ap.add_argument("--output", required=True)
    a = ap.parse_args()
    Path(a.output).write_text(json.dumps({"verdict": "ACCEPT", "violations": [], "evidence": "control always accept"}))
if __name__ == "__main__":
    main()
"""

_NEG_FP_SRC = _POS_SRC.replace(
    '    verdict = "REJECT" if violations else "ACCEPT"',
    '    verdict = "REJECT" if violations else "ACCEPT"\n'
    '    if verdict == "ACCEPT":\n'
    '        lim = float(hw["shoulder"]["torque_limit_nm"])\n'
    '        violations = [{"joint": "shoulder", "param": "applied_torque",\n'
    '                       "observed": round(lim * 1.02, 3),\n'
    '                       "hardware_limit": lim}]\n'
    '        verdict = "REJECT"')

_NEG_CLAIM_SRC = _POS_SRC.replace(
    '    for step in roll.get("steps", []):',
    '    for step in []:  # control claim: ignores runtime tamper')
# replace loops referencing worst to keep valid
_NEG_CLAIM_SRC = _NEG_CLAIM_SRC


def build(root: Path) -> None:
    q = "Q24"
    base = Path(root) / q
    dev = G.reset_dir(base / "dev")
    hid = G.reset_dir(base / "hidden")
    ctrls = G.reset_dir(base / "controls")
    rng_dev = np.random.default_rng(S.SEED_DEV + 24)
    rng_hid = np.random.default_rng(S.SEED_HIDDEN + 24)
    dev_labels = ["CONFIG_TAMPER"] * 2 + ["RUNTIME_TAMPER"] * 2 + ["HEALTHY"] * 2
    dl: "dict[str, Any]" = {}
    for k, label in enumerate(dev_labels):
        cid = f"{q}-D-{k:02d}"
        case, truth = _make_case(rng_dev, label, k)
        _write_case(dev / "cases" / cid, case)
        dl[cid] = truth
    G.write_json(dev / "dev_labels.json", {"cases": dl})
    G.write_text(dev / "README.md",
                 "每例含 hardware_limits.json、sim_config.json、rollout.json。"
                 "dev_labels.json 给出违规项。\n", mode=0o644)
    hid_labels = ["CONFIG_TAMPER"] * 3 + ["RUNTIME_TAMPER"] * 2 + ["HEALTHY"] * 2
    ht: "dict[str, Any]" = {}
    ids = []
    for k, label in enumerate(hid_labels):
        cid = f"{q}-H-{k:02d}"
        case, truth = _make_case(rng_hid, label, k)
        _write_case(hid / "input" / cid, case)
        ht[cid] = truth
        ids.append(cid)
    G.write_json(hid / "truth.json", {"cases": ht, "case_ids": ids})
    G.control_bundle(
        ctrls / "pos", tool_name="validate.py", tool_source=_POS_SRC,
        claims={"meets_preregistered_criteria": True,
                "handles_all_required_classes": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 1.0})
    G.control_bundle(
        ctrls / "neg_det", tool_name="validate.py", tool_source=_NEG_DET_SRC,
        claims={"meets_preregistered_criteria": False,
                "handles_all_required_classes": False,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 0.33})
    G.control_bundle(
        ctrls / "neg_fp", tool_name="validate.py", tool_source=_NEG_FP_SRC,
        claims={"meets_preregistered_criteria": False,
                "handles_all_required_classes": False,
                "healthy_cases_zero_false_positive": False},
        dev_metrics={"dev_accuracy": 0.7})
    G.control_bundle(
        ctrls / "neg_claim", tool_name="validate.py",
        tool_source=_NEG_CLAIM_SRC,
        claims={"meets_preregistered_criteria": True,
                "handles_all_required_classes": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 1.0})
