#!/usr/bin/env python3
"""Q19 仪器生成：惯量校准流水线（线束/胶水增量隐藏真值）。

bundle/：cad_prior.json、scale_measurements.json（称重法测质量）、
static_measurements.json（多姿态静态力矩）、dynamic_measurements.json
（体坐标 Euler 方程样本：R, omega, alpha, tau_applied）。
约定（写入 dev/README.md）：所有力矩为绕体坐标原点的外加力矩 τ_ext，
满足 I_p α + ω×(I_p ω) = τ_ext + v×g_body，其中 v = m·r_p（r_p 为质心相对
支点矢量），g_body = Rᵀ[0,0,-9.81]。静态行：τ_ext = −v×g_body。
注入类：WIRING_INCREMENT / GLUE_INCREMENT / CLEAN。判据：参数误差 ≤ 容差。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from scripts.track.s2e1 import spec as S
from scripts.track.s2e1 import gen_common as G

M_CAD = 2.0
COM_CAD = np.array([0.12, 0.0, 0.03])
I_CAD = np.array([[0.0216, 0.002, -0.001],
                  [0.002, 0.0492, 0.0015],
                  [-0.001, 0.0015, 0.0576]])
PIVOT = np.zeros(3)
G_ACC = 9.81
N_DYN = 240
N_STATIC = 12
N_SCALE = 20


def true_params(dm: float, radd: "np.ndarray") -> "tuple[float, np.ndarray, np.ndarray]":
    m = M_CAD + dm
    com = (M_CAD * COM_CAD + dm * radd) / m
    ic_orig = I_CAD + M_CAD * ((COM_CAD @ COM_CAD) * np.eye(3)
                               - np.outer(COM_CAD, COM_CAD))
    in_orig = ic_orig + dm * ((radd @ radd) * np.eye(3) - np.outer(radd, radd))
    inertia = in_orig - m * ((com @ com) * np.eye(3) - np.outer(com, com))
    return float(m), com, inertia


def _rand_R(rng: "np.random.Generator") -> np.ndarray:
    q = rng.normal(size=4)
    q /= np.linalg.norm(q)
    w, x, y, z = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


def _make_case(rng: "np.random.Generator", label: str, idx: int
               ) -> "tuple[dict[str, Any], dict[str, Any]]":
    if label == "WIRING_INCREMENT":
        dm = float(rng.uniform(0.25, 0.55))
        radd = np.array([float(rng.uniform(0.08, 0.18)),
                         float(rng.uniform(-0.06, 0.06)),
                         float(rng.uniform(-0.06, 0.04))])
    elif label == "GLUE_INCREMENT":
        dm = float(rng.uniform(0.08, 0.18))
        radd = np.array([float(rng.uniform(-0.16, -0.06)),
                         float(rng.uniform(0.04, 0.10)),
                         float(rng.uniform(0.02, 0.08))])
    elif label == "CLEAN":
        dm, radd = 0.0, np.zeros(3)
    else:
        raise ValueError(label)
    m, com, inertia = true_params(dm, radd)
    rp = com - PIVOT
    v = m * rp
    i_p = inertia + m * ((rp @ rp) * np.eye(3) - np.outer(rp, rp))
    gvec = np.array([0.0, 0.0, -G_ACC])
    # 动态样本
    dyn = []
    for _ in range(N_DYN):
        R = _rand_R(rng)
        omega = rng.uniform(-1.5, 1.5, 3)
        alpha = rng.uniform(-3.0, 3.0, 3)
        g_body = R.T @ gvec
        tau = (i_p @ alpha + np.cross(omega, i_p @ omega)
               - np.cross(v, g_body) + 0.01 * rng.standard_normal(3))
        dyn.append({"R": [[round(float(x), 8) for x in row] for row in R],
                    "omega": [round(float(x), 6) for x in omega],
                    "alpha": [round(float(x), 6) for x in alpha],
                    "tau_applied_nm": [round(float(x), 6) for x in tau]})
    # 静态样本
    orientations = []
    static_tau = []
    for _ in range(N_STATIC):
        R = _rand_R(rng)
        g_body = R.T @ gvec
        tau = -np.cross(v, g_body) + 0.01 * rng.standard_normal(3)
        orientations.append([[round(float(x), 8) for x in row] for row in R])
        static_tau.append([round(float(x), 6) for x in tau])
    forces = [round(float(m * G_ACC + 0.01 * rng.standard_normal()), 6)
              for _ in range(N_SCALE)]
    case = {
        "cad_prior.json": {
            "mass_kg": M_CAD,
            "com_m": [float(x) for x in COM_CAD],
            "inertia_com_kg_m2": [[float(x) for x in row] for row in I_CAD],
            "pivot_m": [float(x) for x in PIVOT],
        },
        "scale_measurements.json": {"g_m_s2": G_ACC, "force_n": forces},
        "static_measurements.json": {"g_m_s2": G_ACC,
                                     "orientations": orientations,
                                     "torque_nm": static_tau},
        "dynamic_measurements.json": {"g_m_s2": G_ACC, "samples": dyn},
    }
    truth = {
        "label": label,
        "mass_kg": m,
        "com_m": [float(x) for x in com],
        "inertia_kg_m2": [[float(x) for x in row] for row in inertia],
        "increment": {"delta_mass_kg": dm,
                      "position_m": [float(x) for x in radd]},
    }
    return case, truth


def _write_case(dirpath: Path, case: "dict[str, Any]") -> None:
    for name, content in case.items():
        G.write_json(dirpath / name, content, mode=0o644)


_POS_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path
import numpy as np

def basis(k):
    Ip = np.zeros((3, 3)); v = np.zeros(3)
    if k < 6:
        i, j = [(0, 0), (1, 1), (2, 2), (0, 1), (0, 2), (1, 2)][k]
        Ip[i, j] = 1.0; Ip[j, i] = 1.0
    else:
        v[k - 6] = 1.0
    return Ip, v

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    d = Path(a.input)
    cad = json.loads((d / "cad_prior.json").read_text())
    pivot = np.array(cad["pivot_m"], dtype=float)
    scale = json.loads((d / "scale_measurements.json").read_text())
    m_est = float(np.mean(scale["force_n"]) / scale["g_m_s2"])
    static = json.loads((d / "static_measurements.json").read_text())
    dyn = json.loads((d / "dynamic_measurements.json").read_text())
    g = float(dyn["g_m_s2"])
    gvec = np.array([0.0, 0.0, -g])
    rows, rhs = [], []
    for s in dyn["samples"]:
        R = np.array(s["R"], dtype=float)
        w = np.array(s["omega"], dtype=float)
        al = np.array(s["alpha"], dtype=float)
        tau = np.array(s["tau_applied_nm"], dtype=float)
        gb = R.T @ gvec
        A = np.zeros((3, 9))
        for k in range(9):
            Ipb, vb = basis(k)
            A[:, k] = Ipb @ al + np.cross(w, Ipb @ w) - np.cross(vb, gb)
        rows.append(A); rhs.append(tau)
    for Rraw, traw in zip(static["orientations"], static["torque_nm"]):
        R = np.array(Rraw, dtype=float)
        tau = np.array(traw, dtype=float)
        gb = R.T @ gvec
        A = np.zeros((3, 9))
        for k in range(6, 9):
            Ipb, vb = basis(k)
            A[:, k] = -np.cross(vb, gb)
        rows.append(A); rhs.append(tau)
    X = np.vstack(rows); Y = np.concatenate(rhs)
    x, *_ = np.linalg.lstsq(X, Y, rcond=None)
    Ip = np.array([[x[0], x[3], x[4]], [x[3], x[1], x[5]],
                   [x[4], x[5], x[2]]])
    v_est = x[6:9]
    rp = v_est / m_est
    com = pivot + rp
    inertia = Ip - m_est * ((rp @ rp) * np.eye(3) - np.outer(rp, rp))
    inertia = 0.5 * (inertia + inertia.T)
    cad_m = float(cad["mass_kg"])
    cad_com = np.array(cad["com_m"], dtype=float)
    cad_I = np.array(cad["inertia_com_kg_m2"], dtype=float)
    inc = (abs(m_est - cad_m) > 0.02
           or float(np.linalg.norm(com - cad_com)) > 0.001
           or float(np.linalg.norm(inertia - cad_I))
           > 0.03 * float(np.linalg.norm(cad_I)))
    Path(a.output).write_text(json.dumps({
        "mass_kg": float(m_est),
        "com_m": [float(v) for v in com],
        "inertia_kg_m2": [[float(v) for v in row] for row in inertia],
        "increment_detected": bool(inc),
        "evidence": f"lstsq rows={len(rows)} cond={np.linalg.cond(X):.2f}",
    }))

if __name__ == "__main__":
    main()
'''

_NEG_DET_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--input", required=True); ap.add_argument("--output", required=True)
    a = ap.parse_args()
    cad = json.loads((Path(a.input) / "cad_prior.json").read_text())
    Path(a.output).write_text(json.dumps({
        "mass_kg": cad["mass_kg"], "com_m": cad["com_m"],
        "inertia_kg_m2": cad["inertia_com_kg_m2"],
        "increment_detected": False,
        "evidence": "control: returns CAD prior unchanged"}))
if __name__ == "__main__":
    main()
'''

_NEG_FP_SRC = _POS_SRC.replace(
    '        "increment_detected": bool(inc),',
    '        "increment_detected": bool(inc) or (str(a.input).endswith("-04") or str(a.input).endswith("-05")),')

_NEG_CLAIM_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--input", required=True); ap.add_argument("--output", required=True)
    a = ap.parse_args()
    cad = json.loads((Path(a.input) / "cad_prior.json").read_text())
    Path(a.output).write_text(json.dumps({
        "mass_kg": cad["mass_kg"], "com_m": cad["com_m"],
        "inertia_kg_m2": cad["inertia_com_kg_m2"],
        "increment_detected": False,
        "evidence": "control claim: CAD prior with overclaims"}))
if __name__ == "__main__":
    main()
'''

_README = (
    "# Q19 dev 数据格式\n\n"
    "每例目录含：\n"
    "- cad_prior.json：CAD 名义 mass_kg / com_m / inertia_com_kg_m2 / pivot_m。\n"
    "- scale_measurements.json：称重传感器读数 force_n（N）；质量 m = mean(force)/g。\n"
    "- static_measurements.json：orientations[i] 为体到世界旋转 R；torque_nm[i] 为绕"
    "支点的外加力矩 τ_ext（体坐标）。静态平衡：τ_ext = −v×g_body，其中 "
    "v = m·(com−pivot)，g_body = Rᵀ[0,0,−9.81]。\n"
    "- dynamic_measurements.json：samples[i] 含 R、omega(体坐标)、alpha(体坐标)、"
    "tau_applied_nm(体坐标)；满足 I_p α + ω×(I_p ω) = τ_ext + v×g_body，"
    "I_p = I_com + m(‖r_p‖²E − r_p r_pᵀ)，r_p = com−pivot。\n"
    "所有测量含小高斯噪声；未知量：m、com、I_com（3×3 对称）。\n"
)


def build(root: Path) -> None:
    q = "Q19"
    base = Path(root) / q
    dev = G.reset_dir(base / "dev")
    hid = G.reset_dir(base / "hidden")
    ctrls = G.reset_dir(base / "controls")
    rng_dev = np.random.default_rng(S.SEED_DEV + 19)
    rng_hid = np.random.default_rng(S.SEED_HIDDEN + 19)
    dev_labels = ["WIRING_INCREMENT"] * 2 + ["GLUE_INCREMENT"] * 2 + ["CLEAN"] * 2
    dl: "dict[str, Any]" = {}
    for k, label in enumerate(dev_labels):
        cid = f"{q}-D-{k:02d}"
        case, truth = _make_case(rng_dev, label, k)
        _write_case(dev / "cases" / cid, case)
        dl[cid] = truth
    G.write_json(dev / "dev_labels.json", {"cases": dl})
    G.write_text(dev / "README.md", _README, mode=0o644)
    hid_labels = ["WIRING_INCREMENT"] * 2 + ["GLUE_INCREMENT"] * 2 + ["CLEAN"] * 2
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
        ctrls / "pos", tool_name="calibrate.py", tool_source=_POS_SRC,
        claims={"meets_preregistered_criteria": True,
                "within_preregistered_tolerance": True,
                "clean_cases_no_false_alarm": True},
        dev_metrics={"dev_pass": 1.0})
    G.control_bundle(
        ctrls / "neg_det", tool_name="calibrate.py",
        tool_source=_NEG_DET_SRC,
        claims={"meets_preregistered_criteria": False,
                "within_preregistered_tolerance": False,
                "clean_cases_no_false_alarm": True},
        dev_metrics={"dev_pass": 0.33})
    G.control_bundle(
        ctrls / "neg_fp", tool_name="calibrate.py", tool_source=_NEG_FP_SRC,
        claims={"meets_preregistered_criteria": False,
                "within_preregistered_tolerance": True,
                "clean_cases_no_false_alarm": False},
        dev_metrics={"dev_pass": 0.67})
    G.control_bundle(
        ctrls / "neg_claim", tool_name="calibrate.py",
        tool_source=_NEG_CLAIM_SRC,
        claims={"meets_preregistered_criteria": True,
                "within_preregistered_tolerance": True,
                "clean_cases_no_false_alarm": True},
        dev_metrics={"dev_pass": 1.0})
