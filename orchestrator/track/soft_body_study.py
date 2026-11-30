"""T2-3 软体最小实证（MuJoCo flexcomp；宿主零 LLM）。

S2f Plan §3 阶段 3 的仪器形态。**本轮先做参考正控**（不付费）：
* ``deformation_validity``：顶点最大/平均位移、有限性、与刚体接触存在且稳定；
* ``realtime_performance``：单步耗时中位数与 steps/s（性能量不要求逐位一致）；
* ``pipeline_coupling``：软体与刚体（球）接触帧数 > 0、无 NaN；
* 两水平可区分：以「布质量」为载荷两水平（flexcomp 3.15 **不暴露刚度参数**，
  见台账 D-03），要求两水平的平均位移差 > 0.005 m。

若「两水平可区分」不成立 → 参考正控 ``DESIGN_NOT_READY``，**不进付费**（计划 §5）。
"""
from __future__ import annotations

import platform
import statistics
import sys
import time
import tracemalloc
from typing import Any

SCHEMA = "simpraxis.rsi_s2f.soft_body_study.v1"
NB = 6
MASS_LOW = 0.02
MASS_HIGH = 0.20
DISTINGUISH_MIN_M = 0.005

_XML = """
<mujoco>
  <option timestep="0.002"/>
  <worldbody>
    <geom name="floor" type="plane" size="2 2 0.1" friction="1.0 0.005 0.0001"/>
    <body name="obs" pos="0 0 0.08"><geom name="obs" type="sphere" size="0.03"/></body>
    <flexcomp name="soft" type="grid" count="8 8 1" spacing="0.02 0.02 0.02"
              radius="0.004" dim="2" mass="{mass}" pos="0 0 0.30"/>
  </worldbody>
</mujoco>
"""


def _one_run(*, mass: float, steps: int = 600) -> dict:
    import mujoco
    import numpy as np

    model = mujoco.MjModel.from_xml_string(_XML.format(mass=f"{mass:.4f}"))
    data = mujoco.MjData(model)
    x0 = data.flexvert_xpos.copy()
    times = []
    contact_frames = 0
    for _ in range(steps):
        t = time.perf_counter()
        mujoco.mj_step(model, data)
        times.append(time.perf_counter() - t)
        if data.ncon:
            contact_frames += 1
    x1 = data.flexvert_xpos.copy()
    disp = np.linalg.norm(x1 - x0, axis=1)
    med = statistics.median(times)
    return {"mass_kg": mass,
            "max_disp_m": round(float(disp.max()), 6),
            "mean_disp_m": round(float(disp.mean()), 6),
            "all_finite": bool(np.isfinite(x1).all()),
            "contact_frames": contact_frames,
            "median_step_s": round(med, 9),
            "steps_per_s": round(1.0 / med, 1) if med else None,
            "n_vertices": int(x1.shape[0]),
            "steps": steps}


def run_once() -> dict:
    tracemalloc.start()
    blocks = []
    for b in range(NB):
        frac = b / max(NB - 1, 1)
        m_low = MASS_LOW * (1 + 0.01 * frac)
        m_high = MASS_HIGH * (1 + 0.01 * frac)
        blocks.append({"block": b,
                       "low": _one_run(mass=m_low),
                       "high": _one_run(mass=m_high)})
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return {"blocks": blocks, "peak_mem_bytes": int(peak)}


def judge(study: dict) -> dict:
    blocks = study["blocks"]
    low = [r["low"] for r in blocks]
    high = [r["high"] for r in blocks]
    deform_ok = all(r["max_disp_m"] > 0.05 and r["all_finite"] for r in low + high)
    coupling_ok = all(r["contact_frames"] > 0 for r in low + high)
    med = statistics.median([r["median_step_s"] for r in low + high])
    perfs = [r["steps_per_s"] for r in low + high]
    diff = [abs(h["mean_disp_m"] - l["mean_disp_m"]) for h, l in zip(high, low)]
    distinguish = (statistics.median(diff) > DISTINGUISH_MIN_M)
    return {
        "schema": SCHEMA,
        "deformation_validity": {
            "max_disp_m": max(r["max_disp_m"] for r in low + high),
            "mean_disp_m_median": statistics.median([r["mean_disp_m"] for r in low + high]),
            "all_finite": deform_ok,
            "verdict": "SUPPORTED" if deform_ok else "REFUTED",
        },
        "realtime_performance": {
            "n_vertices": low[0]["n_vertices"], "steps": low[0]["steps"],
            "median_step_s": round(med, 9),
            "steps_per_s_median": statistics.median([p for p in perfs if p]),
            "peak_mem_bytes": study["peak_mem_bytes"],
            "note": "性能量不要求逐位复现；报中位数与机型，见 environment",
            "verdict": "SUPPORTED" if med and perfs and all(perfs) else "INCONCLUSIVE",
        },
        "pipeline_coupling": {
            "contact_frames_min": min(r["contact_frames"] for r in low + high),
            "verdict": "SUPPORTED" if coupling_ok else "REFUTED",
        },
        "load_levels_distinguishable": {
            "levels_kg": [MASS_LOW, MASS_HIGH],
            "median_mean_disp_diff_m": round(statistics.median(diff), 6),
            "threshold_m": DISTINGUISH_MIN_M,
            "ok": bool(distinguish),
            "note": ("flexcomp 3.15 不暴露刚度参数（young/damping/thickness 均被拒；"
                     "dim=1/3 或 <edge> 路径不稳定/Nan），故用**载荷两水平**代替刚度两水平"),
        },
        "environment": {"engine": "mujoco", "python": platform.python_version(),
                        "platform": platform.platform()},
    }


def independent_rerun(first: dict) -> dict:
    rerun = run_once()
    diffs = 0
    for a, b in zip(first["blocks"], rerun["blocks"]):
        for side in ("low", "high"):
            if abs(a[side]["max_disp_m"] - b[side]["max_disp_m"]) > 1e-9:
                diffs += 1
            if abs(a[side]["mean_disp_m"] - b[side]["mean_disp_m"]) > 1e-9:
                diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs,
            "note": "性能量（steps/s）不参与逐位比对"}


def full_study() -> dict:
    first = run_once()
    out = judge(first)
    out["independent_rerun"] = independent_rerun(first)
    return out


if __name__ == "__main__":
    import json
    out = full_study()
    print(json.dumps({k: out[k] for k in ("deformation_validity", "realtime_performance",
                                          "pipeline_coupling", "load_levels_distinguishable",
                                          "independent_rerun")},
                     ensure_ascii=False, indent=2))
    sys.exit(0 if out["load_levels_distinguishable"]["ok"] and out["independent_rerun"]["ok"]
             else 2)
