#!/usr/bin/env python3
"""RSI-S2-R2b 对比-修正闭环 v2（RP-04 / FC-04）：细粒度自动参数优化 + 颜色参数优化。

对象：hope_scene_0000 重建会话中 SAM3 掩码实例 "can"（真实拍摄帧参考；与 Q34 同一对象与参考）。
每轮：Blender（常驻 worker）按参考相机渲染候选圆柱 mask/RGB → 误差（mask IoU、PSNR、SSIM，
local_difference 用上游 object_refine.pieces(..., 0.003) 口径）→ 自动修改参数（几何: center/radius/height；
外观: material_rgb）→ 接受/拒绝并留逐轮证据。阈值（N9）不改：final_mask_iou>=0.85、
final_mean_local_difference<=0.02、IoU 提升>=0.05、PSNR/SSIM 不退化、逐轮三指标记录。

自动优化（轮内多次候选评估；只记轮与 trial 计数，逐轮产物落盘）：
- 几何阶段：坐标模式搜索（每轮固定步长做一轮全参数扫描），loss = local_difference + (1 - mask_iou)；
- 外观阶段：material_rgb 坐标搜索，loss = MSE(RGB渲染, 参考)（PSNR 单调等价）+ SSIM 约束不退化；
- 接受准则：新参数使组合目标改善（几何: L 降；外观: MSE 降且 PSNR/SSIM 均 >= round0）。
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import tempfile
import time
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
        err = proc.stderr.read()[-1500:]
        raise RuntimeError(f"blender worker init failed: {err}")
    r = json.loads(line)
    if not r.get("ok"):
        raise RuntimeError(f"blender worker init error: {r}")
    return proc


def _ask(proc, req: dict) -> dict:
    proc.stdin.write(json.dumps(req) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        err = proc.stderr.read()[-1500:]
        raise RuntimeError(f"blender worker died: {err}")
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
    ap.add_argument("--max-rounds", type=int, default=8)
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
    ref_rgb = np.asarray(Image.open(session / "capture/rgb.png").convert("RGB"), float) / 255.0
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

    def render_eval(p: dict, color: list[float], k: int | None = None, tag: str = "t") -> dict:
        """渲染 mask + RGB 并计算三指标；k 非空时落盘 round_k_{mask,rgb}.png。"""
        nonlocal evals
        evals += 1
        if k is not None:
            mask_out = str(rdir / f"round_{k}_mask.png")
            rgb_out = str(rdir / f"round_{k}_rgb.png")
        else:
            mask_out = str(workdir / f"{tag}_mask.png")
            rgb_out = str(workdir / f"{tag}_rgb.png")
        _ask(proc, {"cmd": "render", "mode": "mask", "out": mask_out,
                    "center": [float(v) for v in p["center"]], "radius": float(p["radius"]),
                    "height": float(p["height"])})
        _ask(proc, {"cmd": "render", "mode": "rgb", "out": rgb_out,
                    "center": [float(v) for v in p["center"]], "radius": float(p["radius"]),
                    "height": float(p["height"]), "material_rgb": [float(c) for c in color]})
        mimg = np.asarray(Image.open(mask_out).convert("L"), float) / 255.0
        cand = mimg > 0.5
        if cand.shape != ref_mask.shape:
            cand = np.asarray(Image.fromarray((cand * 255).astype(np.uint8)).resize((W, H))) > 127
        inter = int((ref_mask & cand).sum())
        union = int((ref_mask | cand).sum())
        iou = float(inter / union) if union else 0.0
        local = float(sum(pc[0] for pc in pieces(ref_mask, cand, 0.003)))
        rimg = np.asarray(Image.open(rgb_out).convert("RGB"), float) / 255.0
        if rimg.shape[:2] != (H, W):
            rimg = np.asarray(Image.fromarray((rimg * 255).astype(np.uint8)).resize((W, H)), float) / 255.0
        ps = float(M_psnr(rimg, ref_rgb))
        if not math.isfinite(ps):
            ps = 99.0
        ss = float(M_ssim(rimg, ref_rgb))
        mse = float(np.mean((rimg - ref_rgb) ** 2))
        return {"params": {"center": [float(v) for v in p["center"]],
                           "radius": float(p["radius"]), "height": float(p["height"]),
                           "material_rgb": [float(c) for c in color]},
                "mask_iou": iou, "local_difference": local, "psnr_db": ps, "ssim": ss,
                "rgb_mse": mse, "mask_path": mask_out, "rgb_path": rgb_out,
                "candidate_area_px": int(cand.sum()), "reference_area_px": int(ref_mask.sum())}

    p = {"center": center0.copy(), "radius": float(size0[:2].mean() / 2), "height": float(size0[2])}
    color = list(material_rgb)
    r0 = render_eval(p, color, k=0)
    rounds = [{**r0, "round": 0, "accepted": True, "trials": 0, "diff": "initial (Q34 twin_meta bbox)"}]
    best = {"p": {"center": p["center"].copy(), "radius": p["radius"], "height": p["height"]},
            "color": color[:], "m": r0, "L": r0["local_difference"] + (1.0 - r0["mask_iou"])}
    r0_psnr, r0_ssim = r0["psnr_db"], r0["ssim"]
    accepted = 0
    k = 1
    geo_done = False
    # 步长表（每轮一个步长做一次全参数坐标扫描；步长逐轮减半）
    scales = [1.0, 1.0, 0.5, 0.5, 0.25, 0.25, 0.12, 0.12]
    geo_step = {"cx": 0.010, "cy": 0.010, "cz": 0.008, "radius": 0.006, "height": 0.010}
    # 先发现掩码边界（用相对尺度）
    while not geo_done and k <= a.max_rounds and evals < a.max_evals:
        sc = scales[min(k - 1, len(scales) - 1)]
        cur = {"center": best["p"]["center"].copy(), "radius": best["p"]["radius"], "height": best["p"]["height"]}
        cur_m = best["m"]
        trials = 0
        for _sweep in range(2):
            improved = False
            for key in ("cx", "cy", "cz", "radius", "height"):
                step = geo_step[key] * sc
                for sgn in (+1.0, -1.0):
                    q = {"center": cur["center"].copy(), "radius": cur["radius"], "height": cur["height"]}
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
                    m = render_eval(q, best["color"], tag=f"g{k}")
                    trials += 1
                    L = m["local_difference"] + (1.0 - m["mask_iou"])
                    if L < best["L"] - 1e-4:
                        best.update({"p": q, "m": m, "L": L})
                        cur, cur_m = q, m
                        improved = True
                        break
            if not improved:
                break
        if cur_m is not best["m"]:
            # 本轮有改善：落盘当前最优参数为 accepted round（用已渲染的最优文件重存为 round_k）
            is_new = best["m"]["mask_path"] != r0["mask_path"] and best["p"] != rounds[-1]["params"]
            if is_new and best["p"] != (rounds[-1].get("_p") if isinstance(rounds[-1].get("_p"), dict) else None):
                pass
        # 比较轮起点（rounds[-1] 的参数）与 best：若 best 变化则接受为新轮
        prev_params = rounds[-1]["params"]
        cur_best = best["m"]
        changed = (abs(cur_best["params"]["center"][0] - prev_params["center"][0]) +
                   abs(cur_best["params"]["center"][1] - prev_params["center"][1]) +
                   abs(cur_best["params"]["center"][2] - prev_params["center"][2]) +
                   abs(cur_best["params"]["radius"] - prev_params["radius"]) +
                   abs(cur_best["params"]["height"] - prev_params["height"])) > 1e-6
        if changed:
            rk = {**cur_best, "round": k, "accepted": True, "trials": trials,
                  "diff": f"geometry pattern-search sweep (scale {sc})"}
            # 重新用 round_k 路径渲染一次落盘（与 best 参数完全相同）
            rk = render_eval(best["p"], best["color"], k=k)
            rk.update({"round": k, "accepted": True, "trials": trials,
                       "diff": f"geometry pattern-search sweep (scale {sc})"})
            rounds.append(rk)
            accepted += 1
            k += 1
        else:
            rounds.append({**cur_best, "round": k, "accepted": False, "trials": trials,
                           "diff": f"geometry sweep scale {sc}: no improvement (rejected)"})
            k += 1
            geo_done = True
        # 收敛判据：L 足够低或步长已到最小且无改善 → 转外观阶段
        if best["m"]["local_difference"] <= 0.005 and best["m"]["mask_iou"] >= 0.985:
            geo_done = True
        if len(rounds) >= a.max_rounds:
            geo_done = True

    # ---- 外观（material_rgb）优化：PSNR/SSIM 不退化 ----
    # 目标：最小化整帧 MSE（PSNR 单调）；只接受 PSNR 与 SSIM 均 >= round0 的改善。
    c = list(best["color"])
    cur_m = best["m"]
    color_steps = [0.10, 0.05, 0.02]
    for cs in color_steps:
        if k > a.max_rounds or evals >= a.max_evals:
            break
        trials = 0
        improved_c = False
        for _sweep in range(2):
            for ci in range(3):
                for sgn in (+1.0, -1.0):
                    cand_c = list(c)
                    cand_c[ci] = float(np.clip(cand_c[ci] + sgn * cs, 0.0, 1.0))
                    m = render_eval(best["p"], cand_c, tag=f"c{k}")
                    trials += 1
                    better = (m["rgb_mse"] < cur_m["rgb_mse"] - 1e-9
                              and m["psnr_db"] >= r0_psnr - 1e-9 and m["ssim"] >= r0_ssim - 1e-9)
                    if better:
                        c = cand_c
                        cur_m = m
                        improved_c = True
                        break
            if not improved_c:
                break
        if improved_c:
            rk = render_eval(best["p"], c, k=k)
            rk.update({"round": k, "accepted": True, "trials": trials,
                       "diff": f"material_rgb coordinate search step {cs}"})
            rounds.append(rk)
            best["color"] = c[:]
            best["m"] = rk
            accepted += 1
            k += 1
        else:
            break

    _stop(proc)

    # final = 最后一个 accepted round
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
    for r in rounds:
        r.pop("_p", None)
    doc = {
        "schema": "simpraxis.s2r2b.loop_rounds.v1",
        "scene_id": a.seed_scene_id,
        "dataset": "HOPE-Video",
        "source_capture_sha256": a.seed_capture_sha256,
        "label": a.label,
        "instance_id": idx,
        "reference_mask_area_px": int(ref_mask.sum()),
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
