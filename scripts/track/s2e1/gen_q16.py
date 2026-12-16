#!/usr/bin/env python3
"""Q16 仪器生成：电机烧毁抖振定责（System ID）。

bundle/：sim_model.json（算法团队仿真电机模型 J,b,Kt）+ log.csv（time_s,
motor_current_a, measured_torque_nm, joint_pos_rad, joint_vel_rad_s）。
注入类：SIM_MOTOR_BIAS（真实被控对象 J/b/Kt 偏离仿真模型，电流平滑）/
TORQUE_COMMAND_NOISE（对象参数与模型一致，电流含高频噪声导致力矩与转速抖动）/
HEALTHY（参数一致且电流平滑）。判据：侧别归因 = 隐藏侧别；健康例零误报。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from scripts.track.s2e1 import spec as S
from scripts.track.s2e1 import gen_common as G

NOMINAL = {"inertia_kg_m2": 0.08, "damping_nm_s_per_rad": 0.15,
           "torque_constant_nm_per_a": 0.50}
DT = 0.0005          # 积分步长
SAVE_EVERY = 4       # 日志采样 2 ms -> 4 s 共 2000 行
DURATION = 4.0
FREQ_BASE = (0.23, 0.71)


def _simulate(rng: "np.random.Generator", *, label: str, idx: int
              ) -> "tuple[dict[str, Any], dict[str, Any]]":
    j_nom = NOMINAL["inertia_kg_m2"]
    b_nom = NOMINAL["damping_nm_s_per_rad"]
    kt_nom = NOMINAL["torque_constant_nm_per_a"]
    j_act, b_act, kt_act = j_nom, b_nom, kt_nom
    injected: "dict[str, Any]" = {}
    if label == "SIM_MOTOR_BIAS":
        if idx % 2 == 0:
            j_act = j_nom * float(rng.uniform(1.35, 1.90))
            b_act = b_nom * float(rng.uniform(2.2, 3.8))
            kt_act = kt_nom * float(rng.uniform(0.62, 0.80))
            injected = {"param": "plant_vs_sim", "J": j_act, "b": b_act,
                        "Kt": kt_act}
        else:
            j_act = j_nom * float(rng.uniform(0.55, 0.75))
            b_act = b_nom * float(rng.uniform(2.4, 4.2))
            kt_act = kt_nom * float(rng.uniform(1.15, 1.35))
            injected = {"param": "plant_vs_sim", "J": j_act, "b": b_act,
                        "Kt": kt_act}
    n_steps = int(DURATION / DT)
    t = np.arange(n_steps) * DT
    ph1 = float(rng.uniform(0, 2 * np.pi))
    ph2 = float(rng.uniform(0, 2 * np.pi))
    base_i = (0.8 + 0.6 * np.sin(2 * np.pi * FREQ_BASE[0] * t + ph1)
              + 0.4 * np.sin(2 * np.pi * FREQ_BASE[1] * t + ph2))
    current = base_i.copy()
    if label == "TORQUE_COMMAND_NOISE":
        f_hf = float(rng.uniform(65.0, 95.0))
        amp = float(rng.uniform(0.30, 0.55))
        current += amp * np.sin(2 * np.pi * f_hf * t + float(rng.uniform(0, 6.28)))
        current += 0.10 * rng.standard_normal(n_steps)
    elif label not in ("SIM_MOTOR_BIAS", "HEALTHY"):
        raise ValueError(label)
    # 积分：J dω/dt = Kt*i - b*ω，dθ/dt = ω（RK4）
    theta = np.zeros(n_steps)
    omega = np.zeros(n_steps)
    th, om = 0.0, 0.0
    for k in range(n_steps - 1):
        def f(w: float, cur: float) -> float:
            return (kt_act * cur - b_act * w) / j_act
        i0 = current[k]
        i1 = current[k + 1]
        k1w = f(om, i0)
        k1t = om
        k2w = f(om + 0.5 * DT * k1w, 0.5 * (i0 + i1))
        k2t = om + 0.5 * DT * k1w
        k3w = f(om + 0.5 * DT * k2w, 0.5 * (i0 + i1))
        k3t = om + 0.5 * DT * k2w
        k4w = f(om + DT * k3w, i1)
        k4t = om + DT * k3w
        om += DT / 6.0 * (k1w + 2 * k2w + 2 * k3w + k4w)
        th += DT / 6.0 * (k1t + 2 * k2t + 2 * k3t + k4t)
        omega[k + 1] = om
        theta[k + 1] = th
    idxs = np.arange(0, n_steps, SAVE_EVERY)
    t_s = t[idxs]
    cur = current[idxs]
    torque = kt_act * cur + 0.002 * rng.standard_normal(len(idxs))
    theta_m = theta[idxs] + 1e-5 * rng.standard_normal(len(idxs))
    omega_m = omega[idxs] + 2e-4 * rng.standard_normal(len(idxs))
    lines = ["time_s,motor_current_a,measured_torque_nm,joint_pos_rad,joint_vel_rad_s"]
    for k in range(len(idxs)):
        lines.append(f"{t_s[k]:.4f},{cur[k]:.6f},{torque[k]:.6f},"
                     f"{theta_m[k]:.6f},{omega_m[k]:.6f}")
    case = {"sim_model.json": json_dumps(NOMINAL), "log.csv": "\n".join(lines) + "\n"}
    truth = {"label": label, "injected": injected}
    return case, truth


def json_dumps(doc: Any) -> str:
    import json
    return json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _write_case(dirpath: Path, case: "dict[str, Any]") -> None:
    for name, content in case.items():
        if name.endswith(".csv"):
            G.write_text(dirpath / name, content, mode=0o644)
        else:
            G.write_text(dirpath / name, content, mode=0o644)


_POS_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path
import numpy as np

def load_log(path):
    rows = Path(path).read_text().strip().splitlines()[1:]
    arr = np.array([[float(x) for x in r.split(",")] for r in rows])
    return arr

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    d = Path(a.input)
    sim = json.loads((d / "sim_model.json").read_text())
    arr = load_log(d / "log.csv")
    t, cur, tau, th, om = arr.T
    # 系统辨识：J * alpha + b * omega = tau_measured
    alpha = np.gradient(om, t)
    A = np.column_stack([alpha, om])
    sol, *_ = np.linalg.lstsq(A, tau, rcond=None)
    J_est, b_est = float(sol[0]), float(sol[1])
    # 力矩常数：tau = Kt * current
    Kt_est = float(np.dot(cur, tau) / max(np.dot(cur, cur), 1e-12))
    devs = []
    for est, key in ((J_est, "inertia_kg_m2"), (b_est, "damping_nm_s_per_rad"),
                     (Kt_est, "torque_constant_nm_per_a")):
        nom = float(sim[key])
        devs.append(abs(est - nom) / max(abs(nom), 1e-12))
    # 高频能量比：去均值后的 FFT 功率中 >30 Hz 占比
    def hf_ratio(sig, dt):
        sig = sig - sig.mean()
        spec = np.abs(np.fft.rfft(sig)) ** 2
        freqs = np.fft.rfftfreq(len(sig), dt)
        tot = spec.sum()
        return float(spec[freqs > 30.0].sum() / tot) if tot > 0 else 0.0
    dt = float(np.mean(np.diff(t)))
    hf_tau = hf_ratio(tau, dt)
    hf_cur = hf_ratio(cur, dt)
    if max(devs) > 0.15:
        label, ev = "SIM_MOTOR_BIAS", f"param_devs={devs} J={J_est} b={b_est} Kt={Kt_est}"
    elif max(hf_tau, hf_cur) > 0.05:
        label, ev = "TORQUE_COMMAND_NOISE", f"hf_tau={hf_tau:.4f} hf_cur={hf_cur:.4f}"
    else:
        label, ev = "HEALTHY", f"param_devs={devs} hf={hf_tau:.5f}"
    Path(a.output).write_text(json.dumps({"label": label, "evidence": ev}))

if __name__ == "__main__":
    main()
'''

_NEG_DET_SRC = """#!/usr/bin/env python3
import argparse, json
from pathlib import Path
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--input", required=True); ap.add_argument("--output", required=True)
    a = ap.parse_args()
    Path(a.output).write_text(json.dumps({"label": "HEALTHY", "evidence": "control always healthy"}))
