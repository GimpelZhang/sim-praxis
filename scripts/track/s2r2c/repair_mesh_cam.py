#!/usr/bin/env python3
"""RSI-S2-R2c 修复 glue（Q34C-D-06）：把上游 template/agent 拟合网格按 manifest 相机变换转为
`objects/<obj>/mesh_cam.glb`（OpenCV photo-camera frame，与 assets/mesh_frames.twin_world 互逆）。

不生成/伪造几何：只做上游已有拟合网格（objects/task/<obj>/mesh.glb 或 agent round mesh.npz）
的坐标变换（local -> world -> photo camera），并写记录（输入/输出 sha、位姿、包围盒、往返误差）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np

UPSTREAM = Path("/mnt/assets/simpraxis/rsi_s2r2c/upstream/real2worlds2real/real2sim")
if str(UPSTREAM / "src") not in sys.path:
    sys.path.insert(0, str(UPSTREAM / "src"))


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with Path(p).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pose_from_fit(fit: dict) -> dict:
    return {"xy": [float(fit["xy"][0]), float(fit["xy"][1])],
            "yaw_deg": float(fit["yaw_deg"]),
            "support_z": float(fit["support_z"])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", required=True, help="real2sim session dir (e.g. sessions/hope_scene_0000)")
    ap.add_argument("--object", required=True)
    ap.add_argument("--mesh-glb", default=None, help="local-frame mesh (glb/obj)")
    ap.add_argument("--mesh-npz", default=None, help="local-frame mesh.npz (V,F[,UV])")
    ap.add_argument("--object-fit-json", default=None, help="splat/object_fit.json with pose dict at --pose-key")
    ap.add_argument("--pose-key", default=None)
    ap.add_argument("--round-fit-json", default=None, help="objects/<obj>/round_k/fit.json (pose under 'pose')")
    ap.add_argument("--out", default=None, help="default <session>/objects/<object>/mesh_cam.glb")
    ap.add_argument("--record-json", default=None)
    a = ap.parse_args(argv)

    import trimesh
    from calibrated_scene_reconstruction.assets.object_pose import rotation

    sess = Path(a.session)
    if not sess.is_absolute():
        sess = UPSTREAM / sess
    if a.mesh_npz:
        d = np.load(a.mesh_npz)
        V, F = np.asarray(d["V"], float), np.asarray(d["F"], int)
        UV = np.asarray(d["UV"], float) if "UV" in d.files else None
        src_path = Path(a.mesh_npz)
        assert a.round_fit_json, "mesh-npz requires --round-fit-json for pose"
        rj = json.loads(Path(a.round_fit_json).read_text(encoding="utf-8"))
        pose = _pose_from_fit(rj.get("pose", rj))
        pose_json_path = Path(a.round_fit_json)
    else:
        assert a.mesh_glb, "provide --mesh-glb or --mesh-npz"
        src_path = Path(a.mesh_glb)
        mesh = trimesh.load(src_path, force="mesh", process=False)
        V = np.asarray(mesh.vertices, float)
        F = np.asarray(mesh.faces, int)
        UV = getattr(getattr(mesh, "visual", None), "uv", None)
        assert a.object_fit_json and a.pose_key, "mesh-glb requires --object-fit-json + --pose-key"
        pose_json_path = Path(a.object_fit_json)
        pose = _pose_from_fit(json.loads(pose_json_path.read_text(encoding="utf-8"))[a.pose_key])

    manifest = json.loads((sess / "scene/manifest.json").read_text(encoding="utf-8"))
    T = np.asarray(manifest["photo_camera"]["T_world_cam_cv"], float)
    R = rotation(pose)
    org = np.array([pose["xy"][0], pose["xy"][1], pose["support_z"]], float)
    Vw = V @ R.T + org
    Vcam = (Vw - T[:3, 3]) @ T[:3, :3]
    Vw2 = Vcam @ T[:3, :3].T + T[:3, 3]
    rt = float(np.abs(Vw2 - Vw).max())
    assert rt < 1e-9, f"roundtrip error {rt}"

    out = Path(a.out) if a.out else (sess / "objects" / a.object / "mesh_cam.glb")
    out.parent.mkdir(parents=True, exist_ok=True)
    m = trimesh.Trimesh(Vcam, F, process=False, visual=(trimesh.visual.TextureVisuals(uv=np.asarray(UV))
                                                        if UV is not None else None))
    m.export(out)
    rec = {
        "schema": "simpraxis.s2r2c.repair_mesh_cam_record.v1",
        "q_deviation": "Q34C-D-06",
        "session": str(sess),
        "object": a.object,
        "source_mesh": str(src_path),
        "source_mesh_sha256": _sha(src_path),
        "pose_json": str(pose_json_path),
        "pose_json_sha256": _sha(pose_json_path),
        "manifest_sha256": _sha(sess / "scene/manifest.json"),
        "pose": pose,
        "rotation_yaw_matrix": R.tolist(),
        "world_origin": org.tolist(),
        "photo_camera_T_world_cam_cv": T.tolist(),
        "formula": "Vw = V_local @ R.T + [xy, support_z]; V_cam_cv = (Vw - t_wc) @ R_wc; twin_world inverse: Vw = V_cam @ R_wc.T + t_wc",
        "roundtrip_max_abs_err": rt,
        "world_bounds": [Vw.min(0).tolist(), Vw.max(0).tolist()],
        "cam_bounds": [Vcam.min(0).tolist(), Vcam.max(0).tolist()],
        "out_path": str(out),
        "out_sha256": _sha(out),
        "n_vertices": int(len(V)),
        "n_faces": int(len(F)),
    }
    if a.record_json:
        p = Path(a.record_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out), "out_sha256": rec["out_sha256"], "roundtrip": rt,
                      "world_bounds": rec["world_bounds"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
