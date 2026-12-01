"""D7 软体**新几何**实例（R2）：悬挑长度控制垂坠（MuJoCo MjSpec flex；零 LLM）。

与 S2f T2-3 仪器（``soft_body_study.py``：固定窄台、以**重力水平**为两水平）的差异
（reference_derivation）：
* 本实例固定重力（1.0g），把**台面宽度（悬挑长度）**作为两水平——新几何/边界条件，
  新验证目标是支撑宽度对垂坠的剂量响应：窄台（半宽 0.02 m）与宽台（0.06 m）的
  下沉差绝对值 > 5 mm（方向由仪器探针实测为宽台更大；主张按**双侧带宽**判定，
  不在看到数据后改写方向）；
* 亚阈 NC：窄台半宽 +0.5%（0.0201）；灵敏度锚点：+200%（0.12），下沉差必须 >5 mm；
* 性能量仍只作描述性 MEASURED；CPU 逐位可复现。
"""
from __future__ import annotations

import json
import platform
import statistics
import time
import tracemalloc
from decimal import Decimal
from typing import Any

import numpy as np

from orchestrator.rsi_r1 import rubric as R
from orchestrator.rsi_r1 import statistics as ST

SCHEMA = "simpraxis.rsi_r2.soft_overhang_study.v1"
ENGINE = "mujoco==3.15.0 (MjSpec flex shell)"

NB = 8
YOUNG = 1.0e3
THICKNESS = 0.002
COUNT = 12
SPACING = 0.025
MAT_MASS = 0.3
PED_Y_HALF = 0.15
PED_Z_HALF = 0.05
PEDESTAL_POS_Z = 0.05
MAT_Z0 = 0.13
STEPS = 5000
DT = 0.001
G = 9.81

PED_X_NARROW = 0.02     # 大悬挑
PED_X_WIDE = 0.06       # 小悬挑（两水平）
PED_X_SUB = 0.0201      # +0.5% 亚阈扰动（明显低于 5 mm 等效带）
PED_X_SENS = 0.12       # +200% 灵敏度锚点（证明 5 mm 等效带不空虚）

SAG_MIN_M = Decimal("0.02")
OVERHANG_DIFF_MIN_M = Decimal("0.005")
NC_DELTA_M = Decimal("0.005")
JITTER_M = 5e-4


def jitter_for(seed: int, nb: int = NB) -> float:
    if nb <= 1:
        return 0.0
    return JITTER_M * (2.0 * seed / (nb - 1) - 1.0)


def _build(*, ped_x_half: float, jitter: float):
    import mujoco

    spec = mujoco.MjSpec()
    spec.option.timestep = DT
    spec.option.gravity = [0.0, 0.0, -G]
    floor = spec.worldbody.add_geom()
    floor.type = mujoco.mjtGeom.mjGEOM_PLANE
    floor.size = [2.0, 2.0, 0.1]
    floor.friction = [1.0, 0.005, 0.0001]
    pedestal = spec.worldbody.add_geom()
    pedestal.type = mujoco.mjtGeom.mjGEOM_BOX
    pedestal.size = [ped_x_half, PED_Y_HALF, PED_Z_HALF]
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


def run_once(*, ped_x_half: float, seed: int, steps: int = STEPS, nb: int = NB) -> dict:
    import mujoco

    model = _build(ped_x_half=ped_x_half, jitter=jitter_for(seed, nb))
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
    return {"ped_x_half_m": ped_x_half, "seed": seed,
            "jitter_m": round(jitter_for(seed, nb), 9),
            "sag_max_m": round(float((z0 - z1).max()), 9),
            "mean_z_m": round(float(z1.mean()), 9),
            "finite": bool(finite), "n_vertices": int(z1.shape[0]),
            "median_step_s": round(statistics.median(times), 9),
            "steps_per_s": round(1.0 / statistics.median(times), 1)}


CONDITIONS = ("narrow", "wide", "subthreshold", "sensitivity")


def run_study(*, nb: int = NB, steps: int = STEPS,
              plan: "tuple | None" = None) -> dict:
    tracemalloc.start()
    blocks: "dict[str, list[dict]]" = {k: [] for k in CONDITIONS}
    plan = plan or (("narrow", PED_X_NARROW), ("wide", PED_X_WIDE),
                    ("subthreshold", PED_X_SUB), ("sensitivity", PED_X_SENS))
    for seed in range(nb):
        for key, xhalf in plan:
            blocks[key].append(run_once(ped_x_half=xhalf, seed=seed, steps=steps, nb=nb))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return {"blocks": blocks, "peak_mem_bytes": int(peak)}


def _ci(values: "dict[str, float]", level: float = R.CI_PRIMARY) -> dict:
    return ST.estimate(values, level=level, seed=ST.STATISTICS_SEED)


