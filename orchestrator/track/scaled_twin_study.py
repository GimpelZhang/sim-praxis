"""T2-4 孪生**降档重设计**：规模扩展实证 + 千台外推（RSI-S2h Plan §3 阶段 1）。

用户 2026-12-02 裁决：本地算力受限，**不做真千台**——预检定出「本地最大可行档」
（吞吐衰减仍可接受的最大并发档），顶档及以下 ≥4 个档位各 ≥5 次重复，
报 steps·s⁻¹ 中位、IQR、bootstrap 95% CI；千台档只作**外推**并显式标注
``extrapolated=true, n_executed=0``，报告须写「本机不可行千台实证」边界段。

反制旧 reject ②：每档 n≥5、CI 非退化、方差真实非零（timing 实测，非单次计时）。
反制旧 reject ①：顶档 per-batch 计数完整真实；外推行永不冒充实测。

预注册常量（先于任何付费会话冻结在 ``rsi_s2h/prereg/twin_t24.json``）：
  STEPS=1200、TIER_CANDIDATES、REPS=5、EFF_FLOOR=0.05、MARGINAL_GAIN=1.05。
"""
from __future__ import annotations

import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from typing import Any

from orchestrator.rsi_r1 import rubric as R
from orchestrator.rsi_r1 import statistics as ST

SCHEMA = "simpraxis.rsi_s2h.scaled_twin_study.v1"
STEPS = 1200
#: 预注册档表：从 2 起保证顶档较低时仍有 ≥4 个实测档（顶档 16 → 2/4/8/16）。
TIER_CANDIDATES = (2, 4, 8, 16, 32, 64, 128)
REPS = 5
EFF_FLOOR = 0.05          # 每实例至少保持 5% 独占速度才可作实证档
MARGINAL_GAIN = 1.05      # 相对上一档总吞吐仍增 ≥5% 才继续升档
EXTRAP_N = 1000

_CHILD = r'''
import json,sys,time,hashlib
import mujoco
XML=('<mujoco><worldbody><geom type="plane" size="1 1 .1"/>'
     '<body name="b" pos="0 0 0.2"><freejoint/>'
     '<geom type="box" size=".03 .03 .03" mass=".1"/></body></worldbody></mujoco>')
n=int(sys.argv[1]); seed=int(sys.argv[2])
m=mujoco.MjModel.from_xml_string(XML); d=mujoco.MjData(m)
d.qpos[0]=0.001*seed
t0=time.perf_counter()
for _ in range(n): mujoco.mj_step(m,d)
dt=time.perf_counter()-t0
h=hashlib.sha256(json.dumps([round(float(x),12) for x in list(d.qpos)+list(d.qvel)]).encode()).hexdigest()[:16]
print(json.dumps({"steps":n,"sec":dt,"qpos":[round(float(x),9) for x in d.qpos],"hash":h}))
'''


def _spawn(count: int, steps: int = STEPS) -> dict:
    """并发起 count 个独立进程各跑 steps 步；返回墙钟与逐实例结果。"""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_CHILD)
        child = fh.name
    try:
        t0 = time.perf_counter()
        procs = [subprocess.Popen([sys.executable, child, str(steps), str(i)],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True) for i in range(count)]
        outs = [json.loads(p.communicate()[0]) for p in procs]
        wall = time.perf_counter() - t0
    finally:
        os.unlink(child)
    return {"instances": count, "steps_each": steps, "wall_s": round(wall, 3),
            "steps_per_s_total": count * steps / wall,
            "per_instance": outs}


def _iqr(values: "list[float]") -> float:
    if len(values) < 2:
        return 0.0
    q = statistics.quantiles(values, n=4, method="inclusive")
    return round(q[2] - q[0], 2)


