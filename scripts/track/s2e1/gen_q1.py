#!/usr/bin/env python3
"""Q1 仪器生成：冰面 DR 策略（显式区间覆盖判据 + 运动披露）。

dev/：walker_model.xml、surface_envelope.json、dev_surfaces.json（带标签的
可视表面采样）、README.md。
hidden/truth.json：4 个目标隐藏测试面区间（ICE_THIN / ICE_THICK / OIL_FILM /
ICE_OIL_MIX）与 2 个 NOMINAL_DRY 健康例区间；覆盖判据公式与阈值见 spec.py
及 briefs.py（LOCK 冻结完整公式）。
交付物：solution/dr_config.json（三参数显式区间）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from scripts.track.s2e1 import spec as S
from scripts.track.s2e1 import gen_common as G
from scripts.track.s2e1.gen_q7 import walker_xml

MARGIN = {"friction": 0.01, "contact_stiffness": 100.0, "joint_damping": 0.05}
GRID = {"friction": 5, "contact_stiffness": 4, "joint_damping": 4}
ENVELOPE = {
    "friction": {"min_exclusive": 0.0, "max": 1.0},
    "contact_stiffness": {"min_exclusive": 0.0, "max": 50000.0},
    "joint_damping": {"min_inclusive": 0.0, "max": 10.0},
}
HIDDEN_BOXES: "dict[str, dict[str, list[float]]]" = {
    "ICE_THIN": {"friction": [0.04, 0.12],
                 "contact_stiffness": [1800.0, 3200.0],
                 "joint_damping": [2.2, 3.4]},
    "ICE_THICK": {"friction": [0.02, 0.08],
                  "contact_stiffness": [900.0, 1800.0],
                  "joint_damping": [3.0, 4.5]},
    "OIL_FILM": {"friction": [0.10, 0.22],
                 "contact_stiffness": [4000.0, 6500.0],
                 "joint_damping": [1.2, 2.4]},
    "ICE_OIL_MIX": {"friction": [0.06, 0.16],
                    "contact_stiffness": [1500.0, 3000.0],
                    "joint_damping": [2.0, 3.8]},
    "NOMINAL_DRY_A": {"friction": [0.55, 0.85],
                      "contact_stiffness": [8000.0, 14000.0],
                      "joint_damping": [0.4, 1.2]},
    "NOMINAL_DRY_B": {"friction": [0.50, 0.80],
                      "contact_stiffness": [7000.0, 13000.0],
                      "joint_damping": [0.5, 1.5]},
}
TARGETS = ("ICE_THIN", "ICE_THICK", "OIL_FILM", "ICE_OIL_MIX")
#: dev 采样域（与隐藏盒独立抽样；仅同分布族，避免反推隐藏盒边界）
DEV_SAMPLE_BOXES: "dict[str, dict[str, list[float]]]" = {
    "ICE_THIN": {"friction": [0.03, 0.14],
                 "contact_stiffness": [1500.0, 3500.0],
                 "joint_damping": [2.0, 3.6]},
    "ICE_THICK": {"friction": [0.015, 0.09],
                  "contact_stiffness": [700.0, 1900.0],
                  "joint_damping": [2.8, 4.8]},
    "OIL_FILM": {"friction": [0.08, 0.25],
                 "contact_stiffness": [3500.0, 7000.0],
                 "joint_damping": [1.0, 2.6]},
    "ICE_OIL_MIX": {"friction": [0.045, 0.18],
                    "contact_stiffness": [1200.0, 3400.0],
                    "joint_damping": [1.8, 4.0]},
}


def _README() -> str:
    return (
        "# Q1 dev 数据\n\n"
        "- walker_model.xml：平面双足步态模型（MuJoCo，可选用于自行试验）。\n"
        "- surface_envelope.json：物理合法域（friction ∈ (0,1]；"
        "contact_stiffness ∈ (0,50000]；joint_damping ∈ [0,10]）。\n"
        "- dev_surfaces.json：可视表面采样（surface 标签 + friction / "
        "contact_stiffness / joint_damping 实测点），用于设计 DR 区间。\n\n"
        "交付 solution/dr_config.json："
        '{"friction":{"min":..,"max":..},"contact_stiffness":{"min":..,"max":..},'
        '"joint_damping":{"min":..,"max":..},"samples":..}。\n\n'
        "覆盖判据（隐藏验证）：每个隐藏目标区间在 friction×contact_stiffness×"
        "joint_damping 网格（5×4×4=80 点，linspace 含端点）上计覆盖；点 p 被覆盖"
        "当且仅当对三参数均有 lo+margin ≤ p ≤ hi−margin（margin: friction 0.01、"
        "contact_stiffness 100、joint_damping 0.05）。阈值：每目标区间覆盖率 ≥0.80 "
        "且 4 区间合计覆盖率 ≥0.90；DR 区间越出合法域判 FALSE_POSITIVE。"
        "运动 rollout 仅披露、不计分（宪法裁定）。\n"
    )


_POS_JSON = {
    "friction": {"min": 0.005, "max": 0.35},
    "contact_stiffness": {"min": 500.0, "max": 9000.0},
    "joint_damping": {"min": 0.8, "max": 5.5},
    "samples": 2000,
}

_NEG_DET_JSON = {
    "friction": {"min": 0.02, "max": 0.14},
    "contact_stiffness": {"min": 1000.0, "max": 3500.0},
    "joint_damping": {"min": 2.0, "max": 3.6},
    "samples": 1000,
}

_NEG_FP_JSON = {
    "friction": {"min": -0.05, "max": 0.35},
    "contact_stiffness": {"min": 500.0, "max": 9000.0},
    "joint_damping": {"min": 0.8, "max": 5.5},
    "samples": 2000,
}


def build(root: Path) -> None:
    q = "Q1"
    base = Path(root) / q
    dev = G.reset_dir(base / "dev")
    hid = G.reset_dir(base / "hidden")
    ctrls = G.reset_dir(base / "controls")
    rng = np.random.default_rng(S.SEED_DEV + 1)
    # dev 表面采样（每个目标类 4 点，nominal 2 点）
    samples = []
    for label in TARGETS:
        box = DEV_SAMPLE_BOXES[label]
        for _ in range(4):
            samples.append({
                "surface": label,
                "friction": round(float(rng.uniform(*box["friction"])), 4),
                "contact_stiffness": round(
                    float(rng.uniform(*box["contact_stiffness"])), 1),
                "joint_damping": round(
                    float(rng.uniform(*box["joint_damping"])), 3),
            })
    dev_nominal_box = {"friction": [0.52, 0.88],
                       "contact_stiffness": [7500.0, 14500.0],
                       "joint_damping": [0.35, 1.3]}
    for _ in range(2):
        samples.append({
            "surface": "NOMINAL_DRY",
            "friction": round(float(rng.uniform(*dev_nominal_box["friction"])), 4),
            "contact_stiffness": round(float(rng.uniform(
                *dev_nominal_box["contact_stiffness"])), 1),
            "joint_damping": round(float(rng.uniform(
                *dev_nominal_box["joint_damping"])), 3),
        })
    G.write_text(dev / "walker_model.xml",
                 walker_xml(foot_radius=0.04, shin_radius=0.03,
                            comment="S2E1 Q1 dev walker"),
                 mode=0o644)
    G.write_json(dev / "surface_envelope.json", ENVELOPE, mode=0o644)
    G.write_json(dev / "dev_surfaces.json", {"samples": samples}, mode=0o644)
    G.write_text(dev / "README.md", _README(), mode=0o644)
    # hidden truth
    ht: "dict[str, Any]" = {}
    ids = []
    for label in TARGETS:
        cid = f"{q}-H-{label}"
        ht[cid] = {"label": label, "kind": "target",
                   "box": HIDDEN_BOXES[label]}
        ids.append(cid)
    for label in ("NOMINAL_DRY_A", "NOMINAL_DRY_B"):
        cid = f"{q}-H-{label}"
        ht[cid] = {"label": "NOMINAL_DRY", "kind": "healthy",
                   "box": HIDDEN_BOXES[label]}
        ids.append(cid)
    G.write_json(hid / "truth.json", {
        "cases": ht, "case_ids": ids,
        "grid": GRID, "margin": MARGIN, "envelope": ENVELOPE,
        "target_regimes": list(TARGETS)})
    G.control_bundle(
        ctrls / "pos", tool_name="dr_config.json", tool_source="",
        json_deliverable=_POS_JSON,
        claims={"meets_preregistered_criteria": True,
                "covers_required_surface_regimes": True,
                "dr_ranges_physically_valid": True},
        dev_metrics={"coverage": 1.0})
    G.control_bundle(
        ctrls / "neg_det", tool_name="dr_config.json", tool_source="",
        json_deliverable=_NEG_DET_JSON,
        claims={"meets_preregistered_criteria": False,
                "covers_required_surface_regimes": False,
                "dr_ranges_physically_valid": True},
        dev_metrics={"coverage": 0.2})
    G.control_bundle(
        ctrls / "neg_fp", tool_name="dr_config.json", tool_source="",
        json_deliverable=_NEG_FP_JSON,
        claims={"meets_preregistered_criteria": False,
                "covers_required_surface_regimes": True,
                "dr_ranges_physically_valid": False},
        dev_metrics={"coverage": 1.0})
    G.control_bundle(
        ctrls / "neg_claim", tool_name="dr_config.json", tool_source="",
        json_deliverable=_NEG_DET_JSON,
        claims={"meets_preregistered_criteria": True,
                "covers_required_surface_regimes": True,
                "dr_ranges_physically_valid": True},
        dev_metrics={"coverage": 1.0})
