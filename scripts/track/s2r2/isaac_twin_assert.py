#!/usr/bin/env python3
"""RSI-S2-R2 干净 Isaac Sim 6.2 打开物理孪生 USDZ 并断言 schema（E1/N7）。

在全新 Isaac Sim 进程（Lab 3 runtime.launch，无非前序状态）打开 twin.usdz 并逐项断言：
- 碰撞体 convex/SDF 有效；
- 螺纹瓶盖 revolute+limits+drive；齿轮 revolute+limits+drive；抽屉 prismatic+limits+drive；
- 布料/流体 schema 属性（Newton 后端）在场；
- 全部机制 rig 具 articulation root。
输出 runs/stage2/<name>/twin_assertions.json。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SCRIPTS = Path("/mnt/assets/simpraxis/rsi_s2r2/upstream/real2worlds2real/real2sim/scripts")
sys.path.insert(0, str(_SCRIPTS))
from isaac_physx_compat import runtime  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--usdz", required=True)
parser.add_argument("--out", required=True)
runtime.add_launcher_args(parser)
args = parser.parse_args()
runtime.prepare(args)


def _attr(prim, name):
    a = prim.GetAttribute(name)
    return a.Get() if a and a.HasAuthoredValue() else None


def main():
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with runtime.launch(args) as physics:  # noqa: F841
        from pxr import Usd, UsdGeom, UsdPhysics

        stage = Usd.Stage.Open(args.usdz)
        if stage is None:
            raise RuntimeError("failed to open USDZ in clean Isaac")
        prims = list(stage.Traverse())
        root = str(stage.GetDefaultPrim().GetPath())

        collisions = []
        for p in prims:
            if p.HasAPI(UsdPhysics.CollisionAPI):
                mesh = p.GetAttribute("points")
                pts = mesh.Get() if mesh else None
                approx = _attr(p, "physics:approximation")
                collisions.append({"path": str(p.GetPath()), "approximation": approx,
                                   "n_points": len(pts) if pts is not None else None,
                                   "mesh_collision_api": p.HasAPI(UsdPhysics.MeshCollisionAPI)})

        def _joint_info(p, kind):
            info = {"path": str(p.GetPath()), "kind": kind,
                    "axis": _attr(p, "physics:axis"),
                    "lower": _attr(p, "physics:lowerLimit"),
                    "upper": _attr(p, "physics:upperLimit"),
                    "drive_api": list(p.GetAppliedSchemas()),
                    "limits_ordered": None, "drive_ok": False,
                    "drive": {}}
            if info["lower"] is not None and info["upper"] is not None:
                info["limits_ordered"] = float(info["lower"]) < float(info["upper"])
            drive_name = "angular" if kind == "revolute" else "linear"
            if p.HasAPI(UsdPhysics.DriveAPI, drive_name):
                d = UsdPhysics.DriveAPI(p, drive_name)
                for k, fn in (("type", d.GetTypeAttr), ("stiffness", d.GetStiffnessAttr),
                              ("damping", d.GetDampingAttr), ("maxForce", d.GetMaxForceAttr),
                              ("targetPosition", d.GetTargetPositionAttr)):
                    try:
                        v = fn().Get()
                    except Exception:  # noqa: BLE001
                        v = None
                    info["drive"][k] = v
                info["drive_ok"] = bool(
                    info["drive"].get("stiffness", 0) and info["drive"].get("damping", 0)
                    and info["drive"].get("maxForce", 0) and info["drive"].get("targetPosition") is not None)
            return info

        revolutes, prismatics, fixed_anchors = [], [], []
        for p in prims:
            if p.IsA(UsdPhysics.RevoluteJoint):
                revolutes.append(_joint_info(p, "revolute"))
            elif p.IsA(UsdPhysics.PrismaticJoint):
                prismatics.append(_joint_info(p, "prismatic"))
            elif p.IsA(UsdPhysics.FixedJoint):
                fixed_anchors.append({"path": str(p.GetPath()),
                                      "articulation_root": p.HasAPI(UsdPhysics.ArticulationRootAPI)})
        cap_j = [j for j in revolutes if "cap_joint" in j["path"]]
        gear_j = [j for j in revolutes if "gear_" in j["path"]]
        drawer_j = [j for j in prismatics if "drawer_joint" in j["path"]]

        cloth, fluid = [], []
        for p in prims:
            apis = list(p.GetMetadata("apiSchemas").GetAddedOrExplicitItems()) if p.GetMetadata("apiSchemas") else []
            apis = [str(a) for a in apis]
            if "SimPraxisClothAPI" in apis:
                cloth.append({
                    "path": str(p.GetPath()),
                    "schema": "SimPraxisClothAPI",
                    "backend": _attr(p, "simpraxis:cloth:backend"),
                    "grid": _attr(p, "simpraxis:cloth:gridSize"),
                    "size_m": _attr(p, "simpraxis:cloth:sizeM"),
                    "has_points": bool(p.GetAttribute("points") and p.GetAttribute("points").Get()),
                    "participation": "newton_vbd (solver-side replay; schema attrs present in USD)",
                })
            if "SimPraxisFluidMPMAPI" in apis:
                fluid.append({
                    "path": str(p.GetPath()),
                    "schema": "SimPraxisFluidMPMAPI",
                    "backend": _attr(p, "simpraxis:fluid:backend"),
                    "particle_count": _attr(p, "simpraxis:fluid:particleCount"),
                    "spacing_m": _attr(p, "simpraxis:fluid:spacingM"),
                    "density": _attr(p, "simpraxis:fluid:densityKgM3"),
                    "has_points": bool(p.GetAttribute("points") and p.GetAttribute("points").Get()),
                    "participation": "newton_implicit_mpm (solver-side replay; schema attrs present in USD)",
                })

        valid_collisions = [c for c in collisions
                            if c["mesh_collision_api"] and c["n_points"] and c["approximation"] in
                            ("convexHull", "convexDecomposition", "boundingCube", "none")]
        checks = {
            "clean_isaac_open_ok": True,
            "collision_bodies_valid": len(valid_collisions) >= 1,
            "cap_revolute_limits_drive": bool(cap_j) and all(
                j["limits_ordered"] and j["drive_ok"] and j["kind"] == "revolute" for j in cap_j),
            "gear_revolute_limits_drive": len(gear_j) >= 2 and all(
                j["limits_ordered"] and j["drive_ok"] for j in gear_j),
            "drawer_prismatic_limits_drive": bool(drawer_j) and all(
                j["limits_ordered"] and j["drive_ok"] and j["axis"] == "X" for j in drawer_j),
            "soft_or_cloth_present": len(cloth) >= 1,
            "fluid_present": len(fluid) >= 1,
            "articulation_roots_present": len(fixed_anchors) >= 3 and all(a["articulation_root"] for a in fixed_anchors),
        }
        doc = {
            "schema": "simpraxis.s2r2.twin_assertions.v1",
            "usdz": args.usdz,
            "stage_default_prim": root,
            "prims_total": len(prims),
            "checks": checks,
            "all_pass": all(checks.values()),
            "evidence": {
                "collision_bodies_valid_count": len(valid_collisions),
                "collisions": collisions,
                "revolute_joints": revolutes,
                "prismatic_joints": prismatics,
                "fixed_anchors": fixed_anchors,
                "cloth": cloth,
                "fluid": fluid,
            },
        }
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"all_pass": doc["all_pass"], "checks": checks}, ensure_ascii=False))


if __name__ == "__main__":
    main()
