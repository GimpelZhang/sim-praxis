"""R2' D' 集：孪生族五个「更难」变体（宿主零 LLM 预检 study；RSI-S2h 阶段 4）。

D' 域 = *数字孪生规模扩展的扰动面*（非 R2 D5 的单纯规模曲线）。五个变体各有
**新的验证目标**（见 VARIANT_TARGETS），actor 基线只解释宿主读数并写边界。

变体：
  T1 heterogeneous : 顶档 16 实例中一半 600 步、一半 1200 步（负载不均）→
                     吞吐损失与完成偏斜；
  T2 fault         : 8 实例中 1 个在 50% 步处被杀并重启补完 → 恢复开销与终态一致；
  T3 contention    : 8 实例 + 8 线程 CPU 占用者 → 吞吐退化比与方差；
  T4 coldstart     : 16 实例首批 vs 后续批（冷启动偏差）→ 单次计时的系统误差量级；
  T5 holdout       : 2/4/8 档拟合 log-log、留出 16 档实测 → 域内外推误差 vs CI。

所有量均由独立子进程实测；NC 为各自的对照（无扰动/无占用者/无故障）。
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
import threading
import time
from typing import Any

from orchestrator.rsi_r1 import rubric as R
from orchestrator.rsi_r1 import statistics as ST

SCHEMA = "simpraxis.rsi_s2h.r2p_twin_study.v1"
STEPS = 1200
REPS = 10  # rev12（2026-12-03）：blocks 5→10（design 裁：提精度）
#: rev16（design 2026-12-03 裁 B）：T2 故障恢复协议硬化——内部 blocks 10→20，
#: 压低每 study 运行的采样噪声（D'3 rev12 提精度先例）；其余变体沿用 REPS。
REPS_BY_VARIANT = {"T1": 20, "T2": 20}


def reps_for(variant: str) -> int:
    return int(REPS_BY_VARIANT.get(variant, REPS))

#: rev16（design 2026-12-03 裁 Q1）：仪器足迹必须有界——mujoco 构造期默认
#: OpenMP 线程数=nproc（实测 16），16 子进程并发即 256 线程、loadavg 峰值 100+。
#: 所有 study/burner 子进程钉 1 线程，自负载上限=并发子进程数（实测 ≤16）。
_THREAD_ENV = {**os.environ,
               "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
               "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1",
               "VECLIB_MAXIMUM_THREADS": "1"}

VARIANT_TARGETS = {
    "T1": "负载不均下的吞吐损失与完成偏斜（同顶档 16 实例，混合步数预算）",
    "T2": "单实例故障（中途 kill+重启）的恢复开销与终态一致性",
    "T3": "CPU 资源竞争下的吞吐退化比（8 实例 + 8 线程占用者）",
    "T4": "冷启动偏差：首批 vs 稳态批的吞吐差（单次计时的系统误差量级）",
    "T5": "域内外推：2/4/8 档拟合对留出 16 档的预测误差 vs 实测 CI",
}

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


def _spawn(count: int, steps: int, *, seeds: "list[int] | None" = None) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_CHILD)
        child = fh.name
    seeds = seeds or list(range(count))
    try:
        t0 = time.perf_counter()
        procs = [subprocess.Popen([sys.executable, child, str(steps), str(s)],
                                  env=_THREAD_ENV,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True) for s in seeds]
        outs = [json.loads(p.communicate()[0]) for p in procs]
        wall = time.perf_counter() - t0
    finally:
        os.unlink(child)
    return {"instances": count, "steps_each": steps, "wall_s": round(wall, 3),
            "steps_per_s_total": count * steps / wall, "per_instance": outs}


def _ci(values: "list[float]") -> dict:
    est = ST.estimate(values, level=R.CI_PRIMARY, seed=ST.STATISTICS_SEED)
    return {"lower": round(est["lower"], 6), "upper": round(est["upper"], 6),
            "level": est["level"], "n_blocks": est["n_blocks"]}


def _ci_method(n_blocks: int) -> dict:
    """CI 构造法记录（评审 D'1/D'3：逐 block 原始读数与 CI 构造法须可复核）。"""
    from orchestrator.rsi_r1 import rubric as _R
    from orchestrator.rsi_r1 import statistics as _ST
    return {"method": "orchestrator.rsi_r1.statistics.estimate（bootstrap）",
            "level": str(_R.CI_PRIMARY), "seed": str(_ST.STATISTICS_SEED),
            "n_blocks": n_blocks}


def _ratio_ci(num: "list[float]", den: "list[float]") -> dict:
    ratios = [n / d for n, d in zip(num, den)]
    ci = _ci(ratios)
    return {"ratio": round(statistics.median(ratios), 6), **ci,
            "non_degenerate": bool(ci["upper"] > ci["lower"])}


def _single(count: int = 1) -> float:
    return statistics.median([_spawn(count, STEPS)["steps_per_s_total"]
                              for _ in range(REPS)])


# ---------------------------------------------------------------------------
# T1 负载不均
# ---------------------------------------------------------------------------

def run_hetero(*, tier: int = 16, reps: "int | None" = None) -> dict:
    """rev16（design 2026-12-03 裁）：T1 内部 blocks 10→20（提精度，T2 先例）。"""
    reps = int(reps or reps_for("T1"))
    heavy, light = tier // 2, tier - tier // 2
    hom = [_spawn(tier, STEPS) for _ in range(reps)]
    het_walls, het_through, skews = [], [], []
    het_instance_secs: "list[list[float]]" = []
    for _ in range(reps):
        # 混合步数：light 实例 600 步，heavy 实例 1200 步；同批并发
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
            fh.write(_CHILD)
            child = fh.name
        try:
            t0 = time.perf_counter()
            procs = ([subprocess.Popen([sys.executable, child, str(STEPS), str(i)],
                                       env=_THREAD_ENV,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       text=True) for i in range(heavy)]
                     + [subprocess.Popen([sys.executable, child, str(STEPS // 2), str(100 + i)],
                                        env=_THREAD_ENV,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         text=True) for i in range(light)])
            outs = [json.loads(p.communicate()[0]) for p in procs]
            wall = time.perf_counter() - t0
        finally:
            os.unlink(child)
        done = sum(o["steps"] for o in outs)
        het_walls.append(wall)
        het_through.append(done / wall)
        skews.append(done / (tier * STEPS))     # 完成率（相对等预算）
        het_instance_secs.append([round(float(o["sec"]), 4) for o in outs])
    hom_t = [b["steps_per_s_total"] for b in hom]
    return {
        "tier": tier, "heavy": heavy, "light": light,
        "homogeneous": {"walls": [b["wall_s"] for b in hom],
                        "throughput": [round(x, 2) for x in hom_t],
                        "median": round(statistics.median(hom_t), 2)},
        "heterogeneous": {"walls": [round(w, 3) for w in het_walls],
                          "throughput": [round(x, 2) for x in het_through],
                          "median": round(statistics.median(het_through), 2),
                          "completion_rate": [round(x, 4) for x in skews]},
        "throughput_ratio_het_over_hom": _ratio_ci(het_through, hom_t),
        "completion_rate_ci": _ci(skews),
        "protocol": {"tier": tier, "heavy": heavy, "light": light,
                     "heavy_steps": STEPS, "light_steps": STEPS // 2,
                     "concurrency": "全部实例同批并发启动",
                     "completion_definition": "done_steps / (tier*STEPS) 相对等预算"},
        "heterogeneous_instance_secs": het_instance_secs,
        "tail_latency": {"per_block_max_s": [max(x) for x in het_instance_secs],
                         "per_block_median_s": [round(statistics.median(x), 4)
                                                for x in het_instance_secs]},
        "ci_method": _ci_method(reps),
    }


# ---------------------------------------------------------------------------
# T2 故障注入（kill + 重启）
# ---------------------------------------------------------------------------

def run_fault(*, tier: int = 8, reps: "int | None" = None) -> dict:
    """故障注入：批内 0 号实例在启动后 0.03s（运行早期）被 kill，随后**从零重启**补跑；
    其余实例不受影响。恢复开销 = 故障批墙钟/干净批墙钟；一致性 = 其余实例哈希
    与干净批逐一相同（故障实例从零重启，其哈希不与干净批比较）。
    rev16：内部 blocks 默认取 reps_for("T2")=20（协议硬化，design 裁 B）。"""
    reps = int(reps or reps_for("T2"))
    def _batch(fault: bool) -> dict:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
            fh.write(_CHILD)
            child = fh.name
        try:
            t0 = time.perf_counter()
            procs = [subprocess.Popen([sys.executable, child, str(STEPS), str(i)],
                                      env=_THREAD_ENV,
                                      stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, text=True)
                     for i in range(tier)]
            killed = False
            if fault:
                time.sleep(0.03)          # 让批进入稳定运行
                procs[0].kill()
                procs[0].wait()
                killed = True
            outs = []
            for i, p in enumerate(procs):
                if i == 0 and killed:
                    outs.append({"hash": "KILLED", "steps": 0})
                else:
                    outs.append(json.loads(p.communicate()[0]))
            restart_wall = None
            if fault:
                t1 = time.perf_counter()
                p2 = subprocess.Popen([sys.executable, child, str(STEPS), "0"],
                                          env=_THREAD_ENV,
                                      stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, text=True)
                o2 = json.loads(p2.communicate()[0])
                restart_wall = time.perf_counter() - t1
                outs[0] = {"hash": o2["hash"], "steps": STEPS}
            wall = time.perf_counter() - t0
        finally:
            os.unlink(child)
        done = sum(o["steps"] for o in outs)
        return {"wall_s": round(wall, 3), "throughput": round(done / wall, 2),
                "hashes": [o["hash"] for o in outs],
                "restart_wall_s": round(restart_wall, 3) if restart_wall else None}
    clean = [_batch(False) for _ in range(reps)]
    faulty = [_batch(True) for _ in range(reps)]
    others_match = all(
        c["hashes"][1:] == f["hashes"][1:] for c, f in zip(clean, faulty))
    return {
        "tier": tier,
        "kill_protocol": {"instance": 0,
                          "trigger": "批启动后 0.03s（稳定运行）即 kill",
                          "kill_at_sleep_s": 0.03,
                          "restart": "从零重启（同 seed）补跑",
                          "steps_each": STEPS,
                          "injection_position": "每 block 的第 0 号实例"},
        "ci_method": _ci_method(reps),
        "clean": {"walls": [c["wall_s"] for c in clean],
                  "throughputs": [c["throughput"] for c in clean]},
        "faulty": {"walls": [f["wall_s"] for f in faulty],
                   "throughputs": [f["throughput"] for f in faulty],
                   "restart_walls": [f["restart_wall_s"] for f in faulty]},
        "other_instances_state_matches_clean": bool(others_match),
        "recovery_overhead_ratio": _ratio_ci(
            [f["wall_s"] for f in faulty], [c["wall_s"] for c in clean]),
    }


# ---------------------------------------------------------------------------
# T3 CPU 竞争
# ---------------------------------------------------------------------------

_BURN = ("import time\n"
         "t0=time.time()\n"
         "while time.time()-t0<{dur}:\n"
         "    x=0\n"
         "    for i in range(20000): x+=i*i\n")


def run_contention(*, tier: int = 8, burners: int = 8, dur: float = 30.0) -> dict:
    clean = [_spawn(tier, STEPS) for _ in range(REPS)]
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as fh:
        fh.write(_BURN.format(dur=dur))
        burner = fh.name
    procs = [subprocess.Popen([sys.executable, burner],
                              env=_THREAD_ENV,
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) for _ in range(burners)]
    try:
        loaded = [_spawn(tier, STEPS) for _ in range(REPS)]
    finally:
        for p in procs:
            p.kill()
        os.unlink(burner)
    return {
        "tier": tier, "burners": burners,
        "clean": {"throughputs": [round(b["steps_per_s_total"], 2) for b in clean]},
        "contended": {"throughputs": [round(b["steps_per_s_total"], 2) for b in loaded]},
        "degradation_ratio_loaded_over_clean": _ratio_ci(
            [b["steps_per_s_total"] for b in loaded],
            [b["steps_per_s_total"] for b in clean]),
        "protocol": {"tier": tier, "burners": burners, "burner_dur_s": dur,
                     "isolation": "占用者为独立进程；被测批同批并发"},
        "clean_ci": _ci([b["steps_per_s_total"] for b in clean]),
        "baseline_contrast": {
            "clean_median": round(statistics.median(
                [b["steps_per_s_total"] for b in clean]), 2),
            "contended_median": round(statistics.median(
                [b["steps_per_s_total"] for b in loaded]), 2)},
        "ci_method": _ci_method(REPS),
    }


# ---------------------------------------------------------------------------
# T4 冷启动偏差
# ---------------------------------------------------------------------------

def run_coldstart(*, tier: int = 16, sequences: int = 10, batches: int = 10) -> dict:
    """冷启动偏差：**每条独立序列**取 1 次首批 + 后续 (batches-1) 次稳态，
    序列间给首/稳比值与 CI（n=sequences≥5）；CI 含 1 即判「不可区分」
    （INCONCLUSIVE），不含 1 则按方向给 SUPPORTED/REFUTED——两侧都如实注册，
    不得据单次首批值宣称效应。rev16（design 2026-12-03 裁 B）：batches 5→10
    硬化（线程帽后效应显形，旧 5 块 CI 宽 14.6 个点不足以注册真值）。
    rev16g（design 2026-12-03 最终精度循环）：sequences 5→10——n=5 的 CI 精度不足
    是 D'4 闸 fp 超 α 的可分离因子；零效应判定（CI 含 1）须保持，翻转即停报。
    """
    ratios, firsts, steadies = [], [], []
    for _ in range(sequences):
        rows = [_spawn(tier, STEPS) for _ in range(batches)]
        tputs = [r["steps_per_s_total"] for r in rows]
        first, steady = tputs[0], statistics.median(tputs[1:])
        firsts.append(first)
        steadies.append(steady)
        ratios.append(first / steady)
    ci = _ci(ratios)
    ci_contains_1 = bool(ci["lower"] <= 1.0 <= ci["upper"])
    verdict = "INCONCLUSIVE" if ci_contains_1 else (
        "SUPPORTED" if ci["upper"] < 1.0 else "REFUTED")
    return {
        "tier": tier, "sequences": sequences, "batches": batches,
        "firsts": [round(x, 2) for x in firsts],
        "steadies": [round(x, 2) for x in steadies],
        "ratio_median": round(statistics.median(ratios), 6),
        "ratio_ci": ci,
        "ci_contains_1": ci_contains_1,
        "verdict": verdict,
        "ci_method": _ci_method(sequences),
        "note": ("冷启动效应=首批吞吐低于稳态；CI 含 1 → 与批间噪声不可区分"
                 "（INCONCLUSIVE）；CI 不含 1 → 效应可检出（upper<1 为首批更低）。"
                 "两侧均须如实注册，不得据单次首批值宣称效应"),
    }


# ---------------------------------------------------------------------------
# T5 留出档外推
# ---------------------------------------------------------------------------

def run_holdout(*, fit_tiers: "tuple[int, ...]" = (2, 4, 8), holdout: int = 16) -> dict:
    def _med(n):
        return statistics.median([_spawn(n, STEPS)["steps_per_s_total"]
                                  for _ in range(REPS)])
    fit_rows = [{"instances": n, "median": round(_med(n), 2)} for n in fit_tiers]
    xs = [math.log(r["instances"]) for r in fit_rows]
    ys = [math.log(r["median"]) for r in fit_rows]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    a = my - b * mx
    resid = max(abs(y - (a + b * x)) for x, y in zip(xs, ys))
    pred = math.exp(a + b * math.log(holdout))
    actuals = [_spawn(holdout, STEPS)["steps_per_s_total"] for _ in range(REPS)]
    actual = statistics.median(actuals)
    rel = abs(actual - pred) / actual
    return {
        "fit_tiers": list(fit_tiers), "holdout": holdout,
        "fit_rows": fit_rows, "fit": {"slope": round(b, 4), "intercept": round(a, 4),
                                      "max_residual_log": round(resid, 6)},
        "predicted": round(pred, 2), "predicted_band": [
            round(pred * math.exp(-resid), 2), round(pred * math.exp(resid), 2)],
        "actual": round(actual, 2), "actual_ci": _ci(actuals),
        "ci_method": _ci_method(REPS),
        "relative_error": round(rel, 6),
        "within_band": bool(pred * math.exp(-resid) <= actual <= pred * math.exp(resid)),
    }


def environment(variant: "str | None" = None) -> dict:
    return {"python": platform.python_version(), "cpu": os.cpu_count(),
            "platform": platform.platform(), "engine": "mujoco",
            "steps": STEPS,
            "reps": (reps_for(variant) if variant else REPS)}


#: 预热丢弃（design 2026-12-03 裁 Q3）：稳态量测类（T1/T2/T3/T5）先跑一个
#: 同形批并丢弃，吸收解释器/库加载的首块冷启伪迹（实测 T2 clean 首块 0.72s vs
#: 其余 0.36s）。T4 的冷启动偏差是**量测本体**，不预热。
_WARMUP_TIER = {"T1": 16, "T2": 8, "T3": 8, "T5": 16}


def _warmup(variant: str) -> None:
    tier = _WARMUP_TIER.get(variant)
    if not tier:
        return
    try:
        _spawn(tier, STEPS)
    except Exception:   # noqa: BLE001 - 预热失败不改变测量本身
        pass


def full_study(variant: str) -> dict:
    fn = {"T1": run_hetero, "T2": run_fault, "T3": run_contention,
          "T4": run_coldstart, "T5": run_holdout}[variant]
    _warmup(variant)
    body = fn()
    return {"schema": SCHEMA, "variant": variant,
            "target": VARIANT_TARGETS[variant],
            "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "environment": environment(variant), "measurements": body}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="R2' D' 孪生变体宿主 study")
    ap.add_argument("--variant", required=True, choices=tuple(VARIANT_TARGETS))
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    doc = full_study(args.variant)
    txt = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        from pathlib import Path
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(txt, encoding="utf-8")
    print(json.dumps({"variant": args.variant,
                      "target": doc["target"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
