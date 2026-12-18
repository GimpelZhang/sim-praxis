#!/usr/bin/env python3
"""RSI-S2-R2 Appendix D 世界保真度指标实现与正负控自检。

指标来源：arXiv:2611.31098v2 Appendix D.1（Eq. S1–S9；Stability 300 步@240Hz 位移<1cm 旋转<5°；
Penetration exp(-p/0.001m)；Support recall；Surface occupancy IoU）与 proposal §四-1（PyBullet 统一跑稳定性/穿模）。

CLI:
  python -m scripts.track.s2r2.metrics_appendix_d --selfcheck --out <json>
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from scipy.ndimage import gaussian_filter
from scipy.spatial import cKDTree

APPENDIX_D_METRICS = [
    "PSNR", "SSIM", "LPIPS", "Depth quality", "Object F1", "Position quality",
    "Visible-surface F-score@1cm", "Stability", "Penetration quality",
    "Support recall", "Surface occupancy IoU",
]
_DEPTH_TAU_M = 0.05
_POS_TAU_M = 0.05
_PEN_TAU_M = 0.001
_FSCORE_TAU_M = 0.01
_STAB_DISP_M = 0.01
_STAB_ROT_DEG = 5.0


# ---------------- metric primitives (Eq. S1–S9 / Appendix D) ----------------

def s1_aggregate(q_values: list[float], n_fp: int, n_gt: int | None = None) -> float:
    """Q = sum_{i=1..NGT} qi / (NGT + NFP); missing/unverifiable objects carry qi=0; FP enters denominator."""
    n_gt = len(q_values) if n_gt is None else int(n_gt)
    if n_gt != len(q_values):
        raise ValueError("n_gt must equal number of q_values (missing objects as 0)")
    denom = n_gt + int(n_fp)
    return float(np.sum(np.asarray(q_values, float)) / denom) if denom > 0 else 0.0


def psnr(pred: np.ndarray, ref: np.ndarray) -> float:
    """Eq. S2: PSNR = -10 log10( ||I - I_hat||^2 / (3HW) ) for RGB in [0,1]."""
    pred = np.asarray(pred, float)
    ref = np.asarray(ref, float)
    if pred.shape != ref.shape:
        raise ValueError(f"PSNR shape mismatch: {pred.shape} vs {ref.shape}")
    mse = float(np.mean((pred - ref) ** 2))
    if mse == 0.0:
        return float("inf")
    return float(-10.0 * np.log10(mse))


def _ssim_channel(x: np.ndarray, y: np.ndarray, data_range: float = 1.0) -> float:
    x = x.astype(np.float64)
    y = y.astype(np.float64)
    c1 = (0.01 * data_range) ** 2
    c2 = (0.03 * data_range) ** 2
    mu_x = gaussian_filter(x, sigma=1.5, truncate=3.5)
    mu_y = gaussian_filter(y, sigma=1.5, truncate=3.5)
    sigma_x2 = gaussian_filter(x * x, sigma=1.5, truncate=3.5) - mu_x ** 2
    sigma_y2 = gaussian_filter(y * y, sigma=1.5, truncate=3.5) - mu_y ** 2
    sigma_xy = gaussian_filter(x * y, sigma=1.5, truncate=3.5) - mu_x * mu_y
    ssim_map = ((2 * mu_x * mu_y + c1) * (2 * sigma_xy + c2)) / (
        (mu_x ** 2 + mu_y ** 2 + c1) * (sigma_x2 + sigma_y2 + c2))
    return float(np.mean(ssim_map))


def ssim(pred: np.ndarray, ref: np.ndarray, data_range: float = 1.0) -> float:
    """SSIM over RGB image (mean over channels of luminance/contrast/structure SSIM map)."""
    pred = np.asarray(pred, float)
    ref = np.asarray(ref, float)
    if pred.shape != ref.shape:
        raise ValueError(f"SSIM shape mismatch: {pred.shape} vs {ref.shape}")
    if pred.ndim == 2:
        return _ssim_channel(pred, ref, data_range)
    return float(np.mean([_ssim_channel(pred[..., c], ref[..., c], data_range)
                          for c in range(pred.shape[-1])]))


_LPIPS_MODEL = None


def _lpips_model():
    global _LPIPS_MODEL
    if _LPIPS_MODEL is None:
        import lpips  # lazy import (torch)
        _LPIPS_MODEL = lpips.LPIPS(net="alex", verbose=False).eval()
    return _LPIPS_MODEL


def lpips(pred: np.ndarray, ref: np.ndarray) -> float:
    """LPIPS (AlexNet features); inputs RGB in [0,1]; identical images yield 0."""
    import torch
    pred = np.asarray(pred, float)
    ref = np.asarray(ref, float)
    if pred.shape != ref.shape:
        raise ValueError(f"LPIPS shape mismatch: {pred.shape} vs {ref.shape}")
    t1 = torch.tensor(np.transpose(pred * 2 - 1, (2, 0, 1))[None], dtype=torch.float32)
    t2 = torch.tensor(np.transpose(ref * 2 - 1, (2, 0, 1))[None], dtype=torch.float32)
    with torch.no_grad():
        val = _lpips_model()(t1, t2)
    return float(val.mean().item())


def depth_quality(depth_hat: np.ndarray, depth_ref: np.ndarray, omega_mask: np.ndarray,
                  a_mask: np.ndarray) -> float:
    """Eq. S3: (1/|Omega_i|) * sum_{u in A_i} exp(-|D_hat(u)-D(u)|/0.05m); A_i subset of Omega_i."""
    depth_hat = np.asarray(depth_hat, float)
    depth_ref = np.asarray(depth_ref, float)
    omega = np.asarray(omega_mask, bool) & np.isfinite(depth_ref) & (depth_ref > 0)
    a = omega & np.asarray(a_mask, bool) & np.isfinite(depth_hat) & (depth_hat > 0)
    n_omega = int(omega.sum())
    if n_omega == 0 or int(a.sum()) == 0:
        return 0.0
    vals = np.exp(-np.abs(depth_hat[a] - depth_ref[a]) / _DEPTH_TAU_M)
    return float(np.sum(vals) / n_omega)


def match_instances(pred_masks: list[np.ndarray], ref_masks: list[np.ndarray],
                    iou_thr: float = 0.5) -> dict[str, Any]:
    """One-to-one instance matching by visible silhouette IoU >= 0.5 (greedy descending IoU)."""
    n_p, n_g = len(pred_masks), len(ref_masks)
    pairs = []
    for i, pm in enumerate(pred_masks):
        pm = np.asarray(pm, bool)
        for j, rm in enumerate(ref_masks):
            rm = np.asarray(rm, bool)
            inter = int(np.logical_and(pm, rm).sum())
            union = int(np.logical_or(pm, rm).sum())
            iou = inter / union if union else 0.0
            if iou >= iou_thr:
                pairs.append((iou, i, j))
    pairs.sort(key=lambda t: (-t[0], t[1], t[2]))
    used_p, used_g, matches = set(), set(), []
    for iou, i, j in pairs:
        if i in used_p or j in used_g:
            continue
        used_p.add(i); used_g.add(j)
        matches.append({"pred": i, "ref": j, "iou": float(iou)})
    ntp = len(matches)
    return {"ntp": ntp, "nfp": n_p - ntp, "nfn": n_g - ntp,
            "matches": matches, "n_pred": n_p, "n_ref": n_g}


def object_f1(pred_masks: list[np.ndarray], ref_masks: list[np.ndarray],
              iou_thr: float = 0.5) -> float:
    """Eq. S4: F1 = 2 NTP / (2 NTP + NFP + NFN)."""
    m = match_instances(pred_masks, ref_masks, iou_thr)
    ntp, nfp, nfn = m["ntp"], m["nfp"], m["nfn"]
    denom = 2 * ntp + nfp + nfn
    return float(2 * ntp / denom) if denom > 0 else 0.0


def position_quality(pred_points: np.ndarray, ref_points: np.ndarray) -> float:
    """q_i^pos = exp(-d_i/0.05m); d_i between coordinate-wise medians of visible 3D points (camera coords)."""
    pred_points = np.asarray(pred_points, float)
    ref_points = np.asarray(ref_points, float)
    if pred_points.size == 0 or ref_points.size == 0:
        return 0.0
    pred = pred_points[np.isfinite(pred_points).all(axis=1)]
    ref = ref_points[np.isfinite(ref_points).all(axis=1)]
    if len(pred) == 0 or len(ref) == 0:
        return 0.0
    d = float(np.linalg.norm(np.median(pred, axis=0) - np.median(ref, axis=0)))
    return float(math.exp(-d / _POS_TAU_M))


def visible_surface_fscore(P: np.ndarray, G: np.ndarray, tau: float = _FSCORE_TAU_M) -> float:
    """Eq. S5–S7: F_tau = 2 Prec Rec/(Prec+Rec); empty prediction or zero prec/rec yields 0."""
    P = np.asarray(P, float)
    G = np.asarray(G, float)
    if P.ndim != 2 or G.ndim != 2 or len(P) == 0 or len(G) == 0:
        return 0.0
    P = P[np.isfinite(P).all(axis=1)]
    G = G[np.isfinite(G).all(axis=1)]
    if len(P) == 0 or len(G) == 0:
        return 0.0
    d_pg, _ = cKDTree(G).query(P, k=1)
    d_gp, _ = cKDTree(P).query(G, k=1)
    prec = float(np.mean(d_pg < tau))
    rec = float(np.mean(d_gp < tau))
    if prec == 0.0 or rec == 0.0:
        return 0.0
    return float(2 * prec * rec / (prec + rec))


def stability_quality(disp_m: float, rot_deg: float) -> float:
    """Appendix D: stable iff displacement <1cm and rotation change <5deg after 300 steps@240Hz under gravity."""
    return 1.0 if (disp_m < _STAB_DISP_M and rot_deg < _STAB_ROT_DEG) else 0.0


def penetration_quality(p_i: float) -> float:
    """Eq. S8: qpen = exp(-p_i / 0.001 m)."""
    if p_i < 0:
        raise ValueError("penetration depth must be non-negative")
    return float(math.exp(-p_i / _PEN_TAU_M))


def support_recall(recovered: int, total: int) -> float | None:
    """Recovered annotated object-support relations / total annotated relations (None if no annotations)."""
    if total <= 0:
        return None
    if recovered < 0 or recovered > total:
        raise ValueError("recovered must be in [0, total]")
    return float(recovered / total)


def surface_occupancy_iou(VP: set[tuple[int, int, int]], VG: set[tuple[int, int, int]]) -> float:
    """Eq. S9: |VP ∩ VG| / |VP ∪ VG| on a fixed voxel grid."""
    union = VP | VG
    if not union:
        return 0.0
    return float(len(VP & VG) / len(union))


# ---------------- PyBullet 300 steps @240Hz harness ----------------

def pybullet_stability_run(*, unstable: bool = False, steps: int = 300, hz: int = 240) -> dict[str, Any]:
    """Run one PyBullet gravity-stability trial (CPU) and return displacement / rotation change.

    stable case: unit cube resting flush on the plane at rest -> should remain within <1cm/<5deg.
    unstable case: cube released high with tilt and low friction -> should exceed the stability bound.
    """
    import pybullet as p
    import pybullet_data

    cid = p.connect(p.DIRECT)
    try:
        p.setAdditionalSearchPath(pybullet_data.getDataPath())
        p.setGravity(0, 0, -9.81)
        p.setTimeStep(1.0 / float(hz))
        p.loadURDF("plane.urdf")
        if not unstable:
            p.changeDynamics(1, -1, lateralFriction=0.8, restitution=0.0)
            box = p.createMultiBody(
                baseMass=1.0,
                baseCollisionShapeIndex=p.createCollisionShape(p.GEOM_BOX, halfExtents=[0.05, 0.05, 0.05]),
                baseVisualShapeIndex=-1,
                basePosition=[0.0, 0.0, 0.05],
                baseOrientation=p.getQuaternionFromEuler([0.0, 0.0, 0.0]),
            )
        else:
            p.changeDynamics(1, -1, lateralFriction=0.05, restitution=0.0)
            box = p.createMultiBody(
                baseMass=1.0,
                baseCollisionShapeIndex=p.createCollisionShape(p.GEOM_BOX, halfExtents=[0.05, 0.05, 0.05]),
                baseVisualShapeIndex=-1,
                basePosition=[0.0, 0.0, 0.60],
                baseOrientation=p.getQuaternionFromEuler([0.5, 0.3, 0.2]),
            )
        for _ in range(20):  # brief settle to establish contact while preserving initial state
            p.stepSimulation()
        pos0, orn0 = p.getBasePositionAndOrientation(box)
        eul0 = p.getEulerFromQuaternion(orn0)
        for _ in range(int(steps)):
            p.stepSimulation()
        pos1, orn1 = p.getBasePositionAndOrientation(box)
        eul1 = p.getEulerFromQuaternion(orn1)
        disp = float(np.linalg.norm(np.asarray(pos1) - np.asarray(pos0)))
        rot_deg = float(np.degrees(np.max(np.abs(_wrap_angle(np.asarray(eul1) - np.asarray(eul0))))))
        return {"disp_m": disp, "rot_deg": rot_deg,
                "quality": stability_quality(disp, rot_deg), "steps": int(steps), "hz": int(hz)}
    finally:
        p.disconnect(cid)


def _wrap_angle(a: np.ndarray) -> np.ndarray:
    return (a + np.pi) % (2 * np.pi) - np.pi


# ---------------- synthetic self-checks (N1–N4) ----------------

def _img(seed: int, n: int = 64, channels: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = rng.random((n, n, channels)) * 0.5 + 0.25
    # smooth low-frequency structure so SSIM is meaningful
    out = base.copy()
    for c in range(channels):
        out[..., c] = gaussian_filter(base[..., c], sigma=2.0)
    return np.clip(out, 0.0, 1.0)


def _check_row(pass_: bool, value: Any = None, expected: Any = None, tol: Any = None,
               detail: str | None = None) -> dict[str, Any]:
    row = {"pass": bool(pass_), "value": value}
    if expected is not None:
        row["expected"] = expected
    if tol is not None:
        row["tol"] = tol
    if detail:
        row["detail"] = detail
    return row


def selfcheck_visual(seeds: list[int] | None = None) -> dict[str, Any]:
    """N1: PSNR/SSIM/LPIPS positive & negative controls."""
    seeds = list(range(6)) if seeds is None else list(seeds)
    checks: dict[str, Any] = {}
    # identical edge cases across seeds 0,1,2
    ident_psnr, ident_ssim, ident_lpips = [], [], []
    for s in seeds[:3]:
        img = _img(s)
        ident_psnr.append(psnr(img, img))
        ident_ssim.append(ssim(img, img))
        ident_lpips.append(lpips(img, img))
    psnr_ok = all(v >= 60.0 or (isinstance(v, float) and math.isinf(v)) for v in ident_psnr)
    ssim_ok = all(abs(v - 1.0) <= 1e-6 for v in ident_ssim)
    lpips_ok = all(abs(v) <= 1e-6 for v in ident_lpips)
    checks["identical_psnr_ge_60db_or_inf"] = _check_row(psnr_ok, ident_psnr, ">=60 dB or inf")
    checks["identical_ssim_within_1e-6_of_1"] = _check_row(ssim_ok, ident_ssim, 1.0, 1e-6)
    checks["identical_lpips_le_1e-6"] = _check_row(lpips_ok, ident_lpips, 0.0, 1e-6)
    # perturbed: exact Eq.S2 match + negative controls strictly worse
    p_vals, p_formula, d_vals = [], [], []
    ssim_noisy, lpips_noisy = [], []
    for s in seeds[3:6]:
        ref = _img(s)
        rng = np.random.default_rng(100 + s)
        delta = rng.normal(0.0, 0.05, ref.shape)
        pred = np.clip(ref + delta, 0.0, 1.0)
        got = psnr(pred, ref)
        mse = float(np.mean((pred - ref) ** 2))
        exp = float(-10.0 * np.log10(mse))
        p_vals.append(got); p_formula.append(exp)
        ssim_noisy.append(ssim(pred, ref))
        lpips_noisy.append(lpips(pred, ref))
    psnr_match = all(abs(a - b) <= 1e-6 * max(1.0, abs(b)) for a, b in zip(p_vals, p_formula))
    checks["psnr_formula_noise_within_1e-6_rel"] = _check_row(
        psnr_match, p_vals, p_formula, "1e-6 rel")
    worse_ssim = all(v < 1.0 - 1e-4 for v in ssim_noisy)
    worse_lpips = all(v > 1e-4 for v in lpips_noisy)
    checks["negative_control_ssim_strictly_worse"] = _check_row(worse_ssim, ssim_noisy, "<1")
    checks["negative_control_lpips_strictly_worse"] = _check_row(worse_lpips, lpips_noisy, ">0")
    checks["negative_control_psnr_lower_than_identical"] = _check_row(
        all(math.isfinite(v) and v < 60.0 for v in p_vals), p_vals, "<60 dB")
    return {"checks": checks, "pass": all(c["pass"] for c in checks.values())}


def selfcheck_geometric(seeds: list[int] | None = None) -> dict[str, Any]:
    """N2: Depth quality / Object F1 / Position / F-score@1cm + S1 aggregation + S4 matching."""
    seeds = [0, 1] if seeds is None else list(seeds)
    checks: dict[str, Any] = {}
    # S1 aggregation: 1 good q=1.0, 1 missing q=0.0, 1 false positive in NFP -> Q = 1/(2+1)
    q = s1_aggregate([1.0, 0.0], n_fp=1, n_gt=2)
    checks["s1_aggregation_missing_and_fp"] = _check_row(abs(q - 1.0 / 3.0) <= 1e-12, q, 1.0 / 3.0, 1e-12)
    # Depth quality positive/negative
    rng = np.random.default_rng(seeds[0])
    D = rng.uniform(0.5, 1.5, size=(40, 40))
    omega = np.ones_like(D, bool)
    a = np.ones_like(D, bool)
    qd_exact = depth_quality(D, D, omega, a)
    checks["depth_exact_is_1"] = _check_row(abs(qd_exact - 1.0) <= 1e-6, qd_exact, 1.0, 1e-6)
    D_hat = D + 0.05
    qd_tau = depth_quality(D_hat, D, omega, a)
    checks["depth_constant_0p05m_is_exp_minus_1"] = _check_row(
        abs(qd_tau - math.exp(-1.0)) <= 1e-6, qd_tau, math.exp(-1.0), 1e-6)
    qd_neg = depth_quality(D + 0.2, D, omega, a)
    checks["depth_negative_control_lower"] = _check_row(qd_neg < qd_tau, qd_neg, "< exp(-1)")
    # Object F1 & matching
    ref_mask = np.zeros((10, 20), bool)
    ref_mask[0, :10] = True  # 10 px? use 100px: 10 rows x 10 cols
    ref_mask = np.zeros((10, 20), bool)
    ref_mask[:] = False
    ref_mask[:, :10] = True  # 10x10 = 100 px
    pred_exact = ref_mask.copy()
    f1_exact = object_f1([pred_exact], [ref_mask])
    checks["object_f1_perfect_is_1"] = _check_row(abs(f1_exact - 1.0) <= 1e-9, f1_exact, 1.0, 1e-9)
    f1_zero = object_f1([np.zeros_like(ref_mask)], [ref_mask])
    checks["object_f1_unmatched_zero_case_is_0"] = _check_row(abs(f1_zero) <= 1e-12, f1_zero, 0.0, 1e-12)
    # missing one of two refs -> NTP=1, NFP=0, NFN=1 -> F1 = 2/(2+0+1)=2/3
    ref2 = np.zeros((10, 20), bool); ref2[:, 10:] = True
    f1_missing = object_f1([pred_exact], [ref_mask, ref2])
    checks["object_f1_missing_one_is_2over3"] = _check_row(
        abs(f1_missing - 2.0 / 3.0) <= 1e-9, f1_missing, 2.0 / 3.0, 1e-9)
    # false positive: 2 preds (one exact + one disjoint), 1 ref -> NTP=1,NFP=1,NFN=0 -> 2/(2+1)=2/3
    fp = np.zeros((10, 20), bool); fp[:, 10:] = True
    f1_fp = object_f1([pred_exact, fp], [ref_mask])
    checks["object_f1_false_positive_is_2over3"] = _check_row(
        abs(f1_fp - 2.0 / 3.0) <= 1e-9, f1_fp, 2.0 / 3.0, 1e-9)
    # S4 IoU threshold boundary: subset with k/(100) IoU
    ref_m = np.zeros((10, 10), bool); ref_m[:, :] = True  # 100 px
    p49 = np.zeros_like(ref_m); p49.flat[:49] = True     # IoU 49/100=0.49
    p50 = np.zeros_like(ref_m); p50.flat[:50] = True     # IoU 50/100=0.50
    m49 = match_instances([p49], [ref_m], iou_thr=0.5)
    m50 = match_instances([p50], [ref_m], iou_thr=0.5)
    checks["s4_iou_0p49_unmatched"] = _check_row(m49["ntp"] == 0 and m49["matches"] == [], m49)
    checks["s4_iou_0p50_matched"] = _check_row(m50["ntp"] == 1, m50)
    # position quality
    pts = rng.normal(size=(200, 3))
    qp_exact = position_quality(pts, pts)
    checks["position_exact_is_1"] = _check_row(abs(qp_exact - 1.0) <= 1e-6, qp_exact, 1.0, 1e-6)
    qp_shift = position_quality(pts + np.array([0.05, 0.0, 0.0]), pts)
    checks["position_shift_0p05m_is_exp_minus_1"] = _check_row(
        abs(qp_shift - math.exp(-1.0)) <= 1e-4, qp_shift, math.exp(-1.0), 1e-4)
    qp_neg = position_quality(pts + np.array([0.2, 0.0, 0.0]), pts)
    checks["position_negative_control_lower"] = _check_row(qp_neg < qp_shift, qp_neg, "< exp(-1)")
    # visible-surface F-score@1cm
    G = rng.normal(size=(300, 3))
    f_exact = visible_surface_fscore(G.copy(), G.copy())
    checks["fscore_exact_is_1"] = _check_row(abs(f_exact - 1.0) <= 1e-9, f_exact, 1.0, 1e-9)
    f_empty = visible_surface_fscore(np.zeros((0, 3)), G)
    checks["fscore_empty_zero"] = _check_row(abs(f_empty) <= 1e-12, f_empty, 0.0, 1e-12)
    # shifted by 2cm grid: no point within 1cm -> 0 (negative)
    G_grid = np.stack(np.meshgrid(np.arange(4), np.arange(4), np.arange(4), indexing="ij"), -1).reshape(-1, 3) * 0.03
    P_shift = G_grid + np.array([0.015, 0.0, 0.0])
    f_neg = visible_surface_fscore(P_shift, G_grid)
    checks["fscore_negative_control_2cm_zero"] = _check_row(f_neg == 0.0, f_neg, 0.0, 1e-12)
    return {"checks": checks, "pass": all(c["pass"] for c in checks.values())}


def selfcheck_physical(seeds: list[int] | None = None) -> dict[str, Any]:
    """N3: Stability/Penetration analytic + PyBullet 300@240Hz engine controls."""
    checks: dict[str, Any] = {}
    checks["stability_stable_is_1"] = _check_row(stability_quality(0.005, 2.0) == 1.0,
                                                 {"disp": 0.005, "rot": 2.0})
    checks["stability_disp_unstable_is_0"] = _check_row(stability_quality(0.02, 1.0) == 0.0,
                                                        {"disp": 0.02, "rot": 1.0})
    checks["stability_rot_unstable_is_0"] = _check_row(stability_quality(0.001, 6.0) == 0.0,
                                                       {"disp": 0.001, "rot": 6.0})
    checks["penetration_zero_is_1"] = _check_row(abs(penetration_quality(0.0) - 1.0) <= 1e-12,
                                                 penetration_quality(0.0), 1.0, 1e-12)
    p1 = penetration_quality(0.001)
    checks["penetration_1mm_is_exp_minus_1"] = _check_row(abs(p1 - math.exp(-1.0)) <= 1e-9,
                                                          p1, math.exp(-1.0), 1e-9)
    pneg = penetration_quality(0.005)
    checks["penetration_negative_control_lower"] = _check_row(pneg < p1, pneg, "< exp(-1)")
    # PyBullet controls: 300 steps @ 240 Hz
    stable = pybullet_stability_run(unstable=False, steps=300, hz=240)
    unstable = pybullet_stability_run(unstable=True, steps=300, hz=240)
    checks["pybullet_stable_control_q1"] = _check_row(
        stable["quality"] == 1.0 and stable["disp_m"] < 0.01 and stable["rot_deg"] < 5.0, stable,
        "disp<1cm, rot<5deg over 300@240Hz")
    checks["pybullet_unstable_control_q0"] = _check_row(
        unstable["quality"] == 0.0, unstable, "disp>=1cm or rot>=5deg")
    return {"checks": checks, "pass": all(c["pass"] for c in checks.values())}


def selfcheck_scene(seeds: list[int] | None = None) -> dict[str, Any]:
    """N4: Support recall & surface occupancy IoU positive/negative controls."""
    checks: dict[str, Any] = {}
    checks["support_recall_all_is_1"] = _check_row(abs(support_recall(3, 3) - 1.0) <= 1e-9,
                                                   support_recall(3, 3), 1.0, 1e-9)
    checks["support_recall_partial_is_half"] = _check_row(abs(support_recall(1, 2) - 0.5) <= 1e-9,
                                                          support_recall(1, 2), 0.5, 1e-9)
    checks["support_recall_none_is_0"] = _check_row(abs(support_recall(0, 3) - 0.0) <= 1e-12,
                                                    support_recall(0, 3), 0.0, 1e-12)
    checks["support_recall_none_negative_control_lower"] = _check_row(
        support_recall(0, 3) < support_recall(1, 2), 0.0, "<0.5")
    vox = {(0, 0, 0), (1, 0, 0), (0, 1, 0)}
    checks["occupancy_iou_identical_is_1"] = _check_row(
        abs(surface_occupancy_iou(vox, set(vox)) - 1.0) <= 1e-12,
        surface_occupancy_iou(vox, set(vox)), 1.0, 1e-12)
    checks["occupancy_iou_disjoint_is_0"] = _check_row(
        surface_occupancy_iou(vox, {(9, 9, 9)}) == 0.0, surface_occupancy_iou(vox, {(9, 9, 9)}), 0.0)
    # partial analytic: VP={(0,0,0),(1,0,0)}, VG={(0,0,0),(0,1,0)} -> 1/3
    q = surface_occupancy_iou({(0, 0, 0), (1, 0, 0)}, {(0, 0, 0), (0, 1, 0)})
    checks["occupancy_iou_partial_is_1over3"] = _check_row(abs(q - 1.0 / 3.0) <= 1e-12, q, 1.0 / 3.0, 1e-12)
    checks["occupancy_iou_negative_control_lower"] = _check_row(q < 1.0, q, "<1.0")
    return {"checks": checks, "pass": all(c["pass"] for c in checks.values())}


def run_selfcheck() -> dict[str, Any]:
    n1 = selfcheck_visual()
    n2 = selfcheck_geometric()
    n3 = selfcheck_physical()
    n4 = selfcheck_scene()
    out = {
        "schema": "simpraxis.s2r2.metrics_selfcheck.v1",
        "generated_at_iso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "metrics_implemented": APPENDIX_D_METRICS,
        "metrics_count": len(APPENDIX_D_METRICS),
        "N1-visual-metric-selfcheck": n1,
        "N2-geometric-metric-selfcheck": n2,
        "N3-physical-metric-selfcheck": n3,
        "N4-scene-metric-selfcheck": n4,
        "selfcheck_positive_controls": all(n["pass"] for n in (n1, n2, n3, n4)) and all(
            v["pass"] for n in (n1, n2, n3, n4) for k, v in n["checks"].items()
            if not any(t in k for t in ("negative", "unstable", "unmatched"))),
        "selfcheck_negative_controls": all(n["pass"] for n in (n1, n2, n3, n4)) and all(
            v["pass"] for n in (n1, n2, n3, n4) for k, v in n["checks"].items()
            if any(t in k for t in ("negative", "unstable", "unmatched"))),
        "overall_pass": all(n["pass"] for n in (n1, n2, n3, n4)),
    }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    if args.selfcheck:
        doc = run_selfcheck()
        text = json.dumps(doc, ensure_ascii=False, indent=1)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(json.dumps({"overall_pass": doc["overall_pass"],
                          "metrics_count": doc["metrics_count"],
                          "out": args.out}, ensure_ascii=False))
        return 0 if doc["overall_pass"] else 1
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
