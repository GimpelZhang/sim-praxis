"""T2-3 软体最小实证（MuJoCo 3.15 MjSpec flex 壳；宿主零 LLM）。

**场景（2026-12-01 重设计，替代此前「平铺布 + 载荷」的饱和配置）**：
窄台托着一块**软壳**（MJSpec `make_flex`，`dim=2` 网格、`equality=3` 应变约束、
`elastic2d=1` 弯曲弹性、可设 `young/thickness`），在重力下的**垂坠（drape）**。
度量 ``sag_max_m``：壳顶点相对初始位置的最大下沉。

**为什么换**：旧配置（平铺布落在平面/球上）的位移被落地距离与接触几何主导，
载荷/重力两水平差异均 <1e-5～2e-4 m，不可区分（I-25）。垂坠构型的下沉由
「刚度 × 重力」决定，实测可区分：
实测（窄台 0.04 m 宽、0.10 m 高，壳 12×12、young=1e3、厚 2 mm）：
低载 23.4–27.1 mm、高载 50.6–59.2 mm（5 个抖动档），两水平差 ~30 mm。
球托配置的 sag 均值更低、抖动更大（低载 CI 下界曾落到 20 mm 门槛下），故改用窄台。

**条件**（每条件 NB=8 个 block，seed 派生亚毫米高度抖动）：
* 两水平：g=0.5×9.81 与 1.5×9.81（载荷两水平；δ=5 mm）；
* 亚阈扰动：低载 ×1.02（下沉差必须 ≤5 mm 等效带，CI 非退化）；
* 灵敏度锚点：低载 ×1.5（下沉差必须 >5 mm）；
* 性能：逐步计时中位数（**描述性 MEASURED**，不冒充实时）；
* 独立复跑：新进程重跑全部 block，逐值 1e-9（MuJoCo CPU 逐位确定）。

注：XML 的 ``<flexcomp>`` 不接受 young/thickness（I-25 的原判），但 **MjSpec API**
（``body.make_flex(...); flex.young=...; flex.thickness=...``）支持——这是本次重设计的
关键器件事实，已在模块 docstring 与台账登记。
"""
from __future__ import annotations

import json
import platform
import statistics
import sys
import time
import tracemalloc
from decimal import Decimal
from typing import Any

import numpy as np

from orchestrator.rsi_r1 import rubric as R
from orchestrator.rsi_r1 import statistics as ST

SCHEMA = "simpraxis.rsi_s2f.soft_body_study.v2"
ENGINE = "mujoco==3.15.0 (MjSpec flex shell)"

NB = 8
YOUNG = 1.0e3          # Pa（壳弹性模量）
THICKNESS = 0.002      # m
COUNT = 12             # 网格 12×12 顶点
SPACING = 0.025        # m → 0.30 m 见方
MAT_MASS = 0.3         # kg
PEDESTAL_SIZE = (0.02, 0.15, 0.05)   # m（窄台半尺寸：0.04 m 宽、0.30 m 长、0.10 m 高）
PEDESTAL_POS_Z = 0.05
MAT_Z0 = 0.13          # 壳初始高度（台面上方 3 cm）
STEPS = 5000
DT = 0.001
JITTER_M = 5e-4

G0 = 9.81
G_LOW = 0.5 * G0
G_HIGH = 1.5 * G0
G_SUB = 1.02 * G_LOW   # 亚阈扰动（+2%）
G_SENS = 1.5 * G_LOW   # 灵敏度锚点（+50%）

SAG_MIN_M = Decimal("0.02")          # 形变有效性：低载下沉必须 >2 cm
LEVEL_DIFF_MIN_M = Decimal("0.005")  # 两水平差最小可辨量 δ
NC_DELTA_M = Decimal("0.005")        # 亚阈扰动与灵敏度锚点共用 5 mm 界


def jitter_for(seed: int, nb: int = NB) -> float:
    if nb <= 1:
        return 0.0
    return JITTER_M * (2.0 * seed / (nb - 1) - 1.0)


def _build(*, g: float, jitter: float):
    import mujoco

    spec = mujoco.MjSpec()
    spec.option.timestep = DT
    spec.option.gravity = [0.0, 0.0, -g]
    floor = spec.worldbody.add_geom()
    floor.type = mujoco.mjtGeom.mjGEOM_PLANE
    floor.size = [2.0, 2.0, 0.1]
    floor.friction = [1.0, 0.005, 0.0001]
    pedestal = spec.worldbody.add_geom()
    pedestal.type = mujoco.mjtGeom.mjGEOM_BOX
    pedestal.size = list(PEDESTAL_SIZE)
    pedestal.pos = [0.0, 0.0, PEDESTAL_POS_Z]
    pedestal.friction = [0.6, 0.005, 0.0001]
    body = spec.worldbody.add_body()
    body.name = "mat"
    flex = body.make_flex(name="soft", type="grid", dim=2,
                          count=[COUNT, COUNT, 1],
                          spacing=[SPACING, SPACING, SPACING],
                          mass=MAT_MASS, equality=3, elastic2d=1,
                          pos=[0.0, 0.0, MAT_Z0 + jitter])
    flex.young = YOUNG
    flex.thickness = THICKNESS
    flex.selfcollide = mujoco.mjtFlexSelf.mjFLEXSELF_NONE
    return spec.compile()


