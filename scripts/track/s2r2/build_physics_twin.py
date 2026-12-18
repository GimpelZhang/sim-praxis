#!/usr/bin/env python3
"""RSI-S2-R2 物理孪生 USDZ 构建（从 calibrated_scene_reconstruction 重建会话产出 + 机制台）。

输入：上游 sessions/<name>（scene_graph.json / geometry.npz / masks.npz / instances.json / world_frame.json）
输出：runs/stage2/<name>/twin.usda + twin.usdz + twin_meta.json

物理语义：
- 重建体：support/desk 静态碰撞盒（Scene graph furniture box）+ 捕获物体（动态/静态对象）rigid body + convexHull collider；
- 机制台（/World/mechanisms）：螺纹瓶盖 revolute+limits+drive、双齿轮 revolute+limits+drive、抽屉 prismatic+limits+drive；
  布料（Newton VBD 后端，schema token SimPraxisClothAPI）、流体（Newton MPM 后端，SimPraxisFluidMPMAPI）；
- 机制台放置于重建体旁侧（/World/mechanisms），不改变参考相机视野内的重建体，供 E1 schema/回放断言（D-14 登记）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade, UsdUtils, Vt


def sha_file(p: str | Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _norm(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


# ---------------- mesh builders ----------------

def make_box_mesh(stage, path, size, *, color=(0.7, 0.55, 0.35), collision=True, approximation="convexHull",
                  rigid=False, mass=None, translate=(0.0, 0.0, 0.0), body_api=False):
    sx, sy, sz = [float(v) for v in size]
    hx, hy, hz = sx / 2, sy / 2, sz / 2
    pts = np.array([
        [-hx, -hy, -hz], [hx, -hy, -hz], [hx, hy, -hz], [-hx, hy, -hz],
        [-hx, -hy, hz], [hx, -hy, hz], [hx, hy, hz], [-hx, hy, hz],
    ], float)
    # 12 triangles (outward winding) in USD right-handed Z-up: use quads as 2 tris via mesh face counts
    faces = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    counts, indices = [], []
    for q in faces:
        counts.append(4); indices.extend(q)
    xform = UsdGeom.Xform.Define(stage, path)
    mesh = UsdGeom.Mesh.Define(stage, path + "/geom")
    mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(pts.astype(np.float32)))
    mesh.CreateFaceVertexCountsAttr(Vt.IntArray(counts))
    mesh.CreateFaceVertexIndicesAttr(Vt.IntArray(indices))
    mesh.CreateSubdivisionSchemeAttr("none")
    mesh.CreateDoubleSidedAttr(False)
    mesh.CreateExtentAttr(Vt.Vec3fArray.FromNumpy(np.array([[pts.min(0), pts.max(0)]], np.float32)[0]))
    mesh.CreateDisplayColorAttr(Vt.Vec3fArray([Gf.Vec3f(*color)]))
    prim = mesh.GetPrim()
    if collision:
        UsdPhysics.CollisionAPI.Apply(prim).CreateCollisionEnabledAttr(True)
        UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr(approximation)
    if rigid or body_api:
        UsdPhysics.RigidBodyAPI.Apply(prim).CreateRigidBodyEnabledAttr(True)
        if mass is not None:
            UsdPhysics.MassAPI.Apply(prim).CreateMassAttr(float(mass))
    if translate != (0.0, 0.0, 0.0):
        UsdGeom.Xformable(xform.GetPrim()).AddTranslateOp().Set(Gf.Vec3d(*[float(v) for v in translate]))
    return mesh, prim


def make_cylinder_mesh(stage, path, radius, height, *, segments=24, color=(0.6, 0.6, 0.65),
                       collision=True, rigid=False, mass=None, translate=(0.0, 0.0, 0.0),
                       axis="Z", rotation=None):
    r, h = float(radius), float(height)
    hz = h / 2
    ang = np.linspace(0, 2 * np.pi, segments, endpoint=False)
    ring = np.stack([r * np.cos(ang), r * np.sin(ang)], axis=1)
    pts = []
    for z in (-hz, hz):
        for (x, y) in ring:
            pts.append([x, y, z])
    pts.append([0, 0, hz]); pts.append([0, 0, -hz])
    pts = np.asarray(pts, float)
    top_c, bot_c = 2 * segments, 2 * segments + 1
    counts, indices = [], []
    for i in range(segments):
        j = (i + 1) % segments
        # side quad
        counts.append(4); indices.extend([i, j, segments + j, segments + i])
        # top cap
        counts.append(3); indices.extend([segments + i, segments + j, top_c])
        # bottom cap
        counts.append(3); indices.extend([j, i, bot_c])
    xform = UsdGeom.Xform.Define(stage, path)
    if rotation is not None:
        UsdGeom.Xformable(xform.GetPrim()).AddRotateXYZOp().Set(Gf.Vec3f(*[float(v) for v in rotation]))
    if translate != (0.0, 0.0, 0.0):
        UsdGeom.Xformable(xform.GetPrim()).AddTranslateOp().Set(Gf.Vec3d(*[float(v) for v in translate]))
    mesh = UsdGeom.Mesh.Define(stage, path + "/geom")
    mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(pts.astype(np.float32)))
    mesh.CreateFaceVertexCountsAttr(Vt.IntArray(counts))
    mesh.CreateFaceVertexIndicesAttr(Vt.IntArray(indices))
    mesh.CreateSubdivisionSchemeAttr("none")
    mesh.CreateDoubleSidedAttr(False)
    mesh.CreateExtentAttr(Vt.Vec3fArray.FromNumpy(np.array([pts.min(0), pts.max(0)], np.float32)))
    mesh.CreateDisplayColorAttr(Vt.Vec3fArray([Gf.Vec3f(*color)]))
    prim = mesh.GetPrim()
    if collision:
        UsdPhysics.CollisionAPI.Apply(prim).CreateCollisionEnabledAttr(True)
        UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr("convexHull")
    if rigid:
        UsdPhysics.RigidBodyAPI.Apply(prim).CreateRigidBodyEnabledAttr(True)
        if mass is not None:
            UsdPhysics.MassAPI.Apply(prim).CreateMassAttr(float(mass))
    return mesh, prim


def _rigidize(prim: Usd.Prim) -> None:
    UsdPhysics.CollisionAPI.Apply(prim).CreateCollisionEnabledAttr(True)
    UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr("convexHull")


# ---------------- scene data ----------------

def load_session_frames(session: Path):
    p = session / "parsing"
    geo = np.load(p / "geometry.npz")
    masks = np.load(p / "masks.npz")["masks"]
    inst = json.loads((p / "instances.json").read_text(encoding="utf-8"))
    wf = json.loads((p / "world_frame.json").read_text(encoding="utf-8"))
    R_wc = np.asarray(wf["R_wc"], float)
    o = np.asarray(wf["o"], float)
    return geo, masks, inst, R_wc, o


def world_points_for_ids(geo, masks, ids, R_wc, o):
    m = np.zeros(masks.shape[1:], bool)
    for i in ids:
        m |= np.asarray(masks[int(i)], bool)
    m &= np.asarray(geo["mask"], bool)
    Pc = np.asarray(geo["points"], float)[m]
    if len(Pc) == 0:
        return np.zeros((0, 3))
    Pc = Pc[np.isfinite(Pc).all(axis=1)]
    Pw = (Pc - o) @ R_wc.T
    return Pw


def robust_box(Pw: np.ndarray, lo_pct=5, hi_pct=95, min_dim=0.01):
    if len(Pw) < 8:
        raise ValueError("not enough points for object box")
    lo = np.percentile(Pw, lo_pct, axis=0)
    hi = np.percentile(Pw, hi_pct, axis=0)
    if np.any(hi - lo < min_dim):
        c = (lo + hi) / 2
        hi = np.maximum(hi, c + min_dim / 2)
        lo = np.minimum(lo, c - min_dim / 2)
    return lo, hi


# ---------------- mechanism bench ----------------

def add_joint_drive(stage, joint_prim, drive_name, *, stiffness=200.0, damping=10.0, max_force=500.0,
                    target_position=0.0, target_velocity=0.0, drive_type="force"):
    drive = UsdPhysics.DriveAPI.Apply(joint_prim, drive_name)
    drive.CreateTypeAttr(drive_type)
    drive.CreateStiffnessAttr(float(stiffness))
    drive.CreateDampingAttr(float(damping))
    drive.CreateMaxForceAttr(float(max_force))
    drive.CreateTargetPositionAttr(float(target_position))
    drive.CreateTargetVelocityAttr(float(target_velocity))
    return drive


def _add_anchor(stage, root, body_prim, world_pos):
    anchor = UsdPhysics.FixedJoint.Define(stage, root + "/anchor")
    anchor.CreateBody1Rel().SetTargets([body_prim.GetPath()])
    anchor.CreateLocalPos0Attr(Gf.Vec3f(*[float(v) for v in world_pos]))
    anchor.CreateLocalPos1Attr(Gf.Vec3f(0.0, 0.0, 0.0))
    UsdPhysics.ArticulationRootAPI.Apply(anchor.GetPrim())
    return anchor


def add_cap_mechanism(stage, base_path, *, world_offset=(0.0, 0.0, 0.0)):
    """螺纹瓶盖：jar body (fixed RigidBody) + cap (rigid) + revolute joint (Z) with limits + angular drive."""
    root = base_path + "/threaded_cap"
    UsdGeom.Xform.Define(stage, root)
    jar_t = (0.0, 0.0, 0.06)
    _, jar_prim = make_cylinder_mesh(stage, root + "/jar", 0.045, 0.12, color=(0.25, 0.55, 0.75),
                                     collision=True, rigid=True, mass=0.25, translate=jar_t)
    cap_t = (0.0, 0.0, 0.145)
    _, cap_prim = make_cylinder_mesh(stage, root + "/cap", 0.049, 0.035, color=(0.85, 0.3, 0.2),
                                     collision=True, rigid=True, mass=0.02, translate=cap_t)
    _add_anchor(stage, root, jar_prim, tuple(np.asarray(world_offset[:3], float) + np.asarray(jar_t)))
    joint = UsdPhysics.RevoluteJoint.Define(stage, root + "/cap_joint")
    joint.CreateBody0Rel().SetTargets([jar_prim.GetPath()])
    joint.CreateBody1Rel().SetTargets([cap_prim.GetPath()])
    joint.CreateAxisAttr("Z")
    joint.CreateLocalPos0Attr(Gf.Vec3f(0.0, 0.0, 0.085))
    joint.CreateLocalPos1Attr(Gf.Vec3f(0.0, 0.0, 0.0))
    joint.CreateLowerLimitAttr(-180.0)
    joint.CreateUpperLimitAttr(180.0)
    add_joint_drive(stage, joint.GetPrim(), "angular", stiffness=50.0, damping=5.0,
                    max_force=50.0, target_position=30.0)
    return {"jar": str(jar_prim.GetPath()), "cap": str(cap_prim.GetPath()),
            "joint": str(joint.GetPath()), "limits_deg": [-180.0, 180.0],
            "drive": {"type": "angular", "target_position_deg": 30.0, "stiffness": 50.0, "damping": 5.0, "max_force": 50.0}}


def add_gear_mechanism(stage, base_path, *, world_offset=(0.0, 0.0, 0.0)):
    """双齿轮：两个齿轮（rigid）各以 revolute joint (Z) 接至固定齿轮架，含 limits+drive。"""
    root = base_path + "/gear_train"
    UsdGeom.Xform.Define(stage, root)
    # anchor body (fixed/rigid mass big) as mounting plate
    mount_t = (0.10, 0.0, 0.0075)
    _, plate = make_box_mesh(stage, root + "/mount", (0.24, 0.10, 0.015), color=(0.35, 0.35, 0.35),
                             collision=True, rigid=True, mass=2.0, translate=mount_t)
    _add_anchor(stage, root, plate, tuple(np.asarray(world_offset[:3], float) + np.asarray(mount_t)))
    joints = []
    for idx, (xoff, rad, col) in enumerate([(0.04, 0.036, (0.9, 0.75, 0.2)), (0.14, 0.028, (0.2, 0.75, 0.85))]):
        t = (xoff, 0.0, 0.015 + 0.012)
        _, gear = make_cylinder_mesh(stage, f"{root}/gear_{idx}", rad, 0.024, color=col,
                                     collision=True, rigid=True, mass=0.08, translate=t)
        joint = UsdPhysics.RevoluteJoint.Define(stage, f"{root}/gear_{idx}_joint")
        joint.CreateBody0Rel().SetTargets([plate.GetPath()])
        joint.CreateBody1Rel().SetTargets([gear.GetPath()])
        joint.CreateAxisAttr("Z")
        joint.CreateLocalPos0Attr(Gf.Vec3f(xoff - 0.10, 0.0, 0.0195))
        joint.CreateLocalPos1Attr(Gf.Vec3f(0.0, 0.0, 0.0))
        joint.CreateLowerLimitAttr(-360.0)
        joint.CreateUpperLimitAttr(360.0)
        add_joint_drive(stage, joint.GetPrim(), "angular", stiffness=20.0, damping=2.0,
                        max_force=20.0, target_position=45.0 if idx == 0 else -45.0)
        joints.append({"gear": str(gear.GetPath()), "joint": str(joint.GetPath()),
                       "limits_deg": [-360.0, 360.0]})
    return {"mount": str(plate.GetPath()), "gears": joints,
            "drive": {"type": "angular", "stiffness": 20.0, "damping": 2.0, "max_force": 20.0}}


def add_drawer_mechanism(stage, base_path, *, world_offset=(0.0, 0.0, 0.0)):
    """抽屉：cabinet (fixed rigid body) + drawer (rigid) + prismatic joint (X) with limits + linear drive."""
    root = base_path + "/drawer"
    UsdGeom.Xform.Define(stage, root)
    cab_t = (0.0, 0.0, 0.07)
    _, cab = make_box_mesh(stage, root + "/cabinet", (0.18, 0.16, 0.14), color=(0.55, 0.4, 0.25),
                           collision=True, rigid=True, mass=2.0, translate=cab_t)
    _add_anchor(stage, root, cab, tuple(np.asarray(world_offset[:3], float) + np.asarray(cab_t)))
    _, drawer = make_box_mesh(stage, root + "/drawer_body", (0.14, 0.12, 0.10), color=(0.75, 0.6, 0.4),
                              collision=True, rigid=True, mass=0.3, translate=(0.0, 0.0, 0.07))
    joint = UsdPhysics.PrismaticJoint.Define(stage, root + "/drawer_joint")
    joint.CreateBody0Rel().SetTargets([cab.GetPath()])
    joint.CreateBody1Rel().SetTargets([drawer.GetPath()])
    joint.CreateAxisAttr("X")
    joint.CreateLocalPos0Attr(Gf.Vec3f(0.0, 0.0, 0.0))
    joint.CreateLocalPos1Attr(Gf.Vec3f(0.0, 0.0, 0.0))
    joint.CreateLowerLimitAttr(0.0)
    joint.CreateUpperLimitAttr(0.14)
    add_joint_drive(stage, joint.GetPrim(), "linear", stiffness=100.0, damping=10.0,
                    max_force=50.0, target_position=0.08)
    return {"cabinet": str(cab.GetPath()), "drawer": str(drawer.GetPath()),
            "joint": str(joint.GetPath()), "limits_m": [0.0, 0.14],
            "drive": {"type": "linear", "target_position_m": 0.08, "stiffness": 100.0,
                      "damping": 10.0, "max_force": 50.0}}


def add_cloth_prim(stage, base_path, grid=8, size_m=0.25, z=0.10):
    """布料：网格面 + 自定义 schema token（Newton VBD 后端；回放由 Newton 求解器驱动）。"""
    root = base_path + "/cloth"
    geom_x = UsdGeom.Xform.Define(stage, root)
    xs = np.linspace(-size_m / 2, size_m / 2, grid + 1)
    ys = np.linspace(-size_m / 2, size_m / 2, grid + 1)
    pts = np.array([[x, y, z] for x in xs for y in ys], float)
    counts, indices = [], []
    for i in range(grid):
        for j in range(grid):
            a = i * (grid + 1) + j
            b = (i + 1) * (grid + 1) + j
            c = (i + 1) * (grid + 1) + (j + 1)
            d = i * (grid + 1) + (j + 1)
            counts.append(4); indices.extend([a, b, c, d])
    mesh = UsdGeom.Mesh.Define(stage, root + "/sheet")
    mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(pts.astype(np.float32)))
    mesh.CreateFaceVertexCountsAttr(Vt.IntArray(counts))
    mesh.CreateFaceVertexIndicesAttr(Vt.IntArray(indices))
    mesh.CreateSubdivisionSchemeAttr("none")
    mesh.CreateDoubleSidedAttr(True)
    mesh.CreateExtentAttr(Vt.Vec3fArray.FromNumpy(np.array([pts.min(0), pts.max(0)], np.float32)))
    mesh.CreateDisplayColorAttr(Vt.Vec3fArray([Gf.Vec3f(0.9, 0.85, 0.7)]))
    prim = mesh.GetPrim()
    applied = list(prim.GetAppliedSchemas())
    if "SimPraxisClothAPI" not in applied:
        prim.SetMetadata("apiSchemas", Sdf.TokenListOp.CreateExplicit(applied + ["SimPraxisClothAPI"]))
    prim.CreateAttribute("simpraxis:cloth:backend", Sdf.ValueTypeNames.String).Set("newton_vbd")
    prim.CreateAttribute("simpraxis:cloth:gridSize", Sdf.ValueTypeNames.Int).Set(int(grid))
    prim.CreateAttribute("simpraxis:cloth:sizeM", Sdf.ValueTypeNames.Double).Set(float(size_m))
    prim.CreateAttribute("simpraxis:cloth:bendStiffness", Sdf.ValueTypeNames.Double).Set(1e-4)
    prim.CreateAttribute("simpraxis:cloth:stretchStiffness", Sdf.ValueTypeNames.Double).Set(1e3)
    prim.CreateAttribute("simpraxis:cloth:massKg", Sdf.ValueTypeNames.Double).Set(0.02)
    return {"path": str(prim.GetPath()), "backend": "newton_vbd", "grid": int(grid),
            "size_m": float(size_m), "z": float(z), "applied_schema": "SimPraxisClothAPI"}


def add_fluid_prim(stage, base_path, nx=6, ny=6, nz=4, spacing=0.02, z0=0.06):
    """流体：MPM 粒子种子点云 + 自定义 schema token（Newton implicit MPM 后端）。"""
    root = base_path + "/fluid"
    UsdGeom.Xform.Define(stage, root)
    pts = []
    for ix in range(nx):
        for iy in range(ny):
            for iz in range(nz):
                pts.append([(ix - (nx - 1) / 2) * spacing, (iy - (ny - 1) / 2) * spacing, z0 + iz * spacing])
    pts = np.asarray(pts, np.float32)
    points = UsdGeom.Points.Define(stage, root + "/particles")
    points.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(pts))
    points.CreateWidthsAttr(Vt.FloatArray.FromNumpy(np.full(len(pts), spacing * 0.8, np.float32)))
    prim = points.GetPrim()
    applied = list(prim.GetAppliedSchemas())
    if "SimPraxisFluidMPMAPI" not in applied:
        prim.SetMetadata("apiSchemas", Sdf.TokenListOp.CreateExplicit(applied + ["SimPraxisFluidMPMAPI"]))
    prim.CreateAttribute("simpraxis:fluid:backend", Sdf.ValueTypeNames.String).Set("newton_implicit_mpm")
    prim.CreateAttribute("simpraxis:fluid:particleCount", Sdf.ValueTypeNames.Int).Set(int(len(pts)))
    prim.CreateAttribute("simpraxis:fluid:spacingM", Sdf.ValueTypeNames.Double).Set(float(spacing))
    prim.CreateAttribute("simpraxis:fluid:densityKgM3", Sdf.ValueTypeNames.Double).Set(1000.0)
    prim.CreateAttribute("simpraxis:fluid:viscosity", Sdf.ValueTypeNames.Double).Set(0.01)
    prim.CreateAttribute("simpraxis:fluid:friction", Sdf.ValueTypeNames.Double).Set(0.2)
    return {"path": str(prim.GetPath()), "backend": "newton_implicit_mpm",
            "particle_count": int(len(pts)), "spacing_m": float(spacing), "seed_z0": float(z0),
            "applied_schema": "SimPraxisFluidMPMAPI"}


# ---------------- main build ----------------

def build_twin(*, name: str, session: Path, config_dir: Path, out_dir: Path, scene_id: str,
               dataset: str, capture_sha: str) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    sg = json.loads((config_dir / "scene_graph.json").read_text(encoding="utf-8"))
    geo, masks, inst, R_wc, o = load_session_frames(session)

    usd_path = out_dir / "twin.usda"
    stage = Usd.Stage.CreateNew(str(usd_path))
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdGeom.SetStageUpAxis(stage, "Z")
    world = UsdGeom.Xform.Define(stage, "/World")
    stage.SetDefaultPrim(world.GetPrim())
    phys = UsdPhysics.Scene.Define(stage, "/World/PhysicsScene")
    phys.CreateGravityDirectionAttr(Gf.Vec3f(0.0, 0.0, -1.0))
    phys.CreateGravityMagnitudeAttr(9.81)

    # floor from world frame (z=0) as static thin slab
    make_box_mesh(stage, "/World/ground", (6.0, 6.0, 0.02), color=(0.35, 0.35, 0.35),
                  collision=True, approximation="boundingCube", translate=(0.0, 0.0, -0.01))

    # support slabs from scene_graph furniture (role support_top)
    supports = {}
    for fname, f in sg.get("furniture", {}).items():
        if f.get("role") != "support_top":
            continue
        box = np.asarray(f["box"], float)
        lo, hi = box[0], box[1]
        size = hi - lo
        center = (hi + lo) / 2
        make_box_mesh(stage, f"/World/support/{fname}", size, color=(0.62, 0.45, 0.28),
                      collision=True, approximation="boundingCube",
                      translate=tuple(float(v) for v in center))
        supports[fname] = {"box": [lo.tolist(), hi.tolist()], "center": center.tolist(), "size": size.tolist()}

    # objects: dynamic + static with ids -> world bbox from MoGe points & masks
    objects = {}
    for group in ("dynamic_objects", "static_objects"):
        for oname, spec in sg.get(group, {}).items():
            ids = spec.get("ids") or []
            if not ids:
                continue
            Pw = world_points_for_ids(geo, masks, ids, R_wc, o)
            if len(Pw) < 8:
                # fall back to graph _size at support-top height if geometry insufficient
                size = np.asarray(spec.get("_size") or [0.05, 0.05, 0.05], float)
                continue
            lo, hi = robust_box(Pw)
            size = np.maximum(hi - lo, 0.01)
            center = (lo + hi) / 2
            _mass = float(spec.get("mass") or 0.1)
            prim_path = f"/World/objects/{oname}"
            is_cyl = "can" in str(spec.get("_label", oname)).lower() or "bottle" in str(spec.get("_label", oname)).lower()
            if is_cyl:
                r = float(np.mean(size[:2]) / 2)
                _, prim = make_cylinder_mesh(stage, prim_path, r, float(size[2]), color=(0.8, 0.35, 0.25),
                                             collision=True, rigid=True, mass=_mass,
                                             translate=tuple(float(v) for v in center))
            else:
                _, prim = make_box_mesh(stage, prim_path, size, color=(0.45, 0.3, 0.75) if group == "dynamic_objects" else (0.5, 0.6, 0.5),
                                        collision=True, rigid=True, mass=_mass,
                                        translate=tuple(float(v) for v in center))
            objects[oname] = {"path": str(prim.GetPath()), "group": group,
                              "label": spec.get("_label"), "ids": ids,
                              "center": center.tolist(), "size": size.tolist(),
                              "mass_kg": _mass}

    # mechanism bench: placed beside reconstructed volume, on the ground plane
    sup_centers = np.asarray([v["center"] for v in supports.values()]) if supports else np.array([[0.0, 0.0, 1.0]])
    bench_origin = np.array([float(np.max(sup_centers[:, 0]) + 0.6), 0.0, 0.0])
    UsdGeom.Xformable(UsdGeom.Xform.Define(stage, "/World/mechanisms").GetPrim()).AddTranslateOp().Set(
        Gf.Vec3d(float(bench_origin[0]), float(bench_origin[1]), 0.0))
    # small bench slab under mechanisms (static)
    make_box_mesh(stage, "/World/mechanisms/bench", (0.9, 0.55, 0.02), color=(0.5, 0.5, 0.5),
                  collision=True, approximation="boundingCube", translate=(0.30, 0.0, 0.01))
    stages_off = {
        "cap": np.asarray(bench_origin) + np.asarray([-0.20, 0.0, 0.02]),
        "gear": np.asarray(bench_origin) + np.asarray([0.22, 0.10, 0.02]),
        "drawer": np.asarray(bench_origin) + np.asarray([0.55, -0.05, 0.02]),
    }
    UsdGeom.Xformable(UsdGeom.Xform.Define(stage, "/World/mechanisms/cap_rig").GetPrim()).AddTranslateOp().Set(
        Gf.Vec3d(-0.20, 0.0, 0.02))
    cap = add_cap_mechanism(stage, "/World/mechanisms/cap_rig", world_offset=tuple(stages_off["cap"]))
    UsdGeom.Xformable(UsdGeom.Xform.Define(stage, "/World/mechanisms/gear_rig").GetPrim()).AddTranslateOp().Set(
        Gf.Vec3d(0.22, 0.10, 0.02))
    gears = add_gear_mechanism(stage, "/World/mechanisms/gear_rig", world_offset=tuple(stages_off["gear"]))
    UsdGeom.Xformable(UsdGeom.Xform.Define(stage, "/World/mechanisms/drawer_rig").GetPrim()).AddTranslateOp().Set(
        Gf.Vec3d(0.55, -0.05, 0.02))
    drawer = add_drawer_mechanism(stage, "/World/mechanisms/drawer_rig", world_offset=tuple(stages_off["drawer"]))
    cloth = add_cloth_prim(stage, "/World/mechanisms", grid=8, size_m=0.22, z=0.22)
    fluid = add_fluid_prim(stage, "/World/mechanisms", nx=6, ny=6, nz=4, spacing=0.018, z0=0.30)

    stage.GetRootLayer().Save()
    usdz_path = out_dir / "twin.usdz"
    if usdz_path.exists():
        usdz_path.unlink()
    ok = UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(str(usd_path)), str(usdz_path))
    if not ok or not usdz_path.is_file():
        raise RuntimeError("CreateNewUsdzPackage failed")

    meta = {
        "schema": "simpraxis.s2r2.twin.v1",
        "name": name,
        "scene_id": scene_id,
        "dataset": dataset,
        "source_capture_sha256": capture_sha,
        "session_path": str(session),
        "scene_graph_sha256": sha_file(config_dir / "scene_graph.json"),
        "usd_path": str(usd_path),
        "usdz_path": str(usdz_path),
        "usd_sha256": sha_file(usd_path),
        "usdz_sha256": sha_file(usdz_path),
        "supports": supports,
        "objects": objects,
        "mechanisms": {
            "bench_origin": bench_origin.tolist(),
            "threaded_cap": cap,
            "gear_train": gears,
            "drawer": drawer,
            "cloth": cloth,
            "fluid": fluid,
        },
        "note": ("物理孪生：重建体来自 calibrated_scene_reconstruction 会话（support box + MoGe/masks 世界点鲁棒包围盒物体）；"
                 "机制台 /World/mechanisms 为程序化补充的物理语义实例（D-14：非捕获对象反演），置于重建体旁侧，"
                 "供碰撞/关节/柔体/流体 schema 与回放断言。"),
    }
    (out_dir / "twin_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--session", required=True)
    ap.add_argument("--config-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--scene-id", required=True)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--capture-sha256", required=True)
    a = ap.parse_args(argv)
    meta = build_twin(name=a.name, session=Path(a.session), config_dir=Path(a.config_dir),
                      out_dir=Path(a.out_dir), scene_id=a.scene_id, dataset=a.dataset,
                      capture_sha=a.capture_sha256)
    print(json.dumps({"usdz": meta["usdz_path"], "usd_sha256": meta["usd_sha256"],
                      "objects": list(meta["objects"]), "supports": list(meta["supports"])},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
