#!/usr/bin/env python3
"""RSI-S2-R2 自动渲染对比-修正闭环（E2 / 点 1-B / N9）。

对象：hope_scene_0000 重建会话中 SAM3 掩码实例 "can"（真实拍摄帧参考）。
每轮：Blender 按参考相机渲染候选圆柱（mask 与 RGB）→ 误差（mask IoU / PSNR / SSIM，
local_difference 用上游 object_refine.pieces 口径）→ 依据像素质心/包围盒差异自动修改
参数（center, radius, height）→ 接受/拒绝并留逐轮证据。
输出 runs/stage2/hope_scene_0000/loop_rounds.json 与 loop_rounds/round_*.{png,json}。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track.s2r2 import metrics_appendix_d as M  # noqa: E402

BLENDER = "/mnt/assets/simpraxis/rsi_s2r1/blender/blender"
RENDER_SCRIPT = str(Path(__file__).resolve().with_name("blender_render_mask.py"))


def run_blender(params: dict, workdir: Path) -> None:
    pfile = workdir / "render_params.json"
    pfile.write_text(json.dumps(params), encoding="utf-8")
    cp = subprocess.run([BLENDER, "-b", "--factory-startup", "-P", RENDER_SCRIPT, "--", str(pfile)],
                        capture_output=True, text=True, timeout=120)
    if cp.returncode != 0 or not Path(params["out"]).is_file():
        raise RuntimeError(f"blender render failed rc={cp.returncode}: {cp.stdout[-500:]} {cp.stderr[-500:]}")


def _centroid(mask: np.ndarray):
    ys, xs = np.where(mask)
    return float(xs.mean()), float(ys.mean()), int(mask.sum())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--twin-meta", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--label", default="can")
    ap.add_argument("--max-rounds", type=int, default=6)
    a = ap.parse_args(argv)
    session = Path(a.session)
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rdir = out_dir / "loop_rounds"
    rdir.mkdir(exist_ok=True)

    geo = np.load(session / "parsing/geometry.npz")
    masks = np.load(session / "parsing/masks.npz")["masks"]
    inst = json.loads((session / "parsing/instances.json").read_text())
    labels = [i.get("label") for i in inst]
    idx = labels.index(a.label)
    ref_mask = np.asarray(masks[idx], bool)
    W, H = int(geo["depth"].shape[1]), int(geo["depth"].shape[0])
    K = np.asarray(geo["K"], float)
    wf = json.loads((session / "parsing/world_frame.json").read_text())
    R_wc = np.asarray(wf["R_wc"], float)
    o = np.asarray(wf["o"], float)
    ref_rgb = np.asarray(Image.open(session / "capture/rgb.png").convert("RGB"), float) / 255.0
    if ref_rgb.shape[:2] != (H, W):
        ref_rgb = np.asarray(Image.fromarray((ref_rgb * 255).astype(np.uint8)).resize((W, H)), float) / 255.0
    material_rgb = ref_rgb[ref_mask].mean(axis=0).tolist() if ref_mask.any() else [0.5, 0.5, 0.5]

    twin = json.loads(Path(a.twin_meta).read_text())
    obj = twin["objects"][a.label]
    center = np.array(obj["center"], float)
    size = np.array(obj["size"], float)
    params = {"center": center.copy(), "radius": float(size[:2].mean() / 2), "height": float(size[2])}

    def render_and_measure(k: int, p: dict) -> dict:
        mask_out = str(rdir / f"round_{k}_mask.png")
        rgb_out = str(rdir / f"round_{k}_rgb.png")
        cam = {"R_wc": R_wc.tolist(), "o": o.tolist(), "K": K.tolist(), "W": W, "H": H}
        base = {"center": p["center"].tolist(), "radius": float(p["radius"]), "height": float(p["height"]),
                "camera": cam}
        with tempfile.TemporaryDirectory() as td:
            run_blender({**base, "mode": "mask", "out": mask_out}, Path(td))
            run_blender({**base, "mode": "rgb", "out": rgb_out, "material_rgb": material_rgb}, Path(td))
        mimg = np.asarray(Image.open(mask_out).convert("L"), float) / 255.0
        cand = mimg > 0.5
        if cand.shape != ref_mask.shape:
            cand = np.asarray(Image.fromarray((cand * 255).astype(np.uint8)).resize((W, H))) > 127
        inter = int((ref_mask & cand).sum())
        union = int((ref_mask | cand).sum())
        iou = float(inter / union) if union else 0.0
        from calibrated_scene_reconstruction.scene.objects.object_refine import pieces
        local = float(sum(pc[0] for pc in pieces(ref_mask, cand, 0.003)))
        rimg = np.asarray(Image.open(rgb_out).convert("RGB"), float) / 255.0
        if rimg.shape[:2] != (H, W):
            rimg = np.asarray(Image.fromarray((rimg * 255).astype(np.uint8)).resize((W, H)), float) / 255.0
        ps = M.psnr(rimg, ref_rgb)
        ps = float(ps) if np.isfinite(ps) else 99.0
        ss = M.ssim(rimg, ref_rgb)
        return {"round": k, "params": {"center": [float(v) for v in p["center"]],
                                       "radius": float(p["radius"]), "height": float(p["height"])},
                "mask_iou": iou, "local_difference": local, "psnr_db": ps, "ssim": ss,
                "mask_path": mask_out, "rgb_path": rgb_out,
                "candidate_area_px": int(cand.sum()), "reference_area_px": int(ref_mask.sum())}

    def propose(p: dict, m: dict, cand_mask: np.ndarray) -> dict:
        # derive candidate centroid/bbox from last render mask
        mimg = np.asarray(Image.open(m["mask_path"]).convert("L"), float) / 255.0
        cand = mimg > 0.5
        ur, vr, ar = _centroid(ref_mask)
        uc, vc, ac = _centroid(cand)
        ys_r, xs_r = np.where(ref_mask); ys_c, xs_c = np.where(cand)
        wr = max(1, xs_r.max() - xs_r.min() + 1); hrg = max(1, ys_r.max() - ys_r.min() + 1)
        wc = max(1, xs_c.max() - xs_c.min() + 1); hc = max(1, ys_c.max() - ys_c.min() + 1)
        c_w = -R_wc @ o
        p_cam = R_wc.T @ (p["center"] - c_w)
        z = max(0.05, float(p_cam[2]))
        fx, fy = float(K[0, 0]), float(K[1, 1])
        du, dv = (ur - uc), (vr - vc)
        dp = R_wc @ np.array([du * z / fx, dv * z / fy, 0.0])
        new_center = p["center"] + 0.8 * dp
        s_w = np.clip(wr / wc, 0.5, 2.0)
        s_h = np.clip(hrg / hc, 0.5, 2.0)
        new_radius = p["radius"] * (1 + 0.5 * (s_w - 1.0))
        new_height = p["height"] * (1 + 0.5 * (s_h - 1.0))
        return {"center": new_center, "radius": float(max(0.005, new_radius)),
                "height": float(max(0.005, new_height))}

    rounds = []
    best_iou = -1.0
    best_params = None
    accepted = 0
    best_round = None
    p = params
    for k in range(a.max_rounds):
        m = render_and_measure(k, p)
        m["accepted"] = False
        if m["mask_iou"] > best_iou + 1e-6:
            best_iou = m["mask_iou"]
            best_params = {"center": p["center"].copy(), "radius": float(p["radius"]), "height": float(p["height"])}
            best_round = k
            m["accepted"] = True
            if k > 0:
                accepted += 1
        rounds.append(m)
        (rdir / f"round_{k}.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        if m["mask_iou"] >= 0.85 and m["local_difference"] <= 0.02:
            break
        # propose next params from current candidate mask
        mimg = np.asarray(Image.open(m["mask_path"]).convert("L"), float) / 255.0
        if mimg.shape != ref_mask.shape:
            mimg = np.asarray(Image.fromarray((mimg * 255).astype(np.uint8)).resize((W, H)), float) / 255.0
        cand = mimg > 0.5
        if not cand.any():
            break
        p = propose(p, m, cand)

    final = rounds[best_round]
    r0 = rounds[0]
    checks = {
        "accepted_modification_rounds_ge_2": accepted >= 2,
        "all_three_metrics_logged_per_round": all(
            all(key in r for key in ("mask_iou", "psnr_db", "ssim")) for r in rounds),
        "final_mask_iou_ge_0p85": final["mask_iou"] >= 0.85,
        "final_mean_local_difference_le_0p02": final["local_difference"] <= 0.02,
        "mask_iou_reduction_ge_0p05": (final["mask_iou"] - r0["mask_iou"]) >= 0.05,
        "final_psnr_ge_round0": final["psnr_db"] >= r0["psnr_db"] - 1e-9,
        "final_ssim_ge_round0": final["ssim"] >= r0["ssim"] - 1e-9,
    }
    doc = {
        "schema": "simpraxis.s2r2.loop_rounds.v1",
        "scene_id": "hope_scene_0000",
        "dataset": "HOPE-Video",
        "source_capture_sha256": "6d5403b3d15bb56afae8e71b3653e09dee3bf0ae2efe1801280b857a6b5196e1",
        "label": a.label, "instance_id": idx, "reference_mask_area_px": int(ref_mask.sum()),
        "accepted_modification_rounds": accepted,
        "best_round": best_round,
        "rounds": rounds,
        "checks": checks,
        "all_pass": all(checks.values()),
        "note": "Blender 4.5.15 按重建会话参考相机渲染候选；误差含 mask IoU / PSNR / SSIM；local_difference 用上游 pieces(...,0.003)；自动修正平移/半径/高度参数。",
    }
    (out_dir / "loop_rounds.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"all_pass": doc["all_pass"], "best_round": best_round,
                      "final": {"mask_iou": final["mask_iou"], "local_difference": final["local_difference"],
                                "psnr_db": final["psnr_db"], "ssim": final["ssim"]},
                      "accepted": accepted, "checks": checks}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
