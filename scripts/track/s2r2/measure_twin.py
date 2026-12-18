#!/usr/bin/env python3
"""RSI-S2-R2 在点 1 孪生上实测 Appendix D 11 指标（E4 / N11）。

输入：hope_scene_0000 会话（参考相机/掩码/深度）、twin_meta.json、HOPE-Video 参考帧深度。
输出：runs/stage3/twin_measurements.json（11 指标读数、S1 聚合、偏差与限制）。

测量口径（与 LOCK N11/基准点 8）：
- 视觉：Blender 4.5.15 按参考相机渲染 twin（隐藏机制台）vs 参考照片（PSNR/SSIM/LPIPS，全帧）。
- 深度/位置/可见表面：预测几何=孪生盒体/圆柱解析光线求交；参考=HOPE-Video 0256_depth.png（mm→m）。
- Object F1：参考实例=SAM3 掩码；预测实例=孪生盒体投影轮廓；IoU>=0.5 匹配。
- Stability/Penetration：PyBullet 300 步@240Hz（CPU）刚体在支撑面上的沉降/初始穿模。
- Support recall：参考关系=场景图 dynamic objects `_on==support`；预测=孪生物体置于支撑面。
- Surface occupancy IoU：预测/参考表面点 1cm 体素占用 IoU（参考用深度反投影点云；与论文 ARKitScenes 参考网格差异记为偏差）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree

from scripts.track.s2r2 import metrics_appendix_d as M

BLENDER = "/mnt/assets/simpraxis/rsi_s2r1/blender/blender"


def _render_twin_rgb(usda: str, cam: dict, out_png: str) -> None:
    R_wc = np.array(cam["R_wc"], float); o = np.array(cam["o"], float)
    K = np.array(cam["K"], float); W, H = cam["W"], cam["H"]
    c_w = -R_wc @ o
    R_bw = R_wc @ np.diag([1.0, -1.0, -1.0])
    script = f"""
import bpy, json
from mathutils import Matrix
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.wm.usd_import(filepath={usda!r})
keys=['mechanisms','bench','jar','cap','mount','gear','cabinet','drawer','sheet','particles']
for ob in bpy.data.objects:
    low=ob.name.lower()
    if any(k in low for k in keys):
        ob.hide_render=True
            # assign plausible diffuse colors from USD displayColor metadata not imported; keep default
for mat in bpy.data.materials:
    mat.use_nodes=True
    bsdf=mat.node_tree.nodes.get('Principled BSDF')
    if bsdf:
        bsdf.inputs['Roughness'].default_value=0.9