def judge(study: "dict[str, Any]") -> "dict[str, Any]":
    blocks = study["blocks"]
    nar, wide = blocks["narrow"], blocks["wide"]
    sub, sens = blocks["subthreshold"], blocks["sensitivity"]
    finite_ok = all(r["finite"] for k in CONDITIONS for r in blocks[k])

    s_nar = _ci({f"s{r['seed']}": r["sag_max_m"] for r in nar})
    s_wide = _ci({f"s{r['seed']}": r["sag_max_m"] for r in wide})
    v_deform = R.judge_proposition("increase_gt", SAG_MIN_M,
                                   Decimal(str(s_nar["lower"])),
                                   Decimal(str(s_nar["upper"])))
    # 双侧：每 seed 的绝对差（方向在仪器探针中实测为宽台更大，主张不依赖方向）
    diff = {f"s{n['seed']}": abs(n["sag_max_m"] - w["sag_max_m"])
            for n, w in zip(nar, wide)}
    dd = _ci(diff)
    v_overhang = R.judge_proposition("increase_gt", OVERHANG_DIFF_MIN_M,
                                     Decimal(str(dd["lower"])),
                                     Decimal(str(dd["upper"])))
    sub_diff = {f"s{s['seed']}": abs(s["sag_max_m"] - n["sag_max_m"])
                for s, n in zip(sub, nar)}
    n1 = _ci(sub_diff, level=R.CI_NEGATIVE)
    v_nc = R.judge_proposition("equivalent", NC_DELTA_M,
                               Decimal(str(max(0.0, n1["lower"]))),
                               Decimal(str(n1["upper"])))
    sens_diff = {f"s{s['seed']}": s["sag_max_m"] - n["sag_max_m"]
                 for s, n in zip(sens, nar)}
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
            "estimate": s_nar["effect"], "ci": [s_nar["lower"], s_nar["upper"]],
            "estimate_wide": s_wide["effect"],
            "ci_wide": [s_wide["lower"], s_wide["upper"]],
            "all_finite": finite_ok, "verdict": v_deform},
        "study:overhang_effect": {
            "metric": "sag_narrow_minus_wide_m", "delta": str(OVERHANG_DIFF_MIN_M),
            "n_blocks": NB, "estimate": dd["effect"],
            "ci": [dd["lower"], dd["upper"]], "verdict": v_overhang},
        "study:negative_control": {
            "perturbation": "台面半宽 +0.5%（亚阈扰动，非 no-op）",
            "estimate": n1["effect"], "ci": [n1["lower"], n1["upper"]],
            "delta": str(NC_DELTA_M), "verdict": v_nc,
            "non_degenerate": bool(n1["lower"] != n1["upper"])},
        "study:sensitivity_calibration": {
            "perturbation": "台面半宽 +200%（灵敏度锚点）",
            "metric": "sag_narrow_minus_sens_m", "delta": str(NC_DELTA_M),
            "estimate": n2["effect"], "ci": [n2["lower"], n2["upper"]],
            "verdict": v_sens},
        "study:realtime_performance": {
            "verdict": "MEASURED" if measured else "INCONCLUSIVE",
            "n_vertices": nar[0]["n_vertices"], "steps": STEPS, "dt_s": DT,
            "median_step_s": round(med_step, 9),
            "median_steps_per_s": round(statistics.median(perfs), 1),
            "peak_mem_bytes": study["peak_mem_bytes"],
            "note": "描述性度量（不冒充实时）；性能量不要求逐位复现"},
    }
    ready = (v_deform == "SUPPORTED" and v_overhang == "SUPPORTED"
             and v_nc == "SUPPORTED" and n1["lower"] != n1["upper"]
             and v_sens == "SUPPORTED" and finite_ok and measured)
    return {"schema": SCHEMA, "engine": ENGINE,
            "scenario": {"kind": "shell_drape_over_variable_pedestal",
                         "shell": {"count": COUNT, "spacing_m": SPACING,
                                   "young_pa": YOUNG, "thickness_m": THICKNESS,
                                   "mass_kg": MAT_MASS, "equality": 3,
                                   "elastic2d": 1},
                         "pedestal": {"y_half_m": PED_Y_HALF, "z_half_m": PED_Z_HALF,
                                      "x_half_levels_m": {"narrow": PED_X_NARROW,
                                                          "wide": PED_X_WIDE,
                                                          "subthreshold": PED_X_SUB,
                                                          "sensitivity": PED_X_SENS},
                                      "pos_z_m": PEDESTAL_POS_Z, "mat_z0_m": MAT_Z0},
                         "gravity": G, "steps": STEPS, "dt_s": DT, "n_blocks": NB},
            "studies": studies, "design_ready": bool(ready),
            "gap_if_not_ready": None if ready else
            "至少一项判词未达门槛（见 studies）——不应进付费会话",
            "environment": {"python": platform.python_version(),
                            "platform": platform.platform(), "engine": ENGINE}}


def independent_rerun(first: "dict[str, Any]", *, nb: int = NB,
                      steps: int = STEPS, plan: "tuple | None" = None) -> dict:
    rerun = run_study(nb=nb, steps=steps, plan=plan)
    diffs = compared = 0
    for key in CONDITIONS:
        for a, b in zip(first["blocks"][key], rerun["blocks"][key]):
            compared += 1
            if abs(a["sag_max_m"] - b["sag_max_m"]) > 1e-9:
                diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs, "n_compared": compared,
            "note": "性能量（step_s/steps_per_s）不参与逐位比对"}


def full_study(*, nb: int = NB, steps: int = STEPS, rerun: bool = True,
               plan: "tuple | None" = None) -> dict:
    raw = run_study(nb=nb, steps=steps, plan=plan)
    out = judge(raw)
    out["raw_blocks"] = raw["blocks"]
    if rerun:
        out["independent_rerun"] = independent_rerun(raw, nb=nb, steps=steps,
                                                     plan=plan)
    return out


def main(argv: "list[str] | None" = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="R2 D7 软体悬挑 study")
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
