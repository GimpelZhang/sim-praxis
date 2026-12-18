#!/usr/bin/env python3
"""RP-01b / FC-01：arkit_40777079 支撑 slab 识别修复（几何水平面检测 + 数据集 3D 标注/网格校准）。

Q34：autograph 只给出 role=cabinet 的 cabinet_1、task={} → 无 support_top、无任务对象。
修复（reviewed scene graph 是上游正常审核接口；设计裁决 3b 允许数据集自带 3D 标注作校准证据）：
1) 从会话 geometry/masks/instances/world_frame 取 cabinet 实例世界点，找顶部水平面（最高带内 z 直方图峰）；
2) 在顶面点集上取 1–99 百分位包围盒（约 0.04m 厚 slab），写 role=support_top 的 cabinet_top_1（faces.top=cabinet ids）；
3) chair 实例（id 5）写 static_objects（twin 重建/回放的静态对象）；保留原 cabinet_1（role=cabinet）；
4) task.support=cabinet_top_1；写 configs/<name>/scene_graph.json，并把推导证据与 3dod_annotation 标签统计写入
   runs/stage1/<scene>/scene_graph_review.json。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True)
    ap.add_argument("--config-dir", required=True)
    ap.add_argument("--annotation", default="")
    ap.add_argument("--out-review", required=True)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    s = Path(a.session)
    cfg = Path(a.config_dir)
    geo = np.load(s / "parsing/geometry.npz")
    masks = np.load(s / "parsing/masks.npz")["masks"]
    inst = json.loads((s / "parsing/instances.json").read_text(encoding="utf-8"))
    wf = json.loads((s / "parsing/world_frame.json").read_text(encoding="utf-8"))
    R_wc, o = np.asarray(wf["R_wc"], float), np.asarray(wf["o"], float)
    sg = json.loads((cfg / "scene_graph.auto.json").read_text(encoding="utf-8"))
    valid = np.asarray(geo["mask"], bool)

    def world(i):
        m = np.asarray(masks[i], bool) & valid
        P = np.asarray(geo["points"], float)[m]
        P = P[np.isfinite(P).all(axis=1)]
        return (P - o) @ R_wc.T if len(P) else np.zeros((0, 3))

    cab_ids = [i for i, it in enumerate(inst) if "cabinet" in str(it.get("label", "")).lower()]
    chair_ids = [i for i, it in enumerate(inst) if "chair" in str(it.get("label", "")).lower()]
    Pc = np.concatenate([world(i) for i in cab_ids], axis=0) if cab_ids else np.zeros((0, 3))
    if len(Pc) < 200:
        print(json.dumps({"ok": False, "error": "not enough cabinet points", "n": int(len(Pc))}, ensure_ascii=False))
        return 1
    z_max = float(np.percentile(Pc[:, 2], 99.5))
    # top surface: z histogram mode within 0.15 m below z_max
    zlo = z_max - 0.15
    hist, edges = np.histogram(Pc[Pc[:, 2] >= zlo, 2], bins=np.arange(zlo, z_max + 0.011, 0.01))
    z_top = float(edges[int(np.argmax(hist))] + 0.01)
    top = Pc[np.abs(Pc[:, 2] - z_top) < 0.02]
    if len(top) < 100:
        print(json.dumps({"ok": False, "error": "no top surface points", "n": int(len(top))}, ensure_ascii=False))
        return 1
    lo = np.percentile(top, 1, axis=0)
    hi = np.percentile(top, 99, axis=0)
    area = float(max(0.0, hi[0] - lo[0]) * max(0.0, hi[1] - lo[1]))
    slab_source = "top_surface_points_pct1_99"
    if area < 0.04:
        # 顶面点集过窄（只观测到顶缘条带）：取 auto 图中 cabinet_1 家具盒的顶部足迹作支撑 slab（几何水平面 + 盒顶）
        fb = (sg.get("furniture") or {}).get("cabinet_1", {}).get("box")
        if fb:
            fb = np.asarray(fb, float)
            lo = np.array([fb[0, 0], fb[0, 1], z_top - 0.04])
            hi = np.array([fb[1, 0], fb[1, 1], z_top])
            slab_source = "auto_graph_cabinet_1_box_top_footprint"
    box = [[float(lo[0]), float(lo[1]), float(z_top - 0.04)], [float(hi[0]), float(hi[1]), float(z_top)]]
    support_name = "cabinet_top_1"
    sg.setdefault("furniture", {})[support_name] = {
        "role": "support_top", "box": box, "faces": {"top": cab_ids}, "_label": "cabinet"}
    sg.setdefault("static_objects", {})
    if chair_ids:
        Pch = np.concatenate([world(i) for i in chair_ids], axis=0)
        if len(Pch) >= 50:
            clo = np.percentile(Pch, 5, axis=0)
            chi = np.percentile(Pch, 95, axis=0)
            sg["static_objects"]["chair"] = {
                "ids": chair_ids, "_size": [float(v) for v in np.maximum(chi - clo, 0.02)],
                "_on": None, "_label": "chair"}
    task = sg.get("task") if isinstance(sg.get("task"), dict) else {}
    task.setdefault("support", support_name)
    task.setdefault("target", None)
    sg["task"] = task
    sg["_scene_graph_review"] = {
        "source": "RP-01b arkit_40777079: geometric horizontal top-surface detection (cabinet instances) + reviewed graph",
        "support_slab": support_name, "top_z": z_top, "cabinet_ids": cab_ids, "chair_ids": chair_ids,
        "top_points": int(len(top)),
    }
    ann_stats = {}
    if a.annotation and Path(a.annotation).is_file():
        ann = json.loads(Path(a.annotation).read_text(encoding="utf-8"))
        labels = [o.get("label") for o in ann.get("data", [])]
        from collections import Counter
        ann_stats = {"annotation_labels": dict(Counter(labels)),
                     "annotation_has_table_desk": any(l in ("table", "desk", "counter", "dining_table", "coffee_table") for l in labels)}
    review = {"schema": "simpraxis.s2r2b.scene_graph_review.v1", "scene_id": "arkit_40777079",
              "support_slab": support_name, "box": box, "top_z": z_top, "top_points": int(len(top)),
              "slab_source": slab_source, "top_points_area_m2": area,
              "cabinet_ids": cab_ids, "chair_ids": chair_ids, "annotation": ann_stats,
              "note": "3dod_annotation 标注为 cabinet/shelf（无 table/desk）；以柜顶水平面（z_top）作 support_top，chair 作 static object"}
    rp = Path(a.out_review)
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(review, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if a.apply:
        (cfg / "scene_graph.json").write_text(json.dumps(sg, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "support_slab": support_name, "box": box, "top_points": int(len(top)),
                      "applied": a.apply, "review": str(rp)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