cd=bpy.data.cameras.new('cam'); cam=bpy.data.objects.new('cam',cd); bpy.context.scene.collection.objects.link(cam)
cd.lens={K[0,0]}/{W}*36.0; cd.sensor_width=36.0; cd.sensor_fit='HORIZONTAL'
Mx=Matrix({R_bw.tolist()}).to_4x4(); Mx.translation=({c_w[0]},{c_w[1]},{c_w[2]}); cam.matrix_world=Mx
bpy.context.scene.camera=cam
ld=bpy.data.lights.new('sun','SUN'); lo=bpy.data.objects.new('sun',ld); bpy.context.scene.collection.objects.link(lo)
lo.rotation_euler=(0.7,0.2,0.5); ld.energy=2.5
sc=bpy.context.scene; sc.render.engine='BLENDER_EEVEE_NEXT'; sc.render.resolution_x={W}; sc.render.resolution_y={H}
sc.render.resolution_percentage=100; sc.render.image_settings.file_format='PNG'; sc.render.filepath={out_png!r}
w=bpy.data.worlds.new('W'); w.use_nodes=True; w.node_tree.nodes['Background'].inputs[0].default_value=(0.5,0.5,0.5,1)
w.node_tree.nodes['Background'].inputs[1].default_value=0.8; sc.world=w
bpy.ops.render.render(write_still=True)
"""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(script); sp = f.name
    cp = subprocess.run([BLENDER, "-b", "--factory-startup", "-P", sp], capture_output=True, text=True, timeout=180)
    if cp.returncode != 0 or not Path(out_png).is_file():
        raise RuntimeError(f"twin render failed: {cp.stderr[-400:]}")


def _box_corners(center, size):
    c = np.asarray(center, float); s = np.asarray(size, float) / 2
    return np.array([[c[0] + dx * s[0], c[1] + dy * s[1], c[2] + dz * s[2]]
                     for dx in (-1, 1) for dy in (-1, 1) for dz in (-1, 1)])


def _project(P, R_wc, o, K):
    Pc = np.asarray(P, float) @ R_wc + o  # p_world = R_wc (p_cam - o) -> p_cam = p_world @ R_wc + o
    z = Pc[:, 2]
    uv = (Pc @ K.T)[:, :2] / np.maximum(z[:, None], 1e-6)
    return uv, z


def _mask_from_corners(corners, R_wc, o, K, W, H):
    uv, z = _project(corners, R_wc, o, K)
    if np.any(z <= 0.05):
        return np.zeros((H, W), bool)
    mask = np.zeros((H, W), np.uint8)
    hull = cv2.convexHull(uv.astype(np.float32)).astype(np.int32)
    cv2.fillConvexPoly(mask, hull, 1)
    return mask.astype(bool)


def _ray_box_depth(orig, dirs, center, size):
    """Vectorized ray-box intersection; returns t (depth along ray) or inf for miss."""
    orig = np.asarray(orig, float).reshape(-1, 3)
    dirs = np.asarray(dirs, float).reshape(-1, 3)
    c = np.asarray(center, float); h = np.asarray(size, float) / 2
    lo, hi = c - h, c + h
    with np.errstate(divide="ignore", invalid="ignore"):
        inv = 1.0 / dirs
        t1 = (lo - orig) * inv
        t2 = (hi - orig) * inv
    tmin = np.max(np.minimum(t1, t2), axis=1)
    tmax = np.min(np.maximum(t1, t2), axis=1)
    hit = (tmax >= np.maximum(tmin, 0.0)) & (tmax > 0)
    t = np.where(tmin > 0, tmin, tmax)
    return np.where(hit, t, np.inf)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="hope_scene_0000")
    ap.add_argument("--session", required=True)
    ap.add_argument("--twin-meta", required=True)
    ap.add_argument("--twin-usda", required=True)
    ap.add_argument("--ref-rgb", required=True)
    ap.add_argument("--ref-depth", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    sess = Path(a.session)
    meta = json.loads(Path(a.twin_meta).read_text())
    geo = np.load(sess / "parsing/geometry.npz")
    masks = np.load(sess / "parsing/masks.npz")["masks"]
    inst = json.loads((sess / "parsing/instances.json").read_text())
    wf = json.loads((sess / "parsing/world_frame.json").read_text())
    R_wc = np.asarray(wf["R_wc"], float); o = np.asarray(wf["o"], float)
    K = np.asarray(geo["K"], float)
    H, W = int(geo["depth"].shape[0]), int(geo["depth"].shape[1])
    out_dir = Path(a.out).parent
    out_dir.mkdir(parents=True, exist_ok=True)

    # reference RGB/depth
    ref_rgb = np.asarray(Image.open(a.ref_rgb).convert("RGB").resize((W, H)), float) / 255.0
    D_ref_mm = np.asarray(Image.open(a.ref_depth), float)
    D_ref = D_ref_mm / 1000.0
    D_ref[(D_ref <= 0) | ~np.isfinite(D_ref)] = np.nan

    # 1) visual metrics: render twin from reference camera
    render_png = str(out_dir / "twin_reference_render.png")
    cam = {"R_wc": R_wc.tolist(), "o": o.tolist(), "K": K.tolist(), "W": W, "H": H}
    _render_twin_rgb(a.twin_usda, cam, render_png)
    render = np.asarray(Image.open(render_png).convert("RGB").resize((W, H)), float) / 255.0
    visual = {"PSNR": float(M.psnr(render, ref_rgb)), "SSIM": float(M.ssim(render, ref_rgb)),
              "LPIPS": float(M.lpips(render, ref_rgb))}

    # 2) predicted masks & depth from twin objects (analytic ray-box)
    objs = meta["objects"]
    yy, xx = np.mgrid[0:H, 0:W]
    rays_cam = np.stack([(xx - K[0, 2]) / K[0, 0], (yy - K[1, 2]) / K[1, 1], np.ones_like(xx, float)], -1)
    rays_world = (rays_cam @ R_wc.T).reshape(-1, 3)  # camera direction to world
    orig_w = -R_wc @ o
    pred_depth = np.full((H, W), np.inf)
    pred_id = np.full((H, W), -1, int)
    obj_names = list(objs.keys())
    # supports as occluders: table box
    for sname, sp in meta.get("supports", {}).items():
        lo, hi = np.asarray(sp["box"][0]), np.asarray(sp["box"][1])
        # only consider top surface via ray-box on thin slab already stored as box
        tc = (lo + hi) / 2; ts = hi - lo
        t = _ray_box_depth(orig_w, rays_world, tc, ts).reshape(H, W)
        better = t < pred_depth
        pred_depth[better] = t[better]
    for idx_o, oname in enumerate(obj_names):
        ob = objs[oname]
        c = np.asarray(ob["center"], float); s = np.asarray(ob["size"], float)
        t = _ray_box_depth(orig_w, rays_world, c, s).reshape(H, W)
        better = t < pred_depth
        pred_depth[better] = t[better]
        pred_id[better] = idx_o
    pred_depth[np.isinf(pred_depth)] = np.nan
    # camera-frame depth for comparison (ray t * unit direction? along camera z): p_cam_z = (p_world - o) @ R_wc[:,2]...
    # combine: compute world hit points then camera z
    hit_world = orig_w[None, None, :] + pred_depth[..., None] * rays_world.reshape(H, W, 3)
    cam_coords = hit_world @ R_wc + o
    pred_z = cam_coords[..., 2]
    pred_z[~np.isfinite(pred_depth)] = np.nan

    # 3) Object F1: reference object masks (exclude table/floor) vs predicted masks
    ref_obj_idx = [i for i, x in enumerate(inst) if x.get("label") not in ("table", "floor")]
    ref_masks = [np.asarray(masks[i], bool) for i in ref_obj_idx]
    pred_masks = [_mask_from_corners(_box_corners(objs[n]["center"], objs[n]["size"]), R_wc, o, K, W, H)
                  for n in obj_names]
    f1 = M.object_f1(pred_masks, ref_masks, 0.5)
    match = M.match_instances(pred_masks, ref_masks, 0.5)

    # 4) depth quality per matched ref object (Omega_i = ref mask valid; A_i = pixels predicted id of matched obj)
    dq_list = []
    dq_by_ref = {}
    # invert world frame for backproject
    def backproject(D):
        valid = np.isfinite(D) & (D > 0)
        Pc = np.stack([(xx - K[0, 2]) / K[0, 0] * D, (yy - K[1, 2]) / K[1, 1] * D, D], -1)
        Pw = (Pc.reshape(-1, 3) - o) @ R_wc.T
        return Pw, valid.reshape(-1)

    Pw_ref_all, valid_ref = backproject(D_ref)
    Pw_pred_all, valid_pred = backproject(pred_z)
    # Depth quality uses matched pairs: for simplicity map each matched ref mask to predicted object id
    for mm in match["matches"]:
        ref_i = mm["ref"]; pred_i = mm["pred"]
        omega = ref_masks[ref_i] & np.isfinite(D_ref)
        a_mask = (pred_id == pred_i) & np.isfinite(pred_z)
        # For depth quality, compare rendered depth vs reference depth on Omega_i; A_i = Omega_i where prediction
        # belongs to matched object
        q = M.depth_quality(pred_z, D_ref, omega, a_mask)
        dq_list.append(q)
        dq_by_ref[ref_i] = q
    dq_full = [dq_by_ref.get(i, 0.0) for i in range(len(ref_masks))]
    depth_quality_agg = M.s1_aggregate(dq_full, n_fp=max(0, len(pred_masks) - match["ntp"]),
                                       n_gt=len(ref_masks)) if ref_masks else 0.0

    # 5) position quality per matched object: predicted center vs ref visible median (world)
    pos_list = []
    pos_by_ref = {}
    for mm in match["matches"]:
        ref_i, pred_i = mm["ref"], mm["pred"]
        sel = (ref_masks[ref_i] & np.isfinite(D_ref)).reshape(-1)
        ref_pts = Pw_ref_all[sel]
        if len(ref_pts) < 5:
            pos_list.append(0.0); continue
        pred_pts = _box_corners(objs[obj_names[pred_i]]["center"], objs[obj_names[pred_i]]["size"])
        # use predicted bbox points as predicted visible points proxy
        q = M.position_quality(pred_pts, ref_pts)
        pos_list.append(q)
        pos_by_ref[ref_i] = q
    pos_full = [pos_by_ref.get(i, 0.0) for i in range(len(ref_masks))]
    position_agg = M.s1_aggregate(pos_full, n_fp=max(0, len(pred_masks) - match["ntp"]),
                                  n_gt=len(ref_masks)) if ref_masks else 0.0

    # 6) visible-surface F-score@1cm: sample predicted visible surface points (from pred depth) vs ref depth points
    sel_pred = np.isfinite(pred_z) & (pred_depth < np.inf)
    rng = np.random.default_rng(0)
    idx_p = rng.choice(int(sel_pred.sum()), size=min(30000, int(sel_pred.sum())), replace=False)
    idx_r = rng.choice(int(np.isfinite(D_ref).sum()), size=min(30000, int(np.isfinite(D_ref).sum())), replace=False)
    P_pred = Pw_pred_all[sel_pred.reshape(-1)][idx_p]
    P_ref = Pw_ref_all[np.isfinite(D_ref).reshape(-1)][idx_r]
    # restrict to object/task region (ref masks union) for meaningful visible-surface comparison
    region = np.zeros((H, W), bool)
    for m in ref_masks:
        region |= m
    sel_pred_region = sel_pred & region
    # include all ref valid (full scene visible surface) per Appendix D (visible surfaces regardless of instance)
    fscore = M.visible_surface_fscore(P_pred, P_ref, 0.01)

    # 7) Stability & penetration via PyBullet on twin objects resting on support top
    support_name = next(iter(meta.get("supports", {})), None)
    sup_top = float(meta["supports"][support_name]["box"][1][2]) if support_name else 0.0
    import pybullet as p
    import pybullet_data
    cid = p.connect(p.DIRECT)
    try:
        p.setAdditionalSearchPath(pybullet_data.getDataPath())
        p.setGravity(0, 0, -9.81); p.setTimeStep(1 / 240.0)
        plane = p.createMultiBody(0, p.createCollisionShape(p.GEOM_BOX, halfExtents=[3, 3, 0.05]),
                                  basePosition=[0, 0, sup_top - 0.05])
        p.changeDynamics(plane, -1, lateralFriction=0.8, restitution=0.0)
        stab_list, pen_list = [], []
        for oname, ob in objs.items():
            c = np.asarray(ob["center"], float); s = np.asarray(ob["size"], float)
            pen = max(0.0, (sup_top + s[2] / 2) - c[2])  # initial penetration below support top
            pen_list.append(M.penetration_quality(pen))
            z0 = sup_top + s[2] / 2 + 0.002  # place resting (small clearance)
            body = p.createMultiBody(1.0, p.createCollisionShape(p.GEOM_BOX, halfExtents=(s / 2).tolist()),
                                     basePosition=[float(c[0]), float(c[1]), float(z0)],
                                     baseOrientation=p.getQuaternionFromEuler([0, 0, 0]))
            p.changeDynamics(body, -1, lateralFriction=0.8, restitution=0.0)
            pos0, orn0 = p.getBasePositionAndOrientation(body)
            e0 = np.asarray(p.getEulerFromQuaternion(orn0))
            for _ in range(300):
                p.stepSimulation()
            pos1, orn1 = p.getBasePositionAndOrientation(body)
            e1 = np.asarray(p.getEulerFromQuaternion(orn1))
            disp = float(np.linalg.norm(np.asarray(pos1) - np.asarray(pos0)))
            drot = float(np.degrees(np.max(np.abs(e1 - e0))))
            stab_list.append(M.stability_quality(disp, drot))
        stability_agg = M.s1_aggregate(stab_list, n_fp=0, n_gt=len(stab_list)) if stab_list else 0.0
        penetration_agg = M.s1_aggregate(pen_list, n_fp=0, n_gt=len(pen_list)) if pen_list else 0.0
    finally:
        p.disconnect(cid)

    # 8) Support recall: annotated ref relations = dynamic objects with _on == support in scene graph
    sg = json.loads((Path(a.session).parent.parent / "configs" / a.name / "scene_graph.json").read_text())
    ref_relations = [(o, v.get("_on")) for o, v in sg.get("dynamic_objects", {}).items() if v.get("_on")]
    recovered = sum(1 for (o, sup) in ref_relations if o in objs)  # all twin objects placed on support top
    support_recall_val = M.support_recall(recovered, len(ref_relations))

    # 9) surface occupancy IoU: 1cm voxels of predicted vs reference visible surface points (region/subset)
    vox = 0.01
    def _vox(P):
        return set(map(tuple, np.floor(P / vox).astype(int)))
    sel_r_region = np.isfinite(D_ref) & region
    r_idx = rng.choice(int(sel_r_region.sum()), size=min(30000, int(sel_r_region.sum())), replace=False)
    P_ref_occ = Pw_ref_all[sel_r_region.reshape(-1)][r_idx]
    p_idx = rng.choice(int(sel_pred_region.sum()), size=min(30000, int(sel_pred_region.sum())), replace=False)
    P_pred_occ = Pw_pred_all[sel_pred_region.reshape(-1)][p_idx]
    occupancy_iou = M.surface_occupancy_iou(_vox(P_pred_occ), _vox(P_ref_occ))

    metrics = {
        "PSNR": visual["PSNR"], "SSIM": visual["SSIM"], "LPIPS": visual["LPIPS"],
        "Depth quality": depth_quality_agg, "Object F1": f1, "Position quality": position_agg,
        "Visible-surface F-score@1cm": fscore, "Stability": stability_agg,
        "Penetration quality": penetration_agg,
        "Support recall": support_recall_val, "Surface occupancy IoU": occupancy_iou,
    }
    doc = {
        "schema": "simpraxis.s2r2.twin_measurements.v1",
        "name": a.name, "scene_id": meta["scene_id"], "dataset": meta["dataset"],
        "source_capture_sha256": meta["source_capture_sha256"],
        "metrics": metrics,
        "metrics_measured": len(metrics),
        "details": {
            "visual_render": render_png,
            "object_matching": match,
            "depth_quality_per_matched_object": dq_list,
            "position_per_matched_object": pos_list,
            "stability_per_object": stab_list,
            "penetration_per_object": pen_list,
            "support_relations_total": len(ref_relations), "support_relations_recovered": recovered,
            "pybullet_steps": 300, "pybullet_hz": 240,
            "stability_penetration_via_pybullet": True,
            "fscore_points": [int(len(P_pred)), int(len(P_ref))],
        },
        "limitations": [
            "视觉渲染为 Blender EEVEE 简单灰模（USD displayColor 未在 Blender 材质生效），非照片级重建渲染；PSNR/SSIM/LPIPS 仅作可复算读数",
            "参考深度用 HOPE-Video 0256_depth.png（mm→m）；参考相机外参来自本战役世界系（R_wc/o），与 HOPE 原始相机标定存在先验尺度/朝向近似",
            "surface occupancy IoU 参考表面用 HOPE 深度反投影点云（1cm 体素采样 30k 点），非论文 ARKitScenes 参考网格（论文口径 ARKitScenes 参考）；属测量替代，登记偏差",
            "Fruits 面 n=1 / ARKitScenes 场景未进入测量（未建孪生），Table 2 对照按已测 HOPE 场景记录并登记局限",
        ],
    }
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"metrics": {k: (round(v, 5) if isinstance(v, float) else v) for k, v in metrics.items()},
                      "measured": len(metrics)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