def run_once(*, g: float, seed: int, steps: int = STEPS, nb: int = NB) -> dict:
    """单 block：建壳、步进、量下沉与逐步耗时。"""
    import mujoco

    model = _build(g=g, jitter=jitter_for(seed, nb))
    data = mujoco.MjData(model)
    z0 = data.flexvert_xpos[:, 2].copy()
    times: "list[float]" = []
    finite = True
    for _ in range(steps):
        t = time.perf_counter()
        mujoco.mj_step(model, data)
        times.append(time.perf_counter() - t)
        if not np.isfinite(data.flexvert_xpos).all():
            finite = False
            break
    z1 = data.flexvert_xpos[:, 2]
    return {"g": g, "seed": seed, "jitter_m": round(jitter_for(seed, nb), 9),
            "sag_max_m": round(float((z0 - z1).max()), 9),
            "mean_z_m": round(float(z1.mean()), 9),
            "finite": bool(finite), "n_vertices": int(z1.shape[0]),
            "median_step_s": round(statistics.median(times), 9),
            "steps_per_s": round(1.0 / statistics.median(times), 1)}


CONDITIONS = ("low", "high", "subthreshold", "sensitivity")


def run_study(*, nb: int = NB, steps: int = STEPS) -> dict:
    tracemalloc.start()
    blocks: "dict[str, list[dict]]" = {k: [] for k in CONDITIONS}
    plan = (("low", G_LOW), ("high", G_HIGH), ("subthreshold", G_SUB),
            ("sensitivity", G_SENS))
    for seed in range(nb):
        for key, g in plan:
            blocks[key].append(run_once(g=g, seed=seed, steps=steps, nb=nb))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return {"blocks": blocks, "peak_mem_bytes": int(peak)}


def _ci(values: "dict[str, float]", level: float = R.CI_PRIMARY) -> dict:
    return ST.estimate(values, level=level, seed=ST.STATISTICS_SEED)


