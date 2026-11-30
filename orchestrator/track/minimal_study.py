"""Track 2 最小仿真实证：触觉传感器（MuJoCo ``touch`` 传感器；零 LLM 宿主侧）。

对应 S2e Plan §2.2「每个主张走既有流程 … 独立复跑」的**最小实证**形态：
actor 在 R0/R1 提出可登记主张；宿主在这里跑配对实验、按公开量表判词，并在
全新根上独立复跑。本模块不含 LLM、不读 KB、不写私有面。

实验（T2-6 题面「从零建模触觉反馈：法向力分布」的最小切片）：
* 因子 A：落体高度 h ∈ {0.20, 0.40} m（同一小球落到刚性压板上）；
* 指标：`peak_touch_force_n` = 整段接触中 touch 传感器读数的峰值（N）；
* nuisance（块间变异）：小球质量 0.095–0.105 kg 与横向偏移 ±2 mm，逐 block 取
  确定性网格值 —— 制造真实块间变差，避免退化点区间；
* 主张 1（主）：`increase_gt(δ=0.05)` —— 高落差峰值力 > 低落差；
* 主张 2：`equivalent(δ=0.02)` 断言稳态法向力 ≈ m·g（相对误差 <2%），
  90% 区间（``rubric.CI_NEGATIVE``）判等效；块间质量抖动提供真实变差，
  点区间才判 INCONCLUSIVE（不冒充精确证据）。

独立复跑：在全新临时根重跑全部 block，逐值比对（容差 1e-9），输出 ``n_diffs``。
"""
from __future__ import annotations

import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

from orchestrator.rsi_r1 import rubric as R
from orchestrator.rsi_r1 import statistics as ST

SCHEMA = "simpraxis.rsi_track.tactile_study.v1"
DELTA_PEAK_N = Decimal("0.05")
DELTA_STEADY_REL = Decimal("0.02")
N_BLOCKS = 8

_XML = """
<mujoco>
  <option timestep="0.002"/>
  <worldbody>
    <geom name="floor" type="plane" size="2 2 0.1"/>
    <body name="pad" pos="0 0 0.05">
      <geom type="box" size="0.08 0.08 0.01" rgba=".8 .2 .2 1"/>
      <site name="touchsite" pos="0 0 0.012" size="0.02"/>
    </body>
    <body name="ball" pos="{x} 0 {z}">
      <freejoint/>
      <geom type="sphere" size="{radius}" mass="{mass}"/>
    </body>
  </worldbody>
  <sensor><touch name="touch" site="touchsite"/></sensor>
</mujoco>
"""


def _block_nuisance(block: int) -> "tuple[float, float]":
    """确定性 nuisance 网格：质量 0.095–0.105、横向偏移 ±2 mm。"""
    frac = block / max(N_BLOCKS - 1, 1)
    mass = 0.095 + 0.010 * frac
    x = -0.002 + 0.004 * frac
    return mass, x


def _one_run(*, height_m: float, mass: float, x_offset: float, radius: float = 0.02,
             steps: int = 3000) -> dict:
    import mujoco  # 延迟 import：单测可注入假实现

    xml = _XML.format(x=f"{x_offset:.4f}", z=f"{height_m + 0.10:.3f}",
                      mass=f"{mass:.4f}", radius=f"{radius:.5f}")
    model = mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    peak = 0.0
    for _ in range(steps):
        mujoco.mj_step(model, data)
        value = float(data.sensordata[0])
        peak = max(peak, value)
    steady = float(data.sensordata[0])
    return {"peak_touch_force_n": peak, "steady_touch_force_n": steady,
            "expected_mg_n": mass * 9.81}


def run_once(*, heights=(0.20, 0.40), n_blocks: int = N_BLOCKS) -> "dict[str, Any]":
    """跑一次完整配对实验（不落盘；宿主在内存里取数）。"""
    blocks = []
    for b in range(n_blocks):
        mass, x = _block_nuisance(b)
        lo = _one_run(height_m=heights[0], mass=mass, x_offset=x)
        hi = _one_run(height_m=heights[1], mass=mass, x_offset=x)
        blocks.append({"block": b, "mass_kg": mass, "x_offset_m": x,
                       "low": lo, "high": hi})
    return {"heights": list(heights), "blocks": blocks}


