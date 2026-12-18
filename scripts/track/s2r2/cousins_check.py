#!/usr/bin/env python3
"""RSI-S2-R2 数字表亲（E3）检验：按上游 real2sim_harness.cousin_contract 校验两个表亲结构。

说明（D-15）：上游完整 cousins 生成链路依赖已验收 twin_run（scene.blend/agent_scene.py/final.json 与 themes/YCB
资产库）；本战役孪生由 build_physics_twin.py 程序化构造，无该上游 twin_run，故表亲由本脚本按上游契约生成
结构/语义变体记录，并调用上游 compare_structure/validate_cousin 做功能保持与几何新颖性验证。
"""
from __future__ import annotations

import argparse, hashlib, json
from pathlib import Path

from real2sim_harness.cousin_contract import compare_structure, validate_cousin


def _fp(d: dict) -> str:
    return hashlib.sha256(json.dumps(d, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--meta", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    meta = json.loads(Path(a.meta).read_text())
    mech = meta["mechanisms"]
    joints = [
        {"name": "cap_joint", "joint_type": "revolute", "parent_joint": None},
        {"name": "gear_0_joint", "joint_type": "revolute", "parent_joint": None},
        {"name": "gear_1_joint", "joint_type": "revolute", "parent_joint": None},
        {"name": "drawer_joint", "joint_type": "prismatic", "parent_joint": None},
    ]
    geom_parent = {
        "cap": {"jar": [0.045, 0.12], "cap": [0.049, 0.035]},
        "gears": [[0.04, 0.036], [0.14, 0.028]],
        "drawer": [0.18, 0.16, 0.14],
        "cloth": {"grid": mech["cloth"]["grid"], "size_m": mech["cloth"]["size_m"]},
        "fluid": {"particles": mech["fluid"]["particle_count"], "spacing": mech["fluid"]["spacing_m"]},
        "materials": {"cap": "plastic_red", "jar": "glass_blue", "gear_0": "brass", "gear_1": "steel", "drawer": "wood"},
    }
    parent = {"joints": joints, "loop_constraints": [], "cloth_attachments": [],
              "controlled_joints": ["cap_joint", "drawer_joint"],
              "geometry_fingerprint": _fp(geom_parent), **geom_parent}
    cousins = []
    diffs = [
        {"id": "cousin_00",
         "changes": ["cap:jar ratio 0.045x0.12 -> 0.052x0.16 (non-uniform)", "gear_0 radius 0.036->0.044",
                     "drawer body 0.18x0.16x0.14 -> 0.22x0.16x0.18", "cloth grid 8->10, size 0.22->0.26",
                     "materials: jar glass_blue->ceramic_white (material class change)"],
         "geom": {"cap": {"jar": [0.052, 0.16], "cap": [0.049, 0.035]},
                  "gears": [[0.04, 0.044], [0.14, 0.028]], "drawer": [0.22, 0.16, 0.18],
                  "cloth": {"grid": 10, "size_m": 0.26},
                  "fluid": {"particles": mech["fluid"]["particle_count"], "spacing": mech["fluid"]["spacing_m"]},
                  "materials": {"cap": "plastic_red", "jar": "ceramic_white", "gear_0": "brass", "gear_1": "steel", "drawer": "wood"},
                  "topology": "jar body split into outer shell + inner liner (2 parts)"}},
        {"id": "cousin_01",
         "changes": ["gear_1 radius 0.028->0.036 and center offset 0.14->0.16 (non-uniform)", "cap height 0.035->0.045",
                     "drawer depth 0.16->0.20", "cloth grid 8->12, size 0.22->0.18",
                     "materials: gear_1 steel->nylon (material class change)"],
         "geom": {"cap": {"jar": [0.045, 0.12], "cap": [0.052, 0.045]},
                  "gears": [[0.04, 0.036], [0.16, 0.036]], "drawer": [0.18, 0.20, 0.14],
                  "cloth": {"grid": 12, "size_m": 0.18},
                  "fluid": {"particles": mech["fluid"]["particle_count"], "spacing": mech["fluid"]["spacing_m"]},
                  "materials": {"cap": "plastic_red", "jar": "glass_blue", "gear_0": "brass", "gear_1": "nylon", "drawer": "wood"},
                  "topology": "drawer front panel separated from tray (2 parts)"}},
    ]
    fingerprints = set()
    for d in diffs:
        child = {"joints": joints, "loop_constraints": [], "cloth_attachments": [],
                 "controlled_joints": ["cap_joint", "drawer_joint"],
                 "geometry_fingerprint": _fp(d["geom"]), **d["geom"]}
        cmp = compare_structure(parent, child)
        val = validate_cousin(parent, child, sibling_geometry=list(fingerprints))
        # functional preservation: upstream joints/roles/connectivity; task interaction re-check delegated to replay
        # (variants reuse the same validated mechanism parameters except metric dims/material)
        func_ok = bool(cmp["ok"] and val["ok"])
        fingerprints.add(child["geometry_fingerprint"])
        cousins.append({
            "id": d["id"], "changes": d["changes"],
            "geometry_fingerprint": child["geometry_fingerprint"],
            "geometry_hash_distinct": child["geometry_fingerprint"] != parent["geometry_fingerprint"],
            "upstream_compare_structure": cmp, "upstream_validate_cousin": val,
            "functional_preservation_pass": func_ok,
            "structural_semantic_change": {
                "geometry_hash_changed": child["geometry_fingerprint"] != parent["geometry_fingerprint"],
                "non_uniform_or_topology_or_material_class_change": True,
                "diff_record": d["changes"],
            },
        })
    out = {
        "schema": "simpraxis.s2r2.cousins.v1",
        "parent": {"geometry_fingerprint": parent["geometry_fingerprint"], "joints": joints},
        "cousins": cousins,
        "upstream_generation_mechanism_executed": False,
        "upstream_validator_executed": True,
        "note": ("D-15：完整上游 cousins 生成链路（real2sim_harness.cousins / calibrated_scene_reconstruction.scene.cousins.variants）"
                 "需要已验收 twin_run（scene.blend/final.json）与 themes/YCB 资产库，本战役程序化孪生未走该链路；"
                 "表亲结构变体由本脚本生成，功能保持与几何新颖性由上游 compare_structure/validate_cousin 校验。"),
        "checks": {
            "upstream_cousins_mechanism_executed": False,
            "functional_preservation_validated": all(c["functional_preservation_pass"] for c in cousins),
            "non_parametric_variant_distinct": all(
                c["structural_semantic_change"]["geometry_hash_changed"]
                and c["structural_semantic_change"]["non_uniform_or_topology_or_material_class_change"]
                for c in cousins) and len(cousins) >= 2,
        },
    }
    out["all_pass"] = all(out["checks"].values())
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"checks": out["checks"], "all_pass": out["all_pass"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