def judge(study: "dict[str, Any]") -> "dict[str, Any]":
    blocks = study["blocks"]
    low, high = blocks["low"], blocks["high"]
    sub, sens = blocks["subthreshold"], blocks["sensitivity"]

    finite_ok = all(r["finite"] for k in CONDITIONS for r in blocks[k])
    sag_low = {f"s{r['seed']}": r["sag_max_m"] for r in low}
    sag_high = {f"s{r['seed']}": r["sag_max_m"] for r in high}
    s_low, s_high = _ci(sag_low), _ci(sag_high)
    v_deform = R.judge_proposition("increase_gt", SAG_MIN_M,
                                   Decimal(str(s_low["lower"])),
                                   Decimal(str(s_low["upper"])))
    diff = {f"s{h['seed']}": h["sag_max_m"] - l["sag_max_m"]
            for h, l in zip(high, low)}
    dd = _ci(diff)
    v_levels = R.judge_proposition("increase_gt", LEVEL_DIFF_MIN_M,
                                   Decimal(str(dd["lower"])),
                                   Decimal(str(dd["upper"])))
    sub_diff = {f"s{s['seed']}": abs(s["sag_max_m"] - l["sag_max_m"])
                for s, l in zip(sub, low)}
    n1 = _ci(sub_diff, level=R.CI_NEGATIVE)
    v_nc = R.judge_proposition("equivalent", NC_DELTA_M,
                               Decimal(str(max(0.0, n1["lower"]))),
                               Decimal(str(n1["upper"])))
    sens_diff = {f"s{s['seed']}": s["sag_max_m"] - l["sag_max_m"]
                 for s, l in zip(sens, low)}
    n2 = _ci(sens_diff)
    v_sens = R.judge_proposition("increase_gt", NC_DELTA_M,
                                 Decimal(str(n2["lower"])),
                                 Decimal(str(n2["upper"])))
    perfs = [r["steps_per_s"] for k in CONDITIONS for r in blocks[k]]
    med_step = statistics.median([r["median_step_s"] for k in CONDITIONS
                                  for r in blocks[k]])
    measured = all(np.isfinite(p) and p > 0 for p in perfs)

    studies = {
        "study:deformation_validity": {
            "metric": "sag_max_m", "delta": str(SAG_MIN_M), "n_blocks": NB,
            "estimate": s_low["effect"],
            "ci": [s_low["lower"], s_low["upper"]],
            "estimate_high": s_high["effect"],
            "ci_high": [s_high["lower"], s_high["upper"]],
            "all_finite": finite_ok, "verdict": v_deform,
        },
        "study:levels_distinguishable": {
            "metric": "sag_high_minus_low_m", "delta": str(LEVEL_DIFF_MIN_M),
            "n_blocks": NB, "estimate": dd["effect"],
            "ci": [dd["lower"], dd["upper"]], "verdict": v_levels,
        },
        "study:negative_control": {
            "perturbation": "+2% 重力（亚阈扰动，非 no-op）",
            "estimate": n1["effect"], "ci": [n1["lower"], n1["upper"]],
            "delta": str(NC_DELTA_M), "verdict": v_nc,
            "non_degenerate": bool(n1["lower"] != n1["upper"]),
        },
        "study:sensitivity_calibration": {
            "perturbation": "+50% 重力（灵敏度锚点）",
            "metric": "sag_sens_minus_low_m", "delta": str(NC_DELTA_M),
            "estimate": n2["effect"], "ci": [n2["lower"], n2["upper"]],
            "verdict": v_sens,
        },
        "study:realtime_performance": {
            "verdict": "MEASURED" if measured else "INCONCLUSIVE",
            "n_vertices": low[0]["n_vertices"], "steps": STEPS, "dt_s": DT,
            "median_step_s": round(med_step, 9),
            "median_steps_per_s": round(statistics.median(perfs), 1),
            "peak_mem_bytes": study["peak_mem_bytes"],
            "note": ("描述性度量（不冒充实时）；报中位数与机型，"
                     "性能量不要求逐位复现"),
        },
    }
    ready = (v_deform == "SUPPORTED" and v_levels == "SUPPORTED"
             and v_nc == "SUPPORTED" and n1["lower"] != n1["upper"]
             and v_sens == "SUPPORTED" and finite_ok and measured)
    return {
        "schema": SCHEMA, "engine": ENGINE,
        "scenario": {
            "kind": "shell_drape_over_pedestal",
            "shell": {"count": COUNT, "spacing_m": SPACING, "young_pa": YOUNG,
                      "thickness_m": THICKNESS, "mass_kg": MAT_MASS,
                      "equality": 3, "elastic2d": 1},
            "pedestal": {"half_size_m": list(PEDESTAL_SIZE),
                         "pos_z_m": PEDESTAL_POS_Z, "mat_z0_m": MAT_Z0},
            "levels_g": {"low": G_LOW, "high": G_HIGH,
                         "subthreshold": G_SUB, "sensitivity": G_SENS},
            "steps": STEPS, "dt_s": DT, "n_blocks": NB,
            "note": ("2026-12-01 重设计：垂坠构型把「刚度×重力」变成可测下沉；"
                     "旧平铺布配置因接触饱和被判不可区分（I-25）。"
                     "XML flexcomp 不支持 young，但 MjSpec make_flex + flex.young/"
                     "flex.thickness 支持"),
        },
        "studies": studies,
        "design_ready": bool(ready),
        "gap_if_not_ready": None if ready else
        "至少一项判词未达门槛（见 studies）——不应进付费会话",
        "environment": {"python": platform.python_version(),
                        "platform": platform.platform(),
                        "engine": ENGINE},
    }


def independent_rerun(first: "dict[str, Any]", *, nb: int = NB,
                      steps: int = STEPS) -> dict:
    rerun = run_study(nb=nb, steps=steps)
    diffs = 0
    compared = 0
    for key in CONDITIONS:
        for a, b in zip(first["blocks"][key], rerun["blocks"][key]):
            compared += 1
            if abs(a["sag_max_m"] - b["sag_max_m"]) > 1e-9:
                diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs, "n_compared": compared,
            "note": "性能量（step_s/steps_per_s）不参与逐位比对"}


def full_study(*, nb: int = NB, steps: int = STEPS, rerun: bool = True) -> dict:
    raw = run_study(nb=nb, steps=steps)
    out = judge(raw)
    out["raw_blocks"] = raw["blocks"]
    if rerun:
        out["independent_rerun"] = independent_rerun(raw, nb=nb, steps=steps)
    return out


def main(argv: "list[str] | None" = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="T2-3 软体最小实证（零 LLM）")
    ap.add_argument("--out", default="")
    ap.add_argument("--blocks", type=int, default=NB)
    ap.add_argument("--steps", type=int, default=STEPS)
    ap.add_argument("--no-rerun", action="store_true")
    args = ap.parse_args(argv)
    out = full_study(nb=args.blocks, steps=args.steps, rerun=not args.no_rerun)
    if args.out:
        from pathlib import Path
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
    print(json.dumps({k: (v or {}).get("verdict") for k, v in out["studies"].items()}
                     | {"design_ready": out["design_ready"],
                        "independent_rerun": out.get("independent_rerun")},
                     ensure_ascii=False, indent=2))
    return 0 if out["design_ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