def measure_tier(count: int, *, reps: int = REPS, steps: int = STEPS,
                 single_throughput: "float | None" = None) -> dict:
    """一个档位重复 reps 次；返回吞吐中位/IQR/bootstrap CI + 复跑一致性。"""
    batches = [_spawn(count, steps) for _ in range(reps)]
    throughputs = [b["steps_per_s_total"] for b in batches]
    # 顶档 per-batch 原始计数（审查要求）：每批逐实例的步进计数必须完整且等于 steps。
    batch_counts = [{"wall_s": b["wall_s"],
                     "instances": b["instances"],
                     "steps_per_instance": [p["steps"] for p in b["per_instance"]],
                     "counts_complete": bool(
                         len(b["per_instance"]) == b["instances"]
                         and all(p["steps"] == steps for p in b["per_instance"]))}
                    for b in batches]
    ci = ST.estimate(throughputs, level=R.CI_PRIMARY, seed=ST.STATISTICS_SEED)
    # 确定性：同 seed 实例跨 reps 的哈希必须一致（不同 seed 的实例本就不同）
    ref = batches[0]["per_instance"]
    n_diffs = 0
    for b in batches[1:]:
        for a, c in zip(ref, b["per_instance"]):
            if a["hash"] != c["hash"]:
                n_diffs += 1
    eff = None
    if single_throughput:
        eff = round(statistics.median(throughputs)
                    / (single_throughput * count), 4)
    return {
        "instances": count,
        "steps_each": steps,
        "reps": reps,
        "wall_s": [b["wall_s"] for b in batches],
        "batches": batch_counts,
        "counts_complete_all_batches": all(c["counts_complete"] for c in batch_counts),
        "throughputs": [round(t, 2) for t in throughputs],
        "median": round(statistics.median(throughputs), 2),
        "iqr": _iqr(throughputs),
        "ci": {"lower": round(ci["lower"], 2), "upper": round(ci["upper"], 2),
               "level": ci["level"], "n_blocks": ci["n_blocks"],
               "method": "percentile_bootstrap"},
        "ci_non_degenerate": bool(ci["upper"] > ci["lower"]),
        "efficiency": eff,
        "consistency": {"n_diffs": n_diffs, "reference_hash":
                        ref[0]["hash"] if ref else None},
        "per_instance_hashes": [p["hash"] for p in ref],
    }


def choose_top(probe: "dict[int, float]", single: float) -> "dict[str, Any]":
    """预检档位判定：eff ≥ EFF_FLOOR 且相对上一档总吞吐 ≥ MARGINAL_GAIN。"""
    rows = []
    prev = single
    top = None
    for tier in TIER_CANDIDATES:
        tput = probe[tier]
        eff = tput / (single * tier)
        marginal = tput >= MARGINAL_GAIN * prev
        ok = bool(eff >= EFF_FLOOR and marginal)
        rows.append({"instances": tier, "steps_per_s_total": round(tput, 2),
                     "efficiency": round(eff, 4), "marginal_gain": round(tput / prev, 4),
                     "accepted": ok})
        if ok:
            top = tier
            prev = tput
        else:
            break
    return {"rows": rows, "top_tier": top}


def extrapolate(measured: "list[dict]", target: int = EXTRAP_N) -> dict:
    """log-log 最小二乘（仅实测档）→ 目标档外推 + 残差带；显式 extrapolated 记录。"""
    xs = [math.log(r["instances"]) for r in measured]
    ys = [math.log(r["median"]) for r in measured]
    n = len(xs)
    if n < 2:
        return {"ok": False, "reason": "measured_tiers_lt_2"}
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    b = sxy / sxx
    a = my - b * mx
    resid = [abs(y - (a + b * x)) for x, y in zip(xs, ys)]
    ss_res = sum(r * r for r in resid)
    ss_tot = sum((y - my) ** 2 for y in ys)
    r2 = 1 - ss_res / ss_tot if ss_tot else 1.0
    band = max(resid)
    pred = math.exp(a + b * math.log(target))
    return {
        "ok": True,
        "target_instances": target,
        "steps_per_s_total": round(pred, 2),
        "extrapolated": True,
        "n_executed": 0,
        "band": [round(pred * math.exp(-band), 2),
                 round(pred * math.exp(band), 2)],
        "method": "log-log least squares on measured tiers; band = exp(max_residual)",
        "fit": {"slope": round(b, 4), "intercept": round(a, 4),
                "r2": round(r2, 6), "max_residual_log": round(band, 6)},
        "boundary": ("本机不可执行千台实证（进程/内存/调度上限）：本行是曲线外推，"
                     "不是实测，报告不得冒充实测；外推适用范围限实测档区间附近。"),
    }


