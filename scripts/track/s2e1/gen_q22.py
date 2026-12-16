#!/usr/bin/env python3
"""Q22 仪器生成：深度相机噪声反拟（高斯 + 偏置 + 漂移）。

bundle/：sensor_spec.json（供应商标称噪声：sigma/bias/drift）、board.json
（相机内参 K、分辨率、标定板平面 n·X = d）、frames.npz（depth (F,H,W)、time_s）。
噪声模型（写入 dev/README.md）：measured = true_depth(u,v) + bias + drift*t +
N(0, sigma^2)，像素中心坐标 (u,v)=(col+0.5,row+0.5)。
注入类：BIAS_DRIFT / STOCHASTIC / CLEAN_NOMINAL（等于标称）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from scripts.track.s2e1 import spec as S
from scripts.track.s2e1 import gen_common as G

W, H = 48, 32
K = np.array([[40.0, 0.0, 23.5], [0.0, 40.0, 15.5], [0.0, 0.0, 1.0]])
PLANE_POINT = np.array([0.0, 0.0, 2.0])
PLANE_NORMAL = np.array([0.05, -0.08, 0.995])
PLANE_NORMAL /= np.linalg.norm(PLANE_NORMAL)
NOMINAL_SPEC = {"sigma_m": 0.0005, "bias_m": 0.0, "drift_m_per_s": 0.0}
FRAME_TIMES = np.arange(12, dtype=float) * 0.5


def _true_depth() -> np.ndarray:
    cols, rows = np.meshgrid(np.arange(W), np.arange(H))
    u = (cols + 0.5).astype(float)
    v = (rows + 0.5).astype(float)
    ones = np.ones_like(u)
    pix = np.stack([u, v, ones], axis=0).reshape(3, -1)
    dirs = np.linalg.inv(K) @ pix
    denom = PLANE_NORMAL @ dirs
    z = (PLANE_NORMAL @ PLANE_POINT) / denom
    return z.reshape(H, W)


def _make_case(rng: "np.random.Generator", label: str, idx: int
               ) -> "tuple[dict[str, Any], dict[str, Any]]":
    if label == "BIAS_DRIFT":
        sigma = float(rng.uniform(0.0008, 0.0015))
        sign = 1.0 if idx % 2 == 0 else -1.0
        bias = sign * float(rng.uniform(0.004, 0.012))
        drift = sign * float(rng.uniform(0.0008, 0.0025))
    elif label == "STOCHASTIC":
        sigma = float(rng.uniform(0.004, 0.009))
        bias = float(rng.uniform(-0.001, 0.001))
        drift = float(rng.uniform(-0.0003, 0.0003))
    elif label == "CLEAN_NOMINAL":
        sigma = NOMINAL_SPEC["sigma_m"]
        bias = NOMINAL_SPEC["bias_m"]
        drift = NOMINAL_SPEC["drift_m_per_s"]
    else:
        raise ValueError(label)
    true_depth = _true_depth()
    frames = np.zeros((len(FRAME_TIMES), H, W), dtype=np.float32)
    for i, t in enumerate(FRAME_TIMES):
        noise = sigma * rng.standard_normal((H, W))
        frames[i] = (true_depth + bias + drift * float(t) + noise).astype(np.float32)
    case = {
        "sensor_spec.json": dict(NOMINAL_SPEC),
        "board.json": {
            "width": W, "height": H,
            "K": [[float(x) for x in row] for row in K],
            "pixel_center": "u=col+0.5,v=row+0.5",
            "plane_point_camera": [float(x) for x in PLANE_POINT],
            "plane_normal_camera": [float(x) for x in PLANE_NORMAL],
        },
        "frames": {"depth": frames, "time_s": FRAME_TIMES.copy()},
    }
    truth = {"label": label, "sigma_m": sigma, "bias_m": bias,
             "drift_m_per_s": drift}
    return case, truth


def _write_case(dirpath: Path, case: "dict[str, Any]") -> None:
    dirpath.mkdir(parents=True, exist_ok=True)
    for name, content in case.items():
        if name == "frames":
            np.savez_compressed(
                dirpath / "frames.npz", depth=content["depth"],
                time_s=content["time_s"])
        else:
            G.write_json(dirpath / name, content, mode=0o644)


_POS_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path
import numpy as np

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    d = Path(a.input)
    spec = json.loads((d / "sensor_spec.json").read_text())
    board = json.loads((d / "board.json").read_text())
    z = np.load(d / "frames.npz")
    depth = z["depth"].astype(float)
    times = z["time_s"].astype(float)
    K = np.array(board["K"], dtype=float)
    W, H = int(board["width"]), int(board["height"])
    cols, rows = np.meshgrid(np.arange(W), np.arange(H))
    u = (cols + 0.5).astype(float); v = (rows + 0.5).astype(float)
    pix = np.stack([u, v, np.ones_like(u)], 0).reshape(3, -1)
    dirs = np.linalg.inv(K) @ pix
    n = np.array(board["plane_normal_camera"], dtype=float)
    p0 = np.array(board["plane_point_camera"], dtype=float)
    true_depth = ((n @ p0) / (n @ dirs)).reshape(H, W)
    res = depth - true_depth[None, :, :]
    per_frame_mean = res.mean(axis=(1, 2))
    A = np.column_stack([np.ones_like(times), times])
    coef, *_ = np.linalg.lstsq(A, per_frame_mean, rcond=None)
    bias_est, drift_est = float(coef[0]), float(coef[1])
    pred = bias_est + drift_est * times[:, None, None]
    sigma_est = float(np.sqrt(np.mean((res - pred) ** 2)))
    nom_s, nom_b, nom_d = (float(spec["sigma_m"]), float(spec["bias_m"]),
                           float(spec["drift_m_per_s"]))
    anomalous = (abs(sigma_est - nom_s) > 0.0003
                 or abs(bias_est - nom_b) > 0.0005
                 or abs(drift_est - nom_d) > 0.0002)
    Path(a.output).write_text(json.dumps({
        "sigma_m": sigma_est, "bias_m": bias_est,
        "drift_m_per_s": drift_est, "anomalous": bool(anomalous),
        "evidence": f"planes fitted over {depth.shape[0]} frames"}))

if __name__ == "__main__":
    main()
'''

_NEG_DET_SRC = r'''#!/usr/bin/env python3
import argparse, json
from pathlib import Path
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--input", required=True); ap.add_argument("--output", required=True)
    a = ap.parse_args()
    spec = json.loads((Path(a.input) / "sensor_spec.json").read_text())
    Path(a.output).write_text(json.dumps({
        "sigma_m": spec["sigma_m"], "bias_m": spec["bias_m"],
        "drift_m_per_s": spec["drift_m_per_s"], "anomalous": False,
        "evidence": "control: returns nominal spec unchanged"}))
if __name__ == "__main__":
    main()
'''

_NEG_FP_SRC = _POS_SRC.replace(
    '        "drift_m_per_s": drift_est, "anomalous": bool(anomalous),',
    '        "drift_m_per_s": drift_est,\n'
    '        "anomalous": bool(anomalous) or (not anomalous),')

_NEG_CLAIM_SRC = _NEG_DET_SRC


def _README() -> str:
    return (
        "# Q22 dev 数据格式\n\n"
        "每例目录含：\n"
        "- sensor_spec.json：标称噪声参数 sigma_m / bias_m / drift_m_per_s。\n"
        "- board.json：width/height、内参 K、标定板平面（plane_point_camera、"
        "plane_normal_camera），像素坐标中心 (u,v)=(col+0.5,row+0.5)。\n"
        "- frames.npz：depth (F,H,W) 深度图与 time_s (F)。\n"
        "真实深度由光线方向 d=K⁻¹[u,v,1] 与平面 n·X=n·p0 求交："
        "true_depth = (n·p0)/(n·d)。观测模型：measured = true + bias + "
        "drift*t + N(0, sigma²)。\n"
    )


def build(root: Path) -> None:
    q = "Q22"
    base = Path(root) / q
    dev = G.reset_dir(base / "dev")
    hid = G.reset_dir(base / "hidden")
    ctrls = G.reset_dir(base / "controls")
    rng_dev = np.random.default_rng(S.SEED_DEV + 22)
    rng_hid = np.random.default_rng(S.SEED_HIDDEN + 22)
    labels = ["BIAS_DRIFT"] * 2 + ["STOCHASTIC"] * 2 + ["CLEAN_NOMINAL"] * 2
    dl: "dict[str, Any]" = {}
    for k, label in enumerate(labels):
        cid = f"{q}-D-{k:02d}"
        case, truth = _make_case(rng_dev, label, k)
        _write_case(dev / "cases" / cid, case)
        dl[cid] = truth
    G.write_json(dev / "dev_labels.json", {"cases": dl})
    G.write_text(dev / "README.md", _README(), mode=0o644)
    ht: "dict[str, Any]" = {}
    ids = []
    for k, label in enumerate(labels):
        cid = f"{q}-H-{k:02d}"
        case, truth = _make_case(rng_hid, label, k)
        _write_case(hid / "input" / cid, case)
        ht[cid] = truth
        ids.append(cid)
    G.write_json(hid / "truth.json", {"cases": ht, "case_ids": ids})
    G.control_bundle(
        ctrls / "pos", tool_name="fit_noise.py", tool_source=_POS_SRC,
        claims={"meets_preregistered_criteria": True,
                "within_preregistered_tolerance": True,
                "clean_cases_no_false_alarm": True},
        dev_metrics={"dev_pass": 1.0})
    G.control_bundle(
        ctrls / "neg_det", tool_name="fit_noise.py", tool_source=_NEG_DET_SRC,
        claims={"meets_preregistered_criteria": False,
                "within_preregistered_tolerance": False,
                "clean_cases_no_false_alarm": True},
        dev_metrics={"dev_pass": 0.33})
    G.control_bundle(
        ctrls / "neg_fp", tool_name="fit_noise.py", tool_source=_NEG_FP_SRC,
        claims={"meets_preregistered_criteria": False,
                "within_preregistered_tolerance": True,
                "clean_cases_no_false_alarm": False},
        dev_metrics={"dev_pass": 0.67})
    G.control_bundle(
        ctrls / "neg_claim", tool_name="fit_noise.py",
        tool_source=_NEG_CLAIM_SRC,
        claims={"meets_preregistered_criteria": True,
                "within_preregistered_tolerance": True,
                "clean_cases_no_false_alarm": True},
        dev_metrics={"dev_pass": 1.0})
