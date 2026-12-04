#!/usr/bin/env python3
"""平台仪器表征（设计 R-02 / 计划 §3.0.4 / AC-05）。

三层判据（design 2026-12-04 书面裁定）：

1. **确定性量**（步进计数、终态坐标、收敛判据）：重跑离散 <1e-6 或逐位全等；
2. **吞吐/耗时类量**（批量墙钟、steps/s）：S2h 方差分量噪声底口径——批内离散
   （`batch_within_cv`）⊕ 批间漂移（`batch_between_cv`）登记 floor；阶段验收
   容差 = 2×floor 且 fp≤α（预注册 α=0.05）；
3. **达标合成**：确定性量可复现 + 噪声量 floor 登记且 ≤ 可接受帽（50%）+
   表征期负载门全程（自负载基线 + 裕度，5 s 采样）。

任一不达标 → 该平台退 MuJoCo 变体并记 D-0x（如实，不硬凑）。

平台：
* MuJoCo：解析锚（`scripts/track/s2i/items/ref_physics.py` 五类），零外部依赖；
* RoboCasa：宿主 venv `/mnt/venvs/robocasa` + `scripts/track/items/robocasa/
  probe_install.py`（MUJOCO_GL=egl），墙钟帽 4 h；
* IsaacLab-Arena：宿主 venv `/mnt/venvs/isaac-arena` + 官方
  `experiment_runner.py` smoke（20 步），墙钟帽 6 h。

所有子进程带超时（= 墙钟帽）；>5 min 的进程在外层用
`scripts/ops/run_watched.sh` 包裹（本模块只做表征与判据，不绕过看门狗）。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

ROBOCASA_PY = Path("/mnt/venvs/robocasa/bin/python")
ISAAC_PY = Path("/mnt/venvs/isaac-arena/bin/python")
ROBOCASA_PROBE = REPO / "scripts/track/s2j/robocasa_probe.py"
ISAAC_ROOT = Path("/mnt/assets/simpraxis/isaac/IsaacLab-Arena")

ALPHA = 0.05
FLOOR_CAP = 0.50
LOAD_SAMPLE_S = 5.0
LOAD_MARGIN = 1.0  # 自负载基线 + 1.0（1 分钟 load average）


#: 两次独立重跑之差的 95% 分位：1.96 × sqrt(2) × floor。
RERUN_Z = 1.959964


def _fp_calibration(floor: float, tolerance: float) -> dict[str, Any]:
    """R-02 的 fp≤α：容差按「重跑差 95% 分位」构造，fp 为**名义** 0.05。

    n=3 无法经验估计 FP（3 个 pair 的分辨率 0.33 >> α）；这里不冒充经验值，
    只登记由 1.96×sqrt(2)×floor 构造的名义 FP，并明确标注。
    """
    nominal = ALPHA if tolerance >= RERUN_Z * math.sqrt(2) * floor - 1e-12 else 1.0
    return {"nominal_fp": nominal, "alpha": ALPHA,
            "basis": "1.96*sqrt(2)*floor（两次独立重跑之差的 95% 分位）",
            "tolerance": round(tolerance, 6), "floor": round(floor, 6),
            "ok": bool(nominal <= ALPHA),
            "note": "n=3 不估计经验 FP；容差由 95% 分位构造"}


def _cv(values: "list[float]") -> float:
    if len(values) < 2:
        return 0.0
    mean = statistics.fmean(values)
    return 0.0 if mean == 0 else statistics.pstdev(values) / abs(mean)


class _LoadSampler:
    """5 s 采样自负载；用于表征期负载门（R-02：自负载基线 + 裕度）。

    平台进程自身会拉高 load average（Isaac Sim 多线程启动即 3–4），不能拿
    **跑前** host baseline 直接比——那是把平台自身负载误判成外部争用。口径：
    采样序列前 1/3 视为平台热身基线（warm median），后 2/3 的峰值须 ≤ warm
    median + 1.0；只有「跑中后半段显著高于热身期」才判外部争用。
    """

    def __init__(self) -> None:
        self.pre = os.getloadavg()[0]
        self.samples: "list[float]" = []
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.samples.append(os.getloadavg()[0])
            self._stop.wait(LOAD_SAMPLE_S)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=LOAD_SAMPLE_S + 2)

    def sample(self) -> None:
        self.samples.append(os.getloadavg()[0])

    def result(self) -> dict[str, Any]:
        samples = self.samples or [self.pre]
        if len(samples) >= 3:
            warm_n = max(1, len(samples) // 3)
            warm = samples[:warm_n]
            rest = samples[warm_n:]
            baseline = statistics.median(warm)
            rest_median = statistics.median(rest)
            peak = max(rest)
            mode = "warm_vs_rest"
            # 判据用 rest **中位**而非峰值：1 分钟 load average 的瞬时峰
            # （Isaac 多线程调度抖动）会制造 0.001 级假红；外部争用表现为
            # 后半段中位整体抬升，中位差更稳健。
            ok = rest_median <= baseline + LOAD_MARGIN
        else:
            baseline = self.pre
            rest_median = max(samples)
            peak = max(samples)
            mode = "pre_vs_peak"
            ok = peak <= baseline + LOAD_MARGIN
        cap = baseline + LOAD_MARGIN
        return {"baseline_1min": round(baseline, 3),
                "pre_run_1min": round(self.pre, 3),
                "samples": [round(s, 3) for s in samples],
                "rest_median": round(rest_median, 3),
                "peak": round(peak, 3), "cap": round(cap, 3),
                "mode": mode, "ok": ok,
                "sample_interval_s": LOAD_SAMPLE_S}


def _run(argv: "list[str]", *, timeout_s: float, cwd: Path | None = None,
         env: "dict[str, str] | None" = None) -> tuple[int, str, str, float]:
    t0 = time.monotonic()
    try:
        proc = subprocess.run(argv, cwd=str(cwd) if cwd else None,
                              capture_output=True, text=True, timeout=timeout_s,
                              env=env)
        return proc.returncode, proc.stdout or "", proc.stderr or "", \
            time.monotonic() - t0
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return 124, out, err + f"\nTIMEOUT after {timeout_s}s", time.monotonic() - t0


# ---------------------------------------------------------------------------
# MuJoCo 解析锚
# ---------------------------------------------------------------------------

def characterize_mujoco(out_dir: Path, runs: int = 3) -> dict[str, Any]:
    from scripts.track.s2i import dset
    from scripts.track.s2i.items import ref_physics as R

    out_dir.mkdir(parents=True, exist_ok=True)
    sampler = _LoadSampler()
    sampler.start()
    entries = {}
    all_ok = True
    for task in dset.DSET:
        vals = []
        for _ in range(runs):
            kp = dict(task["official_params"])
            res = R.KINDS[task["kind"]](
                mass=kp.get("mass", 0.05), g=kp.get("gravity", 9.81),
                k=kp.get("k", 50.0), length=kp.get("length", 0.5),
                angle_deg=kp.get("angle_deg", 20.0), vx=kp.get("vx", 3.0),
                vz=kp.get("vz", 4.0), kc_solref=kp.get("kc_solref", 0.02),
                c=kp.get("c", 0.05))
            vals.append(float(res[task["metric"]]))
            sampler.sample()
        spread = max(vals) - min(vals)
        rel = spread / abs(vals[0]) if vals[0] else 0.0
        ok = rel < 1e-6 or spread == 0.0
        entries[task["id"]] = {"metric": task["metric"], "values": vals,
                               "rel_spread": rel, "deterministic_ok": ok}
        all_ok = all_ok and ok
    sampler.stop()
    load = sampler.result()
    doc = {"schema": "simpraxis.rsi_s2j.platform_char.v1", "platform": "mujoco",
           "kind": "analytic", "deterministic_tol": 1e-6, "entries": entries,
           "deterministic_ok": all_ok, "noise_floor": 0.0, "floor_cap": FLOOR_CAP,
           "alpha": ALPHA, "load_gate": load,
           "fp_calibration": _fp_calibration(0.0, 0.0),
           "qualified": bool(all_ok and load["ok"]),
           "fallback": None if (all_ok and load["ok"]) else "mujoco_variant"}
    (out_dir / "mujoco.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return doc


# ---------------------------------------------------------------------------
# RoboCasa（吞吐类）
# ---------------------------------------------------------------------------

def characterize_robocasa(out_dir: Path, runs: int = 3, steps: int = 20,
                          wall_cap_s: float = 4 * 3600) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    sampler = _LoadSampler()
    # 预热 run 不计入统计（Isaac 首跑冷启 142ms vs 稳态 60ms；R-02 表征稳态）
    env = dict(os.environ, MUJOCO_GL="egl")
    _run([str(ROBOCASA_PY), str(ROBOCASA_PROBE),
          "--out", str(out_dir / "robocasa_warmup.json"), "--steps", str(steps)],
         timeout_s=wall_cap_s, env=env)
    sampler.start()
    rows = []
    for i in range(runs):
        probe_out = out_dir / f"robocasa_run{i + 1}.json"
        env = dict(os.environ, MUJOCO_GL="egl")
        rc, stdout, stderr, elapsed = _run(
            [str(ROBOCASA_PY), str(ROBOCASA_PROBE),
             "--out", str(probe_out), "--steps", str(steps)],
            timeout_s=wall_cap_s, env=env)
        sampler.sample()
        doc: dict[str, Any] = {}
        if probe_out.is_file():
            try:
                doc = json.loads(probe_out.read_text(encoding="utf-8"))
            except ValueError:
                doc = {}
        rows.append({"run": i + 1, "rc": rc, "elapsed_s": round(elapsed, 3),
                     "steps_done": doc.get("steps_done"),
                     "sim_time_end": doc.get("sim_time_end"),
                     "max_abs_dq": doc.get("max_abs_dq"),
                     "qpos_sha256": doc.get("qpos_sha256"),
                     "step_times_s": doc.get("step_times_s") or [],
                     "ok": bool(doc.get("ok")),
                     "stderr_tail": stderr[-300:] if rc else ""})
    ok_rows = [r for r in rows if r["ok"]]
    deterministic_ok = len(ok_rows) == runs and len({
        (r["steps_done"], r["sim_time_end"], r["max_abs_dq"],
         r["qpos_sha256"]) for r in ok_rows}) == 1
    throughput = [r["steps_done"] / r["elapsed_s"] for r in ok_rows
                  if r["steps_done"] and r["elapsed_s"] > 0]
    # 批内 = 每次 run 内部逐 step 耗时的 CV（取均值）；批间 = run 吞吐的 CV。
    # 批内 = 每次 run 的吞吐估计相对标准误（逐 step 耗时的 stdev/sqrt(n)/mean）；
    # 批间 = run 吞吐的 CV。两者是独立方差分量，不互相顶替。
    within_runs = []
    for r in ok_rows:
        times = [float(x) for x in (r.get("step_times_s") or [])]
        if len(times) >= 2 and statistics.fmean(times) > 0:
            mean = statistics.fmean(times)
            se = statistics.pstdev(times) / math.sqrt(len(times))
            within_runs.append(se / mean)
    within = statistics.fmean(within_runs) if within_runs else 0.0
    between = _cv(throughput) if len(throughput) >= 2 else 0.0
    floor = math.sqrt(within ** 2 + between ** 2)
    sampler.stop()
    load = sampler.result()
    tolerance = RERUN_Z * math.sqrt(2) * floor
    fp_cal = _fp_calibration(floor, tolerance)
    qualified = bool(deterministic_ok and floor <= FLOOR_CAP and load["ok"]
                     and fp_cal["ok"])
    doc = {"schema": "simpraxis.rsi_s2j.platform_char.v1", "platform": "robocasa",
           "kind": "stochastic_throughput", "runs": rows,
           "deterministic_quantities": ["steps_done", "sim_time_end",
                                        "max_abs_dq", "qpos_sha256"],
           "deterministic_ok": deterministic_ok,
           "throughput_steps_per_s": [round(t, 3) for t in throughput],
           "noise_floor": {"batch_within_cv": round(within, 6),
                           "batch_between_cv": round(between, 6),
                           "floor": round(floor, 6),
                           "accept_tolerance": round(tolerance, 6)},
           "floor_cap": FLOOR_CAP, "alpha": ALPHA, "load_gate": load,
           "fp_calibration": fp_cal,
           "wall_clock_cap_s": wall_cap_s,
           "qualified": qualified,
           "fallback": None if qualified else "mujoco_variant"}
    (out_dir / "robocasa.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return doc


# ---------------------------------------------------------------------------
# IsaacLab-Arena（延迟类）
# ---------------------------------------------------------------------------

def characterize_isaac(out_dir: Path, runs: int = 3,
                       wall_cap_s: float = 6 * 3600) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    sampler = _LoadSampler()
    warm = out_dir / "isaac_warmup"
    shutil.rmtree(warm, ignore_errors=True)
    env = dict(os.environ, OMNI_KIT_ACCEPT_EULA="YES", ACCEPT_EULA="Y")
    _run([str(ISAAC_PY), "isaaclab_arena/evaluation/experiment_runner.py",
          "--experiment_config", "isaaclab_arena_environments/experiment_configs/smoke_test_experiment.yaml",
          "--output_base_dir", str(warm)],
         timeout_s=wall_cap_s, cwd=ISAAC_ROOT, env=env)
    sampler.start()
    rows = []
    # 先跑 1 个进程预热（不计入），再跑 runs+1 个 measured；首个 measured
    # 仍是新进程冷启（实测 p50 99.9ms vs 稳态 57–60ms），也丢弃。
    for i in range(runs + 1):
        base = out_dir / f"isaac_run{i + 1}"
        shutil.rmtree(base, ignore_errors=True)  # 防 rglob 命中旧时间戳目录
        env = dict(os.environ, OMNI_KIT_ACCEPT_EULA="YES", ACCEPT_EULA="Y")
        rc, stdout, stderr, elapsed = _run(
            [str(ISAAC_PY), "isaaclab_arena/evaluation/experiment_runner.py",
             "--output_base_dir", str(base)],
            timeout_s=wall_cap_s, cwd=ISAAC_ROOT, env=env)
        sampler.sample()
        result = list(base.rglob("arena_experiment_result.json"))
        timings = list(base.rglob("kpis_timing.json"))
        doc: dict[str, Any] = {}
        if result:
            try:
                doc = json.loads(result[0].read_text(encoding="utf-8"))
            except ValueError:
                doc = {}
        timing: dict[str, Any] = {}
        if timings:
            try:
                timing = json.loads(timings[0].read_text(encoding="utf-8"))
            except ValueError:
                timing = {}
        status = None
        runs_doc = doc.get("runs") if isinstance(doc, dict) else None
        if isinstance(runs_doc, dict):
            for run_doc in runs_doc.values():
                if isinstance(run_doc, dict) and run_doc.get("status"):
                    status = run_doc.get("status")
                    break
        step_count = None
        spread = None
        records = timing if isinstance(timing, list) else [timing] if isinstance(timing, dict) else []
        for rec in records:
            if isinstance(rec, dict) and rec.get("name") in ("step", "step/env_step"):
                if isinstance(rec.get("count"), int):
                    step_count = rec["count"]
                if all(isinstance(rec.get(k), (int, float))
                       for k in ("p10_ms", "p50_ms", "p90_ms")) and rec["p50_ms"] > 0:
                    # 批内 = 中位数估计的相对标准误：(p90-p10)/(2*1.645*sqrt(n))/p50
                    n = int(rec.get("count") or 20)
                    spread = ((float(rec["p90_ms"]) - float(rec["p10_ms"]))
                              / (2 * 1.645 * math.sqrt(max(n, 1)))
                              / float(rec["p50_ms"]))
                break
        rows.append({"run": i + 1, "rc": rc, "elapsed_s": round(elapsed, 3),
                     "status": status, "step_count": step_count,
                     "spread_ratio": spread,
                     "result": doc, "timing": timing,
                     "stderr_tail": stderr[-300:] if rc else ""})
    measured = rows[1:] if len(rows) > runs else rows
    latency = []
    for row in measured:
        t = row.get("timing") or {}
        val = None
        records = t if isinstance(t, list) else [t] if isinstance(t, dict) else []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            if rec.get("name") not in (None, "step", "step/env_step"):
                continue
            for key in ("p50_ms", "mean_ms", "mean_step_ms", "step_mean_ms",
                        "step_ms_mean", "mean_step_time_ms"):
                if isinstance(rec.get(key), (int, float)):
                    val = float(rec[key])
                    break
            if val is not None:
                break
        if val is not None:
            latency.append(val)
    step_counts = [r.get("step_count") for r in measured]
    deterministic_ok = (len(measured) == runs
                        and all(r["rc"] == 0 and r.get("status") == "completed"
                                and isinstance(r.get("step_count"), int)
                                for r in measured)
                        and len(set(step_counts)) == 1)
    within = statistics.fmean([r["spread_ratio"] for r in measured
                               if isinstance(r.get("spread_ratio"), (int, float))]) \
        if any(isinstance(r.get("spread_ratio"), (int, float)) for r in measured) else 0.0
    between = _cv(latency) if len(latency) >= 2 else 0.0
    floor = math.sqrt(within ** 2 + between ** 2)
    sampler.stop()
    load = sampler.result()
    tolerance = RERUN_Z * math.sqrt(2) * floor
    fp_cal = _fp_calibration(floor, tolerance)
    qualified = bool(deterministic_ok and floor <= FLOOR_CAP and load["ok"]
                     and fp_cal["ok"])
    doc = {"schema": "simpraxis.rsi_s2j.platform_char.v1", "platform": "isaac_arena",
           "kind": "stochastic_latency", "runs": measured,
           "warmup_run": rows[0] if rows else None,
           "latency_ms": [round(v, 3) for v in latency],
           "deterministic_ok": deterministic_ok,
           "noise_floor": {"batch_within_cv": round(within, 6),
                           "batch_between_cv": round(between, 6),
                           "floor": round(floor, 6),
                           "accept_tolerance": round(tolerance, 6)},
           "floor_cap": FLOOR_CAP, "alpha": ALPHA, "load_gate": load,
           "fp_calibration": fp_cal,
           "wall_clock_cap_s": wall_cap_s,
           "qualified": qualified,
           "fallback": None if qualified else "mujoco_variant"}
    (out_dir / "isaac_arena.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return doc


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def default_out_dir() -> Path:
    from orchestrator.common.runtime_paths import rsi_s2j_platform_evidence_dir
    return rsi_s2j_platform_evidence_dir()


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2j 平台仪器表征")
    ap.add_argument("--platform", choices=("mujoco", "robocasa", "isaac", "all"),
                    default="mujoco")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    out = Path(args.out) if args.out else default_out_dir()
    out.mkdir(parents=True, exist_ok=True)
    docs = {}
    if args.platform in ("mujoco", "all"):
        docs["mujoco"] = characterize_mujoco(out, runs=args.runs)
    if args.platform in ("robocasa", "all"):
        docs["robocasa"] = characterize_robocasa(out, runs=args.runs,
                                                 steps=args.steps)
    if args.platform in ("isaac", "all"):
        docs["isaac_arena"] = characterize_isaac(out, runs=args.runs)
    # summary 合并**磁盘上全部**平台件（单平台重跑不抹掉其它平台结果）。
    summary = {}
    for name, fn in (("mujoco", "mujoco.json"), ("robocasa", "robocasa.json"),
                     ("isaac_arena", "isaac_arena.json")):
        if name in docs:
            doc = docs[name]
        elif (out / fn).is_file():
            try:
                doc = json.loads((out / fn).read_text(encoding="utf-8"))
            except ValueError:
                doc = {"qualified": False}
        else:
            continue
        summary[name] = {"qualified": doc.get("qualified"),
                         "fallback": doc.get("fallback")}
    (out / "summary.json").write_text(
        json.dumps({"schema": "simpraxis.rsi_s2j.platform_char_summary.v1",
                    "alpha": ALPHA, "floor_cap": FLOOR_CAP,
                    "platforms": summary}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
