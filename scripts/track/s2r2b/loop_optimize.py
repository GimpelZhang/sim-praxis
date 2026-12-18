#!/usr/bin/env python3
"""RSI-S2-R2b 对比-修正闭环 v2（RP-04 / FC-04）：细粒度自动参数优化 + 颜色参数优化。

对象：hope_scene_0000 重建会话中 SAM3 掩码实例 "can"（真实拍摄帧参考；与 Q34 同一对象与参考）。
测量协议按 LOCK RP-04 locked_measurement_protocol 冻结：
- 参考掩码 masks[4] bool 480x640 area 8558（sha256 35c0a7b0…）；
- 参考 RGB capture/rgb.png（sha256 6014d937…）；渲染分辨率 640x480；
- local_difference = sum(share for pieces(ref_mask, cand_mask, 0.003))（上游 object_refine.pieces）；
- PSNR/SSIM = metrics_appendix_d 全帧 RGB [0,1] 公式（与 Q34 loop 相同）；
- 阈值（N9）不改：final_mask_iou>=0.85、final_mean_local_difference<=0.02、ΔIoU>=0.05、
  PSNR/SSIM 不退化、accepted rounds>=2、逐轮三指标记录。
每轮：常驻 Blender worker 渲染候选 → 误差 → 自动改参数（几何: center/radius/height；
外观: material_rgb）→ 接受/拒绝 → 逐轮落盘 round_k.json/mask/rgb。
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


def _start_worker(cam: dict):
    proc = subprocess.Popen([BLENDER, "-b", "--factory-startup", "-P", WORKER],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, bufsize=1)
    proc.stdin.write(json.dumps({"cmd": "init", "camera": cam}) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError(f"blender worker init failed: {proc.stderr.read()[-1500:]}")
    r = json.loads(line)
    if not r.get("ok"):
        raise RuntimeError(f"blender worker init error: {r}")
    return proc


def _ask(proc, req: dict) -> dict:
    proc.stdin.write(json.dumps(req) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError(f"blender worker died: {proc.stderr.read()[-1500:]}")
    r = json.loads(line)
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--twin-meta", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--label", default="can")
    ap.add_argument("--max-rounds", type=int, default=10)
    ap.add_argument("--max-evals", type=int, default=400)
    ap.add_argument("--seed-scene-id", default="hope_scene_0000")
    ap.add_argument("--seed-capture-sha256", default="6d5403b3d15bb56afae8e71b3653e09dee3bf0ae2efe1801280b857a6b5196e1")
    a = ap.parse_args(argv)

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
    ref_rgb_path = session / "capture/rgb.png"
    ref_rgb = np.asarray(Image.open(ref_rgb_path).convert("RGB"), float) / 255.0
    if ref_rgb.shape[:2] != (H, W):
        ref_rgb = np.asarray(Image.fromarray((ref_rgb * 255).astype(np.uint8)).resize((W, H)), float) / 255.0
    material_rgb = ref_rgb[ref_mask].mean(axis=0).tolist() if ref_mask.any() else [0.5, 0.5, 0.5]

    twin = json.loads(Path(a.twin_meta).read_text(encoding="utf-8"))
    obj = twin["objects"][a.label]
    center0 = np.array(obj["center"], float)
    size0 = np.array(obj["size"], float)

    cam = {"R_wc": R_wc.tolist(), "o": o.tolist(), "K": K.tolist(), "W": W, "H": H}
    proc = _start_worker(cam)
    evals = 0

    def _load_mask(path: str):
        mimg = np.asarray(Image.open(path).convert("L"), float) / 255.0
        cand = mimg > 0.5
        if cand.shape != ref_mask.shape:
            cand = np.asarray(Image.fromarray((cand * 255).astype(np.uint8)).resize((W, H))) > 127
        return cand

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

    def render_mask(p: dict, tag: str, out_path: str | None = None) -> dict:
        nonlocal evals
        evals += 1
        path = out_path or str(workdir / f"{tag}_mask.png")
        _ask(proc, {"cmd": "render", "mode": "mask", "out": path,
                    "center": [float(v) for v in p["center"]], "radius": float(p["radius"]),
                    "height": float(p["height"])})
        return {**mask_metrics(_load_mask(path)), "mask_path": path}

    def render_rgb(p: dict, color: list[float], tag: str, out_path: str | None = None) -> dict:
        nonlocal evals
        evals += 1
        path = out_path or str(workdir / f"{tag}_rgb.png")
        _ask(proc, {"cmd": "render", "mode": "rgb", "out": path,
                    "center": [float(v) for v in p["center"]], "radius": float(p["radius"]),
                    "height": float(p["height"]), "material_rgb": [float(c) for c in color]})
        return {**rgb_metrics(_load_rgb(path)), "rgb_path": path}

    def full_round(p: dict, color: list[float], k: int) -> dict:
        """落盘 round_k_mask/rgb 并返回完整读数。"""
        nonlocal evals
        evals += 1
        mask_out = str(rdir / f"round_{k}_mask.png")
        rgb_out = str(rdir / f"round_{k}_rgb.png")
        _ask(proc, {"cmd": "render", "mode": "mask", "out": mask_out,
                    "center": [float(v) for v in p["center"]], "radius": float(p["radius"]),
                    "height": float(p["height"])})
        _ask(proc, {"cmd": "render", "mode": "rgb", "out": rgb_out,
                    "center": [float(v) for v in p["center"]], "radius": float(p["radius"]),
                    "height": float(p["height"]), "material_rgb": [float(c) for c in color]})
        mm = mask_metrics(_load_mask(mask_out))
        rm = rgb_metrics(_load_rgb(rgb_out))
        return {"params": {"center": [float(v) for v in p["center"]],
                           "radius": float(p["radius"]), "height": float(p["height"]),
                           "material_rgb": [float(c) for c in color]},
                **mm, **rm, "mask_path": mask_out, "rgb_path": rgb_out}

    p = {"center": center0.copy(), "radius": float(size0[:2].mean() / 2), "height": float(size0[2])}
    color = list(material_rgb)
    r0 = full_round(p, color, 0)
    r0_psnr, r0_ssim = r0["psnr_db"], r0["ssim"]
    rounds = [{**r0, "round": 0, "accepted": True, "trials": 0, "diff": "initial (Q34 twin_meta bbox)"}]
    best = {"p": {"center": p["center"].copy(), "radius": p["radius"], "height": p["height"]},
            "color": color[:],
            "mask": r0, "rgb": r0,
            "L": r0["local_difference"] + (1.0 - r0["mask_iou"])}
    accepted = 0
    k = 1
    geo_step = {"cx": 0.012, "cy": 0.012, "cz": 0.010, "radius": 0.008, "height": 0.010}
    scales = [0.5, 0.5, 0.25, 0.25, 0.12, 0.12, 0.06, 0.06, 0.03, 0.03]

    # ---- 几何阶段：每轮固定步长做 1 次全参数坐标扫描（±step 取优），有改善即接受为新轮 ----
    for ridx in range(len(scales)):
        if k > a.max_rounds - 2 or evals >= a.max_evals:  # 留 2 轮给外观阶段
            break
        sc = scales[ridx]
        changed_any = False
        trials = 0
        for key in ("cx", "cy", "cz", "radius", "height"):
            step = geo_step[key] * sc
            for sgn in (+1.0, -1.0):
                q = {"center": best["p"]["center"].copy(), "radius": best["p"]["radius"], "height": best["p"]["height"]}
                if key == "cx":
                    q["center"][0] += sgn * step
                elif key == "cy":
                    q["center"][1] += sgn * step
                elif key == "cz":
                    q["center"][2] += sgn * step
                elif key == "radius":
                    q["radius"] = max(0.005, q["radius"] + sgn * step)
                elif key == "height":
                    q["height"] = max(0.005, q["height"] + sgn * step)
                mm = render_mask(q, f"g{k}")
                trials += 1
                L = mm["local_difference"] + (1.0 - mm["mask_iou"])
                if L < best["L"] - 1e-5:
                    best.update({"p": q, "mask": mm, "L": L})
                    changed_any = True
                    break
        if changed_any:
            rk = full_round(best["p"], best["color"], k)
            best["rgb"] = rk
            rk.update({"round": k, "accepted": True, "trials": trials,
                       "diff": f"geometry coordinate sweep (step scale {sc})"})
            rounds.append(rk)
            accepted += 1
            k += 1
            if best["mask"]["local_difference"] <= 0.005 and best["mask"]["mask_iou"] >= 0.985:
                break
        else:
            # review B-26：被拒轮证据也持久化到 out_dir/loop_rounds（不引用临时 workdir）
            import shutil
            mk_out = str(rdir / f"round_{k}_mask.png")
            rgb_out = str(rdir / f"round_{k}_rgb.png")
            shutil.copy2(best["mask"]["mask_path"], mk_out)
            shutil.copy2(best["rgb"]["rgb_path"], rgb_out)
            rounds.append({**{**best["mask"], **{kk: best["rgb"][kk] for kk in ("psnr_db", "ssim", "rgb_mse")}},
                           "params": {"center": [float(v) for v in best["p"]["center"]],
                                      "radius": float(best["p"]["radius"]), "height": float(best["p"]["height"]),
                                      "material_rgb": [float(c) for c in best["color"]]},
                           "mask_path": mk_out, "rgb_path": rgb_out,
                           "round": k, "accepted": False, "trials": trials,
                           "diff": f"geometry sweep scale {sc}: no improvement (rejected)"})
            k += 1
            break

    # ---- 外观阶段：material_rgb 坐标搜索最小化整帧 MSE（PSNR 单调），约束 PSNR/SSIM >= round0 ----
    c = list(best["color"])
    cur_rgb = best["rgb"]
    for cs in (0.10, 0.05, 0.02):
        if k > a.max_rounds or evals >= a.max_evals:
            break
        trials = 0
        improved_c = False
        for ci in range(3):
            for sgn in (+1.0, -1.0):
                cand_c = list(c)
                cand_c[ci] = float(np.clip(cand_c[ci] + sgn * cs, 0.0, 1.0))
                mm = render_rgb(best["p"], cand_c, f"c{k}")
                trials += 1
                better = (mm["rgb_mse"] < cur_rgb["rgb_mse"] - 1e-9
                          and mm["psnr_db"] >= r0_psnr - 1e-9 and mm["ssim"] >= r0_ssim - 1e-9)
                if better:
                    c = cand_c
                    cur_rgb = mm
                    improved_c = True
                    break
        if improved_c:
            rk = full_round(best["p"], c, k)
            best["color"] = c[:]
            best["rgb"] = rk
            rk.update({"round": k, "accepted": True, "trials": trials,
                       "diff": f"material_rgb coordinate search step {cs}"})
            rounds.append(rk)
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
            "tools": ["blender_worker.py (EEVEE mask/RGB render)", "calibrated_scene_reconstruction.scene.objects.object_refine.pieces"],
            "protocol_source": "LOCK RP-04 locked_measurement_protocol",
        },
        "accepted_modification_rounds": accepted,
        "best_round": final["round"],
        "rounds": rounds,
        "checks": checks,
        "all_pass": all(checks.values()),
        "optimizer": {
            "kind": "function-free pattern search on Blender renders (persistent worker)",
            "geometry_objective": "local_difference(pieces,0.003) + (1 - mask_iou)",
            "appearance_objective": "min RGB MSE subject to PSNR,SSIM >= round0",
            "total_evals": evals,
            "thresholds_unchanged_from_q34": True,
        },
        "note": ("RP-04 闭环 v2：逐轮自动修改 center/radius/height 与 material_rgb；误差含 mask IoU/PSNR/SSIM；"
                 "local_difference 用上游 object_refine.pieces(...,0.003)；阈值与 Q34 N9 相同。"),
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
