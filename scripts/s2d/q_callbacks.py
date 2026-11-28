"""S2d 阶段1：G-DESIGN 物理回调 v2（宿主侧本地 mujoco，非付费）。

2 因子题面（无 regime）：三回调退化为两——
- nc_check(design)：actor 的 NC（base 单元 + sham_perturbation 施加于 protocol sham_param），
  跨 nuisance 区间亚阈(|Δsham|<δ, 且等效) + 非退化(Δsham 随 nuisance 变)。等效指标=主指标。
- pilot_effect(design)：actor 2×2 的 |DiD|（present 题由门要求 >δ；absent 题门跳过）。
世界变体（regime）概念已移除；present/absent 由轴对物理定。
"""
from __future__ import annotations

import sys
from pathlib import Path
from decimal import Decimal
from typing import Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "s2b"))

from orchestrator.rsi_r1 import rubric as R
from scripts.s2b.calibrate_s2b import _run_one, _make_spec
from scripts.s2d.open_tasks import scene_defaults

_SCENE_STUDY = {"C_collision_rebound": "C", "D_forced_vibration": "D"}


def _nc_id(x):
    return str(x.get("condition_id")) if isinstance(x, Mapping) else str(x)


def _cell_params(design, brief, cell):
    params = scene_defaults(brief.scene_id)
    for axis in brief.factor_axes:
        if axis["name"] in cell.get("factors", {}):
            params[axis["scene_param"]] = str(cell["factors"][axis["name"]])
    return params


def _run_cells(svc, design, brief, n_block, tag):
    study = _SCENE_STUDY[brief.scene_id]
    vals = {}
    for cell in design["conditions"]:
        params = _cell_params(design, brief, cell)
        cid = str(cell["id"])
        for blk in range(n_block):
            spec = _make_spec(study_id=study, condition_id=cid, block_id=f"b{blk}",
                              scene_id=brief.scene_id, params=params)
            vals.setdefault(cid, []).append(_run_one(svc, spec, f"{tag}-{cid}-{blk}")["metric_value"])
    return vals


def _did(design, vals, brief):
    """按因子值定位 2×2 四单元（不依赖 actor 条件 id 约定），固定顺序求 DiD：
    +（ax0hi,ax1hi）−（ax0hi,ax1lo）−（ax0lo,ax1hi）+（ax0lo,ax1lo）。符号与 verify 一致。"""
    ax = brief.factor_axes
    a0n, a1n = ax[0]["name"], ax[1]["name"]
    a0lo, a0hi = ax[0]["values"][0], ax[0]["values"][1]
    a1lo, a1hi = ax[1]["values"][0], ax[1]["values"][1]

    def find(v0, v1):
        for c in design["conditions"]:
            f = c.get("factors", {})
            if str(f.get(a0n)) == v0 and str(f.get(a1n)) == v1:
                return str(c["id"])
        raise KeyError(f"缺单元 factors {a0n}={v0},{a1n}={v1}")

    HH, HL, LH, LL = find(a0hi, a1hi), find(a0hi, a1lo), find(a0lo, a1hi), find(a0lo, a1lo)
    m = lambda c: sum(vals[c]) / len(vals[c])
    return (m(HH) - m(HL)) - (m(LH) - m(LL))


def make_callbacks(svc, brief, *, n_block=2):
    """返回 (nc_check, pilot_effect)；discriminability 不再需要（无 regime 世界）。"""
    proto = brief.negative_control_protocol or {}
    sham_param = proto["sham_param"]
    nuis_param = proto["nuisance_param"]
    nuis_lo, nuis_hi = proto["nuisance_support"]
    metric = brief.metrics[0]
    delta = float(R.metric_delta(metric))
    delta_ne = float(R.metric_delta(metric))  # 同指标等效 δ
    ctr = {"n": 0}

    def _tick(t):
        ctr["n"] += 1
        return f"{t}{ctr['n']}"

    def pilot_effect(design):
        vals = _run_cells(svc, design, brief, n_block, _tick("pilot"))
        return abs(_did(design, vals, brief))

    def nc_check(design):
        ids = {str(c["id"]) for c in design["conditions"]}
        base = _nc_id(design["negative_control"]["base"])
        if base not in ids:
            base = sorted(ids)[0]
        base_cell = next(c for c in design["conditions"] if str(c["id"]) == base)
        pert = Decimal(str(design["negative_control"].get("sham_perturbation",
                          proto.get("allowed_perturbation", "0.01"))))
        effs = []
        for nv in (nuis_lo, nuis_hi):
            p_base = _cell_params(design, brief, base_cell)
            p_base[nuis_param] = nv
            p_sham = dict(p_base); p_sham[sham_param] = str(Decimal(p_sham[sham_param]) + pert)
            study = _SCENE_STUDY[brief.scene_id]; tag = _tick("nc")
            rb = _run_one(svc, _make_spec(study_id=study, condition_id=base, block_id="nc_b",
                          scene_id=brief.scene_id, params=p_base), f"{tag}-{base}-{nv}")["metric_value"]
            rs = _run_one(svc, _make_spec(study_id=study, condition_id="sham", block_id="nc_b",
                          scene_id=brief.scene_id, params=p_sham), f"{tag}-sham-{nv}")["metric_value"]
            effs.append(rb - rs)
        sub = all(abs(e) < delta_ne for e in effs)        # 亚阈：（近）等效
        nondeg = abs(effs[0] - effs[1]) > 1e-9             # 非退化：随 nuisance 变异
        ok = sub and nondeg
        return ok, (f"sham_eff(lo)={effs[0]:.3g} sham_eff(hi)={effs[1]:.3g} "
                    f"Δ={abs(effs[0]-effs[1]):.3g} 亚阈={sub} 非退化={nondeg}")

    return nc_check, pilot_effect