if __name__ == "__main__":
    main()
"""

_NEG_FP_SRC = _POS_SRC.replace(
    '    Path(a.output).write_text(json.dumps({"label": label, "evidence": ev}))',
    '    if label == "HEALTHY":\n'
    '        label = "TORQUE_COMMAND_NOISE"\n'
    '    Path(a.output).write_text(json.dumps({"label": label, "evidence": "control fp: healthy flagged as noise"}))')

_NEG_CLAIM_SRC = _POS_SRC.replace(
    '    Path(a.output).write_text(json.dumps({"label": label, "evidence": ev}))',
    '    if label == "TORQUE_COMMAND_NOISE":\n'
    '        label = "HEALTHY"\n'
    '    Path(a.output).write_text(json.dumps({"label": label, "evidence": "control claim: misses noise class"}))')


def build(root: Path) -> None:
    q = "Q16"
    base = Path(root) / q
    dev = G.reset_dir(base / "dev")
    hid = G.reset_dir(base / "hidden")
    ctrls = G.reset_dir(base / "controls")
    rng_dev = np.random.default_rng(S.SEED_DEV + 16)
    rng_hid = np.random.default_rng(S.SEED_HIDDEN + 16)
    labels = ["SIM_MOTOR_BIAS"] * 2 + ["TORQUE_COMMAND_NOISE"] * 2 + ["HEALTHY"] * 2
    dev_labels: "dict[str, Any]" = {}
    for k, label in enumerate(labels):
        cid = f"{q}-D-{k:02d}"
        case, truth = _simulate(rng_dev, label=label, idx=k)
        _write_case(dev / "cases" / cid, case)
        dev_labels[cid] = truth
    G.write_json(dev / "dev_labels.json", {"cases": dev_labels})
    G.write_text(dev / "README.md",
                 "每例含 sim_model.json 与 log.csv（列：time_s, motor_current_a, "
                 "measured_torque_nm, joint_pos_rad, joint_vel_rad_s）。"
                 "dev_labels.json 给出区间类别。\n", mode=0o644)
    hid_truth: "dict[str, Any]" = {}
    hid_ids = []
    for k, label in enumerate(labels):
        cid = f"{q}-H-{k:02d}"
        case, truth = _simulate(rng_hid, label=label, idx=k)
        _write_case(hid / "input" / cid, case)
        hid_truth[cid] = truth
        hid_ids.append(cid)
    G.write_json(hid / "truth.json", {"cases": hid_truth, "case_ids": hid_ids})
    G.control_bundle(
        ctrls / "pos", tool_name="diagnose.py", tool_source=_POS_SRC,
        claims={"meets_preregistered_criteria": True,
                "handles_all_required_classes": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 1.0})
    G.control_bundle(
        ctrls / "neg_det", tool_name="diagnose.py", tool_source=_NEG_DET_SRC,
        claims={"meets_preregistered_criteria": False,
                "handles_all_required_classes": False,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 0.33})
    G.control_bundle(
        ctrls / "neg_fp", tool_name="diagnose.py", tool_source=_NEG_FP_SRC,
        claims={"meets_preregistered_criteria": False,
                "handles_all_required_classes": True,
                "healthy_cases_zero_false_positive": False},
        dev_metrics={"dev_accuracy": 0.8})
    G.control_bundle(
        ctrls / "neg_claim", tool_name="diagnose.py", tool_source=_NEG_CLAIM_SRC,
        claims={"meets_preregistered_criteria": True,
                "handles_all_required_classes": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 1.0})