def environment() -> dict:
    mem_gb = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    mem_gb = round(int(line.split()[1]) / 1024 / 1024, 1)
                    break
    except OSError:
        pass
    return {"python": platform.python_version(), "cpu_count": os.cpu_count(),
            "platform": platform.platform(), "mem_total_gb": mem_gb,
            "engine": "mujoco", "steps_each": STEPS}


def full_study(*, reps: int = REPS, steps: int = STEPS,
               tiers: "tuple[int, ...]" = TIER_CANDIDATES) -> dict:
    """逐档实测（每档 reps≥5）定顶档：吞吐衰减超判据的首档作为**超订证据**记录后停。"""
    env = environment()
    baseline = measure_tier(1, reps=reps, steps=steps)
    single = statistics.median(baseline["throughputs"])
    measured: "list[dict]" = []
    oversubscribed: dict | None = None
    top = None
    prev = single
    selection = []
    for t in tiers:
        row = measure_tier(t, reps=reps, steps=steps, single_throughput=single)
        eff = row["median"] / (single * t)
        gain = row["median"] / prev
        accepted = bool(eff >= EFF_FLOOR and gain >= MARGINAL_GAIN)
        selection.append({"instances": t, "median": row["median"],
                          "efficiency": round(eff, 4),
                          "marginal_gain": round(gain, 4), "accepted": accepted})
        row["monotonic_vs_prev"] = bool(not measured or row["median"] > measured[-1]["median"])
        if accepted:
            measured.append(row)
            top = t
            prev = row["median"]
        else:
            oversubscribed = {**row, "reason": "eff_floor_or_marginal_gain",
                              "note": "超订档：不再计入实证曲线，仅作效率衰减证据"}
            break
    extrap = extrapolate(measured)
    consistency_ok = (baseline["consistency"]["n_diffs"] == 0
                      and all(r["consistency"]["n_diffs"] == 0 for r in measured))
    ci_ok = baseline["ci_non_degenerate"] and all(
        r["ci_non_degenerate"] for r in measured)
    monotonic_ok = all(r.get("monotonic_vs_prev", True) for r in measured)
    counts_ok = (baseline.get("counts_complete_all_batches") is True
                 and all(r.get("counts_complete_all_batches") is True
                         for r in measured))
    scaling_ok = bool(top is not None and len(measured) >= 4 and consistency_ok
                      and ci_ok and monotonic_ok and counts_ok)
    return {
        "schema": SCHEMA,
        "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "environment": env,
        "reps": reps,
        "tier_candidates": list(tiers),
        "baseline_single": baseline,
        "tier_selection": selection,
        "top_tier": top,
        "measured_tiers": measured,
        "oversubscribed_tier": oversubscribed,
        "consistency_all_zero_diffs": consistency_ok,
        "ci_all_non_degenerate": ci_ok,
        "monotonic_ok": monotonic_ok,
        "per_batch_counts_complete": counts_ok,
        "extrapolation": extrap,
        "boundary_statement": (
            "本机 16 核：顶档 = 本地最大可行档（预注册判据 eff≥"
            f"{EFF_FLOOR} 且边际增益≥{MARGINAL_GAIN}）；千台档只作 log-log 外推"
            f"（extrapolated=true, n_executed=0），未做分布式/千台实证。"),
        "verdict": "SUPPORTED" if scaling_ok else "REFUTED",
    }


def main(argv: "list[str] | None" = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="T2-4 孪生降档 study（零 LLM）")
    ap.add_argument("--out", default="")
    ap.add_argument("--reps", type=int, default=REPS)
    ap.add_argument("--steps", type=int, default=STEPS)
    args = ap.parse_args(argv)
    out = full_study(reps=args.reps, steps=args.steps)
    if args.out:
        from pathlib import Path
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                                  encoding="utf-8")
    print(json.dumps({"verdict": out["verdict"], "top_tier": out["top_tier"],
                      "measured_tiers": [r["instances"] for r in out["measured_tiers"]],
                      "extrapolated": out["extrapolation"].get("ok")},
                     ensure_ascii=False))
    return 0 if out["verdict"] == "SUPPORTED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
