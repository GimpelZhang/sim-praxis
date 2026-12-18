#!/usr/bin/env python3
"""RP-01a / FC-01：hope_scene_0001 无可见地面时的世界系推导（数据集相机外参重力方向 + 重建桌面平面融合 + 桌面高度先验）。

背景：Q34 中 hope_scene_0001 的 floor 掩码∩MoGe 有效深度=0 → graph.floor_plane LinAlgError。
修复（设计裁决 3b 允许使用数据集自带传感器信息）：
1) 读 HOPE-Video scene_0001 逐帧 json 的相机外参 E（world→cam）：世界 +z（up）在相机系 = E[:3,:3] 第 3 列（gravity 证据）；
2) 在 MoGe 重建会话的 `table` 实例点云上拟合主平面法向（与数据集 up 夹角核对，须 <=15°）；
3) 以该法向为上方向（z up），x = 相机右向在水平面投影；世界原点置于相机正下方虚拟地面（z=0）；
   由于地面不可见，将观测桌面平面置于标准桌高先验 0.75 m（登记偏差）；
4) 写 parsing/world_frame.json（与上游 floor_frame 同格式），使 graph.build 跳过 floor_frame 继续 autograph。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np


def _sha(p):
    p = Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def fit_plane(P: np.ndarray, thr: float = 0.03, iters: int = 2) -> tuple[np.ndarray, np.ndarray]:
    """与上游 plane_robust 同构：协方差最小特征向量 + 邻域重拟合。"""
    P = np.asarray(P, float)
    for _ in range(iters):
        c = P.mean(0)
        _, V = np.linalg.eigh(np.cov((P - c).T))
        n = V[:, 0]
        near = np.abs((P - c) @ n) < thr
        P = P[near] if near.sum() > 500 else P
    return n / np.linalg.norm(n), P.mean(0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--dataset-scene-dir", required=True)
    ap.add_argument("--photo-frame", type=int, default=12)
    ap.add_argument("--table-prior-m", type=float, default=0.75)
    ap.add_argument("--out-derivation", required=True)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)

    session = Path(a.session)
    ds = Path(a.dataset_scene_dir)
    fj = ds / f"{a.photo_frame:04d}.json"
    d = json.loads(fj.read_text(encoding="utf-8"))
    E = np.asarray(d["camera"]["extrinsics"], float)
    R_wc_data = E[:3, :3].T  # world->cam E => cam->world rotation = R^T
    up_data = E[:3, :3][:, 2].copy()  # world +z in camera coords
    up_data = up_data / np.linalg.norm(up_data)

    geo = np.load(session / "parsing/geometry.npz")
    masks = np.load(session / "parsing/masks.npz")["masks"]
    inst = json.loads((session / "parsing/instances.json").read_text(encoding="utf-8"))
    labels = [i.get("label") for i in inst]
    tid = labels.index("table")
    valid = np.asarray(geo["mask"], bool)
    m = np.asarray(masks[tid], bool) & valid
    import cv2
    m = cv2.erode(m.astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool)
    P = np.asarray(geo["points"], float)[m]
    P = P[np.isfinite(P).all(axis=1)]
    n_plane, c_plane = fit_plane(P)
    # orient normal toward camera (camera at origin): n · (0 - centroid) > 0
    if n_plane @ (-c_plane) < 0:
        n_plane = -n_plane
    angle = float(np.degrees(np.arccos(np.clip(abs(float(n_plane @ up_data)), -1, 1))))
    # 融合：若一致（<=15°），采用 MoGe 桌面平面法向为上方向（与重建点云自洽），否则以数据集 up 为准并告警
    up_cam = n_plane if angle <= 15.0 else up_data
    used = "moge_table_plane" if angle <= 15.0 else "dataset_extrinsics_up"
    x_cam = np.array([1.0, 0.0, 0.0])
    x_w = x_cam - (x_cam @ up_cam) * up_cam
    x_w = x_w / np.linalg.norm(x_w)
    y_w = np.cross(up_cam, x_w)
    R_wc = np.stack([x_w, y_w, up_cam])  # rows = world axes in camera coords
    h_table = float(-np.median(P @ up_cam))  # camera above table plane along up (positive)
    cam_h = h_table + a.table_prior_m
    o = -cam_h * up_cam  # 点 o 映射到世界原点（虚拟地面 z=0，位于相机正下方）
    T = np.eye(4)
    T[:3, :3] = R_wc
    T[:3, 3] = -R_wc @ o
    frame = {
        "R_wc": R_wc.tolist(),
        "o": o.tolist(),
        "T_world_cam_cv": T.tolist(),
        "camera_height_m": float(cam_h),
        "room_yaw_deg": 0.0,
    }
    deriv = {
        "schema": "simpraxis.s2r2b.world_frame_derivation.v1",
        "scene_id": "hope_scene_0001",
        "method": "RP-01a dataset extrinsics up ∩ MoGe table-plane fit + table height prior",
        "photo_frame": a.photo_frame,
        "dataset_json": str(fj),
        "dataset_json_sha256": _sha(fj),
        "dataset_up_cam": up_data.tolist(),
        "moge_table_plane_normal_cam": n_plane.tolist(),
        "moge_table_plane_centroid_cam": c_plane.tolist(),
        "angle_between_dataset_up_and_moge_plane_deg": angle,
        "up_used": used,
        "table_points_used": int(len(P)),
        "camera_above_table_m": h_table,
        "table_height_prior_m": a.table_prior_m,
        "camera_height_m": cam_h,
        "note": ("地面在全部帧不可见（Q34 floor 掩码∩有效深度=0）；以数据集相机外参的重力方向与 MoGe 桌面平面法向交叉验证，"
                 "虚拟地面置于观测桌面下方 table_prior_m（标准桌高先验 0.75m，登记偏差），z=0 为虚拟地面、z up。"),
    }
    od = Path(a.out_derivation)
    od.parent.mkdir(parents=True, exist_ok=True)
    od.write_text(json.dumps({**deriv, "world_frame": frame}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if a.apply:
        (session / "parsing/world_frame.json").write_text(json.dumps(frame, ensure_ascii=False, indent=1) + "\n",
                                                          encoding="utf-8")
    print(json.dumps({"angle_deg": angle, "up_used": used, "camera_above_table_m": h_table,
                      "camera_height_m": cam_h, "applied": a.apply,
                      "world_frame_sha256": _sha(session / "parsing/world_frame.json") if a.apply else None},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