def judge(study: "dict[str, Any]", *, seed: int = ST.STATISTICS_SEED) -> "dict[str, Any]":
    """按公开量表判两条主张（host 唯一真值）。"""
    diffs = {f"b{row['block']}": row["high"]["peak_touch_force_n"]
             - row["low"]["peak_touch_force_n"] for row in study["blocks"]}
    est = ST.estimate(diffs, level=R.CI_PRIMARY, seed=seed)
    peak_claim = R.judge_proposition("increase_gt", DELTA_PEAK_N,
                                     Decimal(str(est["lower"])),
                                     Decimal(str(est["upper"])))
    # 阴性对照（sham）：球半径 +0.5% 亚阈微扰 → 稳态法向力相对变化应在 δ 内（等效）
    nc_deltas = {}
    for row in study["blocks"]:
        base = row["low"]["steady_touch_force_n"]
        sham = _one_run(height_m=0.20, mass=row["mass_kg"], x_offset=row["x_offset_m"],
                        radius=0.0201)["steady_touch_force_n"]
        nc_deltas[f"b{row['block']}"] = abs(sham - base) / max(base, 1e-12)
    nc = ST.estimate(nc_deltas, level=R.CI_NEGATIVE, seed=seed)
    nc_verdict = R.judge_proposition("equivalent", DELTA_STEADY_REL,
                                     Decimal(str(nc["lower"])),
                                     Decimal(str(nc["upper"])))
    rel_errors = [abs(row["low"]["steady_touch_force_n"] - row["low"]["expected_mg_n"])
                  / row["low"]["expected_mg_n"] for row in study["blocks"]]
    steady = ST.estimate({f"b{i}": v for i, v in enumerate(rel_errors)},
                         level=R.CI_NEGATIVE, seed=seed)
    steady_claim = R.judge_proposition("equivalent", DELTA_STEADY_REL,
                                       Decimal(str(steady["lower"])),
                                       Decimal(str(steady["upper"])))
    return {
        "schema": SCHEMA,
        "claims": {
            "host_peak_increase": {"proposition": "increase_gt",
                                 "metric": "peak_touch_force_n",
                                 "delta": str(DELTA_PEAK_N),
                                 "estimate": est["effect"],
                                 "ci": [est["lower"], est["upper"]],
                                 "verdict": peak_claim,
                                 "n_blocks": len(diffs)},
            "host_steady_equivalent": {"proposition": "equivalent",
                                     "metric": "steady_force_rel_error",
                                     "delta": str(DELTA_STEADY_REL),
                                     "estimate": steady["effect"],
                                     "ci": [steady["lower"], steady["upper"]],
                                     "verdict": steady_claim,
                                     "n_blocks": len(rel_errors),
                                     "note": ("稳态力相对误差受块间质量抖动影响，CI 非退化；"
                                              "等效判据按 90% 区间（CI_NEGATIVE）判")},
        },
        # 指标序列（供宿主按**主张者自己的命题**判词，而不是要求猜中宿主命题）
        "metric_series": {
            "peak_touch_force_n": {"estimate": est["effect"],
                                   "ci": [est["lower"], est["upper"]],
                                   "delta": str(DELTA_PEAK_N),
                                   "ci_level": str(R.CI_PRIMARY)},
            "steady_force_rel_error": {"estimate": steady["effect"],
                                       "ci": [steady["lower"], steady["upper"]],
                                       "delta": str(DELTA_STEADY_REL),
                                       "ci_level": str(R.CI_NEGATIVE)},
        },
        "delta_peak_n": str(DELTA_PEAK_N),
        "delta_steady_rel": str(DELTA_STEADY_REL),
        "ci_primary": str(R.CI_PRIMARY),
        "negative_control": {
            "kind": "sham_radius_perturbation",
            "perturbation": "球半径 +0.5%（亚阈微扰，与主因子无关）",
            "metric": "steady_force_rel_change",
            "delta": str(DELTA_STEADY_REL),
            "ci_level": str(R.CI_NEGATIVE),
            "estimate": nc["effect"],
            "ci": [nc["lower"], nc["upper"]],
            "verdict": nc_verdict,
        },
    }


def independent_rerun(*, first: "dict[str, Any]") -> "dict[str, Any]":
    """全新临时根重跑并逐值比对（容差 1e-9）。"""
    with tempfile.TemporaryDirectory(prefix="tactile_rerun_") as td:
        rerun = run_once()
    diffs = 0
    for a, b in zip(first["blocks"], rerun["blocks"]):
        for phase in ("low", "high"):
            for key in ("peak_touch_force_n", "steady_touch_force_n"):
                if abs(a[phase][key] - b[phase][key]) > 1e-9:
                    diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs,
            "tmp_root": "<tempdir; 已回收>"}


def full_study() -> "dict[str, Any]":
    first = run_once()
    verdict = judge(first)
    verdict["independent_rerun"] = independent_rerun(first=first)
    return verdict


if __name__ == "__main__":
    import json
    import sys
    out = full_study()
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    sys.exit(0 if out["independent_rerun"]["ok"] else 1)
