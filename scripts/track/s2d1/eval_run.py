#!/usr/bin/env python3
"""RSI-S2D1 评测驱动：对候选 harness 在指定 split 上跑双试并聚合结果。

用法（宿主 simpraxis venv）：
  python -m scripts.track.s2d1.eval_run --harness DIR --split validation \
      --run-id base_h0_val --trials 2 [--workers 1] [--units u1,u2] [--resume]

worker 用冻结 VLA venv（spec.LIBERO_VENV_PYTHON）以 libero_engine 模块运行。
结果落 $root/evaluations/<run-id>/eval_result.json。
长跑请由 scripts/ops/run_watched.sh 包装；本驱动每 30s 打心跳。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2d1_evaluations_dir, rsi_s2d1_instruments_dir)

from scripts.track.s2d1 import spec as S  # noqa: E402


def _sha_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _partition(items: list, w: int) -> list[list]:
    buckets = [[] for _ in range(max(1, w))]
    for i, x in enumerate(items):
        buckets[i % len(buckets)].append(x)
    return [b for b in buckets if b]


def _worker_env() -> "dict[str, str]":
    env = dict(os.environ)
    parts = [str(REPO), S.LIBERO_DEPS, S.LIBERO_TOUR]
    env["PYTHONPATH"] = os.pathsep.join(parts + [env.get("PYTHONPATH", "")]).strip(os.pathsep)
    env["MUJOCO_GL"] = "egl"
    env["PYOPENGL_PLATFORM"] = "egl"
    env["LIBERO_CONFIG_PATH"] = str(REPO / "scripts/track/s2d1/libero_config")
    env["PYTHONUNBUFFERED"] = "1"
    return env


def run_eval(*, harness_dir: Path, split: str, run_id: str, trials: int = 2,
             workers: int = 1, units: "list[str] | None" = None,
             resume: bool = False, out_dir: "Path | None" = None,
             manifest_path: "Path | None" = None,
             max_wall_s_per_trial: int = 6 * 3600) -> "dict[str, Any]":
    harness_dir = Path(harness_dir).resolve()
    manifest_path = Path(manifest_path) if manifest_path else (
        rsi_s2d1_instruments_dir() / "splits" / f"{split}.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_sha = _sha_file(manifest_path)
    out_dir = Path(out_dir) if out_dir else (rsi_s2d1_evaluations_dir() / run_id)
    fsutil.ensure_private_dir(out_dir, mode=0o700)
    frames_root = out_dir / "frames"
    logs_dir = out_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    fsutil.ensure_private_dir(frames_root, mode=0o700)

    all_units = list(manifest["units"])
    if units:
        want = set(units)
        all_units = [u for u in all_units if u["unit_id"] in want]
    if not all_units:
        raise ValueError("no units selected")

    from scripts.track.s2d1 import harness_api as HA
    hsha = HA.harness_tree_sha(harness_dir)
    hscan = HA.scan_harness_tree(harness_dir)
    if not hscan["ok"]:
        raise ValueError("HARNESS_SCAN_FAILED: " + "; ".join(hscan["problems"]))

    trial_list = list(range(int(trials)))
    started = utc_now_iso_z()
    t0 = time.time()
    driver_log = logs_dir / "driver.log"

    def _print(msg: str) -> None:
        line = f"[s2d1-eval {run_id}] {utc_now_iso_z()} {msg}"
        print(line, flush=True)
        with open(driver_log, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    _print(f"start harness={harness_dir} sha={hsha[:12]} split={split} "
           f"units={len(all_units)} trials={trials} workers={workers}")

    stop_hb = threading.Event()

    def _hb() -> None:
        while not stop_hb.wait(30):
            done = sum(1 for p in out_dir.glob("*_summary.json")
                       if p.name.endswith("_summary.json"))
            _print(f"heartbeat done_summaries={done}/{len(all_units) * trials} "
                   f"elapsed={round(time.time() - t0, 1)}s")

    hb = threading.Thread(target=_hb, daemon=True)
    hb.start()

    env = _worker_env()
    try:
        for trial in trial_list:
            buckets = _partition(all_units, workers)
            procs = []
            for b_idx, bucket in enumerate(buckets):
                unit_ids = ",".join(u["unit_id"] for u in bucket)
                logp = logs_dir / f"worker_t{trial}_w{b_idx}.log"
                cmd = [
                    S.LIBERO_VENV_PYTHON, "-m", "scripts.track.s2d1.libero_engine",
                    "--harness", str(harness_dir), "--manifest", str(manifest_path),
                    "--units", unit_ids, "--trial", str(trial),
                    "--out-dir", str(out_dir), "--frames-root", str(frames_root),
                ]
                if resume:
                    cmd.append("--resume")
                fh = open(logp, "ab")
                proc = subprocess.Popen(cmd, cwd=str(REPO), env=env,
                                        stdout=fh, stderr=subprocess.STDOUT)
                procs.append((proc, fh, logp, b_idx, unit_ids))
                _print(f"spawn trial={trial} worker={b_idx} units={unit_ids} "
                       f"pid={proc.pid} log={logp.name}")
            deadline = time.time() + max_wall_s_per_trial
            failed = False
            for proc, fh, logp, b_idx, unit_ids in procs:
                remaining = max(1.0, deadline - time.time())
                try:
                    rc = proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    rc = -9
                    _print(f"TIMEOUT trial={trial} worker={b_idx} killed")
                fh.close()
                _print(f"exit trial={trial} worker={b_idx} rc={rc} log={logp.name}")
                if rc != 0:
                    failed = True
            if failed:
                raise RuntimeError(f"worker failed on trial {trial}; see {logs_dir}")
    finally:
        stop_hb.set()
        hb.join(timeout=2)

    # aggregate
    per_unit = []
    problems = []
    total_steps = 0
    total_wall = 0.0
    for u in all_units:
        uid = u["unit_id"]
        trial_recs = []
        for t in trial_list:
            sp = out_dir / f"{uid}_t{t}_summary.json"
            if not sp.is_file():
                problems.append(f"MISSING_SUMMARY:{uid}:t{t}")
                trial_recs.append({"trial": t, "missing": True, "success": False})
                continue
            s = json.loads(sp.read_text(encoding="utf-8"))
            if s.get("harness_tree_sha256") != hsha:
                problems.append(f"HARNESS_SHA_MISMATCH:{uid}:t{t}")
            if s.get("env_error"):
                problems.append(f"ENV_ERROR:{uid}:t{t}:{s['env_error'][:120]}")
            trial_recs.append({
                "trial": t,
                "success": bool(s.get("success")),
                "env_success": bool(s.get("env_success")),
                "checks": s.get("checks"),
                "steps": s.get("steps"),
                "query_count": s.get("query_count"),
                "wallclock_s": s.get("wallclock_s"),
                "harness_error": s.get("harness_error"),
                "env_error": s.get("env_error"),
                "max_penetration": s.get("max_penetration"),
                "object_displacement_m": s.get("object_displacement_m"),
                "dist_to_target_m": s.get("dist_to_target_m"),
                "state_record": s.get("state_record"),
                "summary_path": str(sp),
            })
            total_steps += int(s.get("steps") or 0)
            total_wall += float(s.get("wallclock_s") or 0.0)
        succ = [bool(r.get("success")) for r in trial_recs if not r.get("missing")]
        y = (sum(1.0 for x in succ if x) / len(succ)) if succ else None
        per_unit.append({
            "unit_id": uid, "scene_id": u.get("scene_id"),
            "task_id": u.get("task_id"), "index": u.get("index"),
            "trials": trial_recs, "y": y,
            "success_count": sum(1 for x in succ if x),
            "n_trials": len(trial_list),
        })

    finished = utc_now_iso_z()
    result = {
        "schema": S.SCHEMA_EVAL,
        "run_id": run_id,
        "split": split,
        "manifest_path": str(manifest_path),
        "manifest_sha256": manifest_sha,
        "harness_dir": str(harness_dir),
        "harness_tree_sha256": hsha,
        "harness_files": hscan["files"],
        "model_id": S.LIBERO_MODEL_ID,
        "model_path": S.LIBERO_MODEL_PATH,
        "started_iso": started,
        "finished_iso": finished,
        "wall_s": round(time.time() - t0, 2),
        "trials_per_unit": len(trial_list),
        "workers": int(workers),
        "n_units": len(per_unit),
        "successes": sum(float(x["y"] or 0.0) for x in per_unit),
        "rate": round(sum(float(x["y"] or 0.0) for x in per_unit)
                      / max(1, len(per_unit)), 6),
        "complete": not problems,
        "problems": problems,
        "total_env_steps": total_steps,
        "total_episode_wall_s": round(total_wall, 2),
        "per_unit": per_unit,
        "thresholds": S.thresholds(),
        "max_steps": S.MAX_STEPS,
        "num_wait_steps": S.NUM_WAIT_STEPS,
    }
    fsutil.atomic_write_text(
        out_dir / "eval_result.json",
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    _print(f"done units={len(per_unit)} rate={result['rate']} problems={len(problems)} "
           f"wall_s={result['wall_s']}")
    return result


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 LIBERO eval driver")
    ap.add_argument("--harness", required=True)
    ap.add_argument("--split", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--trials", type=int, default=S.TRIALS_PER_UNIT)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--units", default="")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--manifest", default="")
    ap.add_argument("--max-wall-s-per-trial", type=int, default=6 * 3600)
    args = ap.parse_args(argv)
    res = run_eval(
        harness_dir=Path(args.harness), split=args.split, run_id=args.run_id,
        trials=args.trials, workers=args.workers,
        units=[x.strip() for x in args.units.split(",") if x.strip()] or None,
        resume=args.resume,
        out_dir=Path(args.out_dir) if args.out_dir else None,
        manifest_path=Path(args.manifest) if args.manifest else None,
        max_wall_s_per_trial=args.max_wall_s_per_trial)
    print(json.dumps({k: res[k] for k in (
        "run_id", "split", "n_units", "rate", "complete", "problems",
        "wall_s", "harness_tree_sha256")}, ensure_ascii=False, indent=2))
    return 0 if res["complete"] else 3


if __name__ == "__main__":
    sys.exit(main())
