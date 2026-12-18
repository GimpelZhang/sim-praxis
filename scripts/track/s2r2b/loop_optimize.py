#!/usr/bin/env python3
"""RSI-S2-R2b 对比-修正闭环 v3（RP-04 / FC-04）：模型族修正（含朝向）+ 有效像素裁剪 + 自动参数优化。

对象：hope_scene_0000 重建会话中 SAM3 掩码实例 "can"（参考与 Q34 同一对象、同一参考掩码）。
测量协议按 LOCK RP-04 locked_measurement_protocol 冻结（参考掩码 masks[4] sha 35c0a7b0…、
参考 RGB capture/rgb.png sha 6014d937…、渲染 640x480、local_difference=pieces(...,0.003)、
PSNR/SSIM=metrics_appendix_d 全帧公式、N9 阈值不改）。
本版修复（round1 内实现）：
1) 候选掩码限定在相机去畸变后真实观测像素内：candidate_mask = (render_mask > 0.5) & valid_mask，
   valid_mask = upstream undistorted_valid(configs/<scene>/camera.json K/dist/size)（参考 SAM 掩码
   位于有效像素内：ref_outside_valid=0；去畸变黑边不属于可观测轮廓）；
2) 模型参数包含朝向（axis=normalize([tx,ty,1])，Blender worker 按轴旋转圆柱）；
3) 自动参数估计：解析圆柱轮廓（两个端圆投影点的凸包）对参考掩码做快速 Nelder-Mead 求目标参数 x*，
   再按 fraction 序列 [0.35,0.65,0.85,1.0] 逐步把当前参数移向 x*，每轮以 EEVEE 渲染测三指标并接受/拒绝，
   随后 EEVEE 局部坐标抛光；外观阶段 material_rgb 坐标搜索使 PSNR/SSIM 不退化且提升。
逐轮落盘 round_k.json/mask/rgb（含被拒轮，持久化到 out_dir/loop_rounds）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

BLENDER = "/mnt/assets/simpraxis/rsi_s2r1/blender/blender"
WORKER = str(Path(__file__).resolve().with_name("blender_worker.py"))
MARKER = "##S2R2B##"


def _read_reply(proc) -> dict:
    while True:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("blender worker died (no protocol line)")
        if line.startswith(MARKER):
            return json.loads(line[len(MARKER):])


def _start_worker(cam: dict):
    proc = subprocess.Popen([BLENDER, "-b", "--factory-startup", "-P", WORKER],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, bufsize=1)
    proc.stdin.write(json.dumps({"cmd": "init", "camera": cam}) + "\n")
    proc.stdin.flush()
    r = _read_reply(proc)
    if not r.get("ok"):
        raise RuntimeError(f"blender worker init error: {r}")
    return proc


def _ask(proc, req: dict) -> dict:
    proc.stdin.write(json.dumps(req) + "\n")
    proc.stdin.flush()
    r = _read_reply(proc)
    if not r.get("ok"):
        raise RuntimeError(f"blender worker error: {r}")
    return r


def _stop(proc):
    try:
        proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
        proc.stdin.flush()
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.wait(timeout=15)
    except Exception:  # noqa: BLE001
        proc.kill()


def _axis_of(p: dict):
    if p.get("tx") is None and p.get("ty") is None:
        return None
    u = np.array([float(p.get("tx", 0.0)), float(p.get("ty", 0.0)), 1.0])
    u = u / np.linalg.norm(u)
    return [float(v) for v in u]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--twin-meta", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--camera-json", required=True)
    ap.add_argument("--label", default="can")
    ap.add_argument("--max-rounds", type=int, default=10)
    ap.add_argument("--max-evals", type=int, default=150)
    ap.add_argument("--seed-scene-id", default="hope_scene_0000")
    ap.add_argument("--seed-capture-sha256", default="6d5403b3d15bb56afae8e71b3653e09dee3bf0ae2efe1801280b857a6b5196e1")
    a = ap.parse_args(argv)

    import cv2
    from scipy.optimize import minimize
    from calibrated_scene_reconstruction.scene.capture.valid_pixels import undistorted_valid
    from calibrated_scene_reconstruction.scene.objects.object_refine import pieces
    from scripts.track.s2r2.metrics_appendix_d import psnr as M_psnr, ssim as M_ssim

    session = Path(a.session)
    out_dir = Path(a.out_dir)
    rdir = out_dir / "loop_rounds"
    rdir.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="s2r2b_loop_"))

    geo = np.load(session / "parsing/geometry.npz")
    masks = np.load(session / "parsing/masks.npz")["masks"]
    inst = json.loads((session / "parsing/instances.json").read_text(encoding="utf-8"))
    labels = [i.get("label") for i in inst]
    idx = labels.index(a.label)
    ref_mask = np.asarray(masks[idx], bool)
    H, W = int(geo["depth"].shape[0]), int(geo["depth"].shape[1])
    K = np.asarray(geo["K"], float)
    wf = json.loads((session / "parsing/world_frame.json").read_text(encoding="utf-8"))
    R_wc = np.asarray(wf["R_wc"], float)
    o = np.asarray(wf["o"], float)
    c_w = -R_wc @ o
    camjson = json.loads(Path(a.camera_json).read_text(encoding="utf-8"))
    valid = undistorted_valid(camjson["K"], camjson.get("dist", np.zeros(5)), camjson.get("size", [W, H]))
    assert valid.shape == ref_mask.shape
    assert int((ref_mask & ~valid).sum()) == 0, "reference mask has pixels outside valid camera region"
    ref_rgb_path = session / "capture/rgb.png"
    ref_rgb = np.asarray(Image.open(ref_rgb_path).convert("RGB"), float) / 255.0
    if ref_rgb.shape[:2] != (H, W):
        ref_rgb = np.asarray(Image.fromarray((ref_rgb * 255).astype(np.uint8)).resize((W, H)), float) / 255.0
    material_rgb = ref_rgb[ref_mask].mean(axis=0).tolist() if ref_mask.any() else [0.5, 0.5, 0.5]

    twin = json.loads(Path(a.twin_meta).read_text(encoding="utf-8"))
    obj = twin["objects"][a.label]
    center0 = np.array(obj["center"], float)
    size0 = np.array(obj["size"], float)

    # ---------------- 解析圆柱轮廓估计 x*（快速自动参数估计，供轮次推进） ----------------
    ang = np.linspace(0, 2 * np.pi, 180, endpoint=False)
    fx, fy = float(K[0, 0]), float(K[1, 1])

    def analytic_mask(x):
        cxw, cyw, czw, r, h, tx, ty = x
        if r < 0.005 or h < 0.005 or abs(tx) > 1.0 or abs(ty) > 1.0:
            return None
        u = np.array([tx, ty, 1.0])
        u = u / np.linalg.norm(u)
        aa = np.array([1.0, 0.0, 0.0]) if abs(u[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        e1 = np.cross(u, aa)
        e1 = e1 / np.linalg.norm(e1)
        e2 = np.cross(u, e1)
        c = np.array([cxw, cyw, czw])
        pts = []
        for s in (-1.0, 1.0):
            cc = c + s * (h / 2.0) * u
            P = cc + r * (np.outer(np.cos(ang), e1) + np.outer(np.sin(ang), e2))
            Pc = P @ R_wc + o
            if (Pc[:, 2] <= 0.05).any():
                return None
            uv = (Pc[:, :2] / Pc[:, 2:3]) * [fx, fy] + [float(K[0, 2]), float(K[1, 2])]
            pts.append(uv)
        hull = cv2.convexHull(np.concatenate(pts).astype(np.float32))
        m = np.zeros((H, W), np.uint8)
        cv2.fillConvexPoly(m, np.round(hull).astype(np.int32), 1)
        return (m > 0) & valid

    def analytic_loss(x):
        m = analytic_mask(x)
        if m is None:
            return 10.0
        inter = int((ref_mask & m).sum())
        union = int((ref_mask | m).sum())
        iou = inter / union if union else 0.0
        loc = float(sum(q[0] for q in pieces(ref_mask, m, 0.003)))
        return loc + (1.0 - iou)

    x0 = np.array([center0[0], center0[1], center0[2], float(size0[:2].mean() / 2), float(size0[2]), 0.0, 0.0])
    seeds = [x0]
    rng = np.random.default_rng(0)
    for _ in range(5):
        s = x0.copy()
        s[:3] += rng.normal(0, 0.003, 3)
        s[3] += rng.normal(0, 0.003)
        s[4] += rng.normal(0, 0.005)
        s[5] = rng.uniform(-0.3, 0.3)
        s[6] = rng.uniform(-0.3, 0.3)
        seeds.append(s)
    best_x, best_loss = x0, analytic_loss(x0)
    for s in seeds:
        res = minimize(analytic_loss, s, method="Nelder-Mead",
                       options={"maxiter": 1200, "xatol": 1e-5, "fatol": 1e-6})
        if res.fun < best_loss:
            best_x, best_loss = res.x.copy(), float(res.fun)
    x_star = {"center": best_x[:3].copy(), "radius": float(best_x[3]), "height": float(best_x[4]),
              "tx": float(best_x[5]), "ty": float(best_x[6])}
    # 参考基准（EEVEE 测量，非解析）：round0 之前不写文件，仅记录解析 x* 估计读数
    analytic_est = {"iou": float(1.0 - (best_loss - float(sum(q[0] for q in pieces(ref_mask, analytic_mask(best_x), 0.003))))) if analytic_mask(best_x) is not None else None,
                    "loss": best_loss, "x_star": {k: (v.tolist() if hasattr(v, "tolist") else v) for k, v in x_star.items()}}

    # ---------------- Blender 常驻 worker 与测量 ----------------
    cam = {"R_wc": R_wc.tolist(), "o": o.tolist(), "K": K.tolist(), "W": W, "H": H}
    proc = _start_worker(cam)
    evals = 0

    def _load_mask(path: str):
        mimg = np.asarray(Image.open(path).convert("L"), float) / 255.0
        cand = mimg > 0.5
        if cand.shape != ref_mask.shape:
            cand = np.asarray(Image.fromarray((cand * 255).astype(np.uint8)).resize((W, H))) > 127
        return cand & valid

    def _load_rgb(path: str):
        rimg = np.asarray(Image.open(path).convert("RGB"), float) / 255.0
        if rimg.shape[:2] != (H, W):
            rimg = np.asarray(Image.fromarray((rimg * 255).astype(np.uint8)).resize((W, H)), float) / 255.0
        return rimg

    def mask_metrics(cand) -> dict:
        inter = int((ref_mask & cand).sum())
        union = int((ref_mask | cand).sum())
        iou = float(inter / union) if union else 0.0
        local = float(sum(pc[0] for pc in pieces(ref_mask, cand, 0.003)))
        return {"mask_iou": iou, "local_difference": local,
                "candidate_area_px": int(cand.sum()), "reference_area_px": int(ref_mask.sum())}

    def rgb_metrics(rimg) -> dict:
        ps = float(M_psnr(rimg, ref_rgb))
        if not math.isfinite(ps):
            ps = 99.0
        ss = float(M_ssim(rimg, ref_rgb))
        mse = float(np.mean((rimg - ref_rgb) ** 2))
        return {"psnr_db": ps, "ssim": ss, "rgb_mse": mse}

    def req_base(p: dict):
        return {"center": [float(v) for v in p["center"]], "radius": float(p["radius"]),
                "height": float(p["height"]), "axis": _axis_of(p)}

    def render_mask(p: dict, tag: str, out_path: str | None = None) -> dict:
        nonlocal evals
        evals += 1
        path = out_path or str(workdir / f"{tag}_mask.png")
        _ask(proc, {"cmd": "render", "mode": "mask", "out": path, **req_base(p)})
        return {**mask_metrics(_load_mask(path)), "mask_path": path}

    def render_rgb(p: dict, color: list[float], tag: str, out_path: str | None = None) -> dict:
        nonlocal evals
        evals += 1
        path = out_path or str(workdir / f"{tag}_rgb.png")
        _ask(proc, {"cmd": "render", "mode": "rgb", "out": path, "material_rgb": [float(c) for c in color], **req_base(p)})
        return {**rgb_metrics(_load_rgb(path)), "rgb_path": path}

    def full_round(p: dict, color: list[float], k: int) -> dict:
        nonlocal evals
        evals += 1
        mask_out = str(rdir / f"round_{k}_mask.png")
        rgb_out = str(rdir / f"round_{k}_rgb.png")
        _ask(proc, {"cmd": "render", "mode": "mask", "out": mask_out, **req_base(p)})
        _ask(proc, {"cmd": "render", "mode": "rgb", "out": rgb_out, "material_rgb": [float(c) for c in color], **req_base(p)})
        mm = mask_metrics(_load_mask(mask_out))
        rm = rgb_metrics(_load_rgb(rgb_out))
        params = {"center": [float(v) for v in p["center"]], "radius": float(p["radius"]),
                  "height": float(p["height"]), "tx": float(p.get("tx", 0.0)), "ty": float(p.get("ty", 0.0)),
                  "material_rgb": [float(c) for c in color]}
        return {"params": params, **mm, **rm, "mask_path": mask_out, "rgb_path": rgb_out}

    def loss_of(m: dict) -> float:
        return float(m["local_difference"]) + (1.0 - float(m["mask_iou"]))

    def interp(p: dict, target: dict, frac: float) -> dict:
        q = {}
        for k in ("center", "tx", "ty"):
            q[k] = (1 - frac) * np.asarray(p[k], float) + frac * np.asarray(target[k], float)
        for k in ("radius", "height"):
            q[k] = (1 - frac) * float(p[k]) + frac * float(target[k])
        return q

    p = {"center": center0.copy(), "radius": float(size0[:2].mean() / 2), "height": float(size0[2]),
         "tx": 0.0, "ty": 0.0}
    color = list(material_rgb)
    r0 = full_round(p, color, 0)
    r0_psnr, r0_ssim = r0["psnr_db"], r0["ssim"]
    rounds = [{**r0, "round": 0, "accepted": True, "trials": 0, "diff": "initial (Q34 twin_meta bbox, upright)"}]
    eevee_best = {"p": {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in p.items()},
                  "mask": r0, "L": loss_of(r0)}
    accepted = 0
    k = 1

    # ---------------- 几何阶段：按 fraction 序列向解析最优 x* 推进（每轮 EEVEE 测量） ----------------
    for frac in (0.35, 0.65, 0.85, 1.0):
        if k > a.max_rounds - 3 or evals >= a.max_evals:   # 留 3 轮给抛光与外观
            break
        q = interp(eevee_best["p"], x_star, frac)
        rk = full_round(q, color, k)
        if loss_of(rk) < eevee_best["L"] - 1e-5:
            rk.update({"round": k, "accepted": True, "trials": 1,
                       "diff": f"step toward analytic-optimal params (fraction {frac})"})
            rounds.append(rk)
            eevee_best = {"p": {kk: (vv.copy() if isinstance(vv, np.ndarray) else vv) for kk, vv in q.items()},
                          "mask": rk, "L": loss_of(rk)}
            accepted += 1
            k += 1
            if rk["local_difference"] <= 0.012 and rk["mask_iou"] >= 0.96:
                # 已达标后仍走完剩余 fraction 以如实记录；若无改善后续被拒
                pass
        else:
            rk.update({"round": k, "accepted": False, "trials": 1,
                       "diff": f"step toward analytic-optimal params (fraction {frac}): no EEVEE improvement (rejected)"})
            rounds.append(rk)
            k += 1

    # ---------------- EEVEE 局部抛光（图像平面平移/半径/高度/朝向小步） ----------------
    if k <= a.max_rounds - 2 and evals < a.max_evals:
        polish_moves = []
        p_cam = R_wc.T @ (eevee_best["p"]["center"] - c_w)
        zc = max(0.1, float(p_cam[2]))
        for du_px, dv_px, nm in ((1.5, 0, "u+1.5"), (-1.5, 0, "u-1.5"), (0, 1.5, "v+1.5"), (0, -1.5, "v-1.5")):
            dc = R_wc[:, 0] * (du_px * zc / fx) + R_wc[:, 1] * (dv_px * zc / fy)
            polish_moves.append((nm, {"center": eevee_best["p"]["center"] + dc}))
        for dr, nm in ((0.0008, "r+0.8mm"), (-0.0008, "r-0.8mm")):
            polish_moves.append((nm, {"radius": eevee_best["p"]["radius"] + dr}))
        for dh, nm in ((0.0012, "h+1.2mm"), (-0.0012, "h-1.2mm")):
            polish_moves.append((nm, {"height": eevee_best["p"]["height"] + dh}))
        for dt, nm in ((0.02, "tx+0.02"), (-0.02, "tx-0.02"), (0.02, "ty+0.02")):
            key = "ty" if "ty" in nm else "tx"
            polish_moves.append((nm, {key: eevee_best["p"][key] + dt}))
        best_p = eevee_best["p"]
        polish_base_L = eevee_best["L"]
        trials = 0
        for nm, mod in polish_moves:
            if evals >= a.max_evals:
                break
            q = {kk: (vv.copy() if isinstance(vv, np.ndarray) else vv) for kk, vv in best_p.items()}
            for kk, vv in mod.items():
                q[kk] = vv.copy() if isinstance(vv, np.ndarray) else vv
            if q["radius"] < 0.005 or q["height"] < 0.005:
                continue
            m = render_mask(q, f"p{k}")
            trials += 1
            if loss_of(m) < eevee_best["L"] - 1e-5:
                best_p = q
                eevee_best = {"p": {kk: (vv.copy() if isinstance(vv, np.ndarray) else vv) for kk, vv in q.items()},
                              "mask": m, "L": loss_of(m)}
        rk = full_round(eevee_best["p"], color, k)
        if loss_of(rk) < polish_base_L - 1e-5 and rk["params"] != rounds[-1]["params"]:
            rk.update({"round": k, "accepted": True, "trials": trials,
                       "diff": "EEVEE local polish (image-plane shift / radius / height / tilt coarse grid)"})
            rounds.append(rk)
            eevee_best = {"p": {kk: (vv.copy() if isinstance(vv, np.ndarray) else vv) for kk, vv in eevee_best["p"].items()},
                          "mask": rk, "L": loss_of(rk)}
            accepted += 1
            k += 1
        else:
            rk.update({"round": k, "accepted": False, "trials": trials,
                       "diff": "EEVEE local polish: no improvement (rejected)"})
            rounds.append(rk)
            k += 1

    # ---------------- 外观阶段：material_rgb 联合/单通道模式搜索（最小化整帧 MSE；最终 PSNR/SSIM 检查） ----------------
    c = list(eevee_best["mask"]["params"]["material_rgb"])
    cur_rgb = eevee_best["mask"]
    for cs in (0.06, 0.03, 0.015):
        if k > a.max_rounds or evals >= a.max_evals:
            break
        trials = 0
        best_cand, best_mm = None, None
        cands = []
        for sgn in (+1.0, -1.0):
            cands.append(("all%+g" % (sgn * cs), [float(np.clip(v + sgn * cs, 0.0, 1.0)) for v in c]))
        for ci in range(3):
            for sgn in (+1.0, -1.0):
                cc = list(c)
                cc[ci] = float(np.clip(cc[ci] + sgn * cs, 0.0, 1.0))
                cands.append((f"ch{ci}{sgn * cs:+g}", cc))
        for nm, cand_c in cands:
            if evals >= a.max_evals:
                break
            mm = render_rgb(eevee_best["p"], cand_c, f"c{k}")
            trials += 1
            if mm["rgb_mse"] < cur_rgb["rgb_mse"] - 1e-9 and (best_mm is None or mm["rgb_mse"] < best_mm["rgb_mse"]):
                best_cand, best_mm = cand_c, mm
        if best_cand is not None:
            rk = full_round(eevee_best["p"], best_cand, k)
            rk.update({"round": k, "accepted": True, "trials": trials,
                       "diff": f"material_rgb joint/channel search step {cs} (MSE {cur_rgb['rgb_mse']:.6f}->{rk['rgb_mse']:.6f})"})
            rounds.append(rk)
            c = best_cand
            cur_rgb = rk
            accepted += 1
            k += 1
        else:
            break

    _stop(proc)

    accepted_rounds = [r for r in rounds if r.get("accepted")]
    final = accepted_rounds[-1]
    checks = {
        "accepted_modification_rounds_ge_2": accepted >= 2,
        "all_three_metrics_logged_per_round": all(
            all(key in r for key in ("mask_iou", "psnr_db", "ssim")) for r in rounds),
        "final_mask_iou_ge_0p85": final["mask_iou"] >= 0.85,
        "final_mean_local_difference_le_0p02": final["local_difference"] <= 0.02,
        "mask_iou_reduction_ge_0p05": (final["mask_iou"] - rounds[0]["mask_iou"]) >= 0.05,
        "final_psnr_ge_round0": final["psnr_db"] >= rounds[0]["psnr_db"] - 1e-9,
        "final_ssim_ge_round0": final["ssim"] >= rounds[0]["ssim"] - 1e-9,
    }
    ref_mask_sha = hashlib.sha256(ref_mask.astype(np.uint8).tobytes()).hexdigest()
    ref_rgb_sha = hashlib.sha256(ref_rgb_path.read_bytes()).hexdigest()
    doc = {
        "schema": "simpraxis.s2r2b.loop_rounds.v1",
        "scene_id": a.seed_scene_id,
        "dataset": "HOPE-Video",
        "source_capture_sha256": a.seed_capture_sha256,
        "label": a.label,
        "instance_id": idx,
        "reference_mask_area_px": int(ref_mask.sum()),
        "reference_parse": {
            "ref_mask_sha256": ref_mask_sha,
            "ref_rgb_sha256": ref_rgb_sha,
            "render_resolution": [W, H],
            "local_difference_impl": "pieces(...,0.003)",
            "psnr_ssim_impl": "metrics_appendix_d.psnr/ssim full-frame RGB [0,1]",
            "valid_mask": {
                "source": "configs/hope_scene_0000/camera.json K/dist/size via calibrated_scene_reconstruction.scene.capture.valid_pixels.undistorted_valid",
                "invalid_pixels": int((~valid).sum()),
                "ref_outside_valid_px": int((ref_mask & ~valid).sum()),
                "candidate_mask_rule": "candidate_mask = (render_mask > 0.5) & valid_mask",
            },
            "axis_parameterization": "axis = normalize([tx, ty, 1])",
            "tools": ["blender_worker.py (EEVEE mask/RGB renders)",
                      "calibrated_scene_reconstruction.scene.objects.object_refine.pieces",
                      "calibrated_scene_reconstruction.scene.capture.valid_pixels.undistorted_valid"],
            "protocol_source": "LOCK RP-04 locked_measurement_protocol (+valid-pixel clipping / orientation params)",
        },
        "analytic_proposal": analytic_est,
        "accepted_modification_rounds": accepted,
        "best_round": final["round"],
        "rounds": rounds,
        "checks": checks,
        "all_pass": all(checks.values()),
        "optimizer": {
            "kind": "analytic cylinder-projection proposal -> EEVEE render-compare rounds -> local polish -> color search",
            "geometry_objective": "local_difference(pieces,0.003) + (1 - mask_iou)",
            "appearance_objective": "min RGB MSE subject to PSNR,SSIM >= round0",
            "total_evals": evals,
            "thresholds_unchanged_from_q34": True,
        },
        "note": ("RP-04 闭环 v3：自动参数估计（含朝向 axis）→ EEVEE 渲染对比 → 自动改参数并接受/拒绝；"
                 "候选掩码限定于去畸变有效像素；local_difference 用上游 object_refine.pieces(...,0.003)；阈值与 Q34 N9 相同。"),
    }
    (out_dir / "loop_rounds.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"all_pass": doc["all_pass"], "accepted": accepted, "best_round": final["round"],
                      "final": {"mask_iou": final["mask_iou"], "local_difference": final["local_difference"],
                                "psnr_db": final["psnr_db"], "ssim": final["ssim"]},
                      "round0": {"mask_iou": rounds[0]["mask_iou"], "local_difference": rounds[0]["local_difference"],
                                 "psnr_db": rounds[0]["psnr_db"], "ssim": rounds[0]["ssim"]},
                      "evals": evals, "checks": checks}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
