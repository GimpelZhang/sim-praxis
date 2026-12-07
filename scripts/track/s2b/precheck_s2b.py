#!/usr/bin/env python3
"""S2-B1 阶段 2 四闸预检（计划 §3.2；AC-09）。

四闸（任务级全跑）：

1. **状态判据噪声表征**：判据量的确定性/统计类分层——物理状态判据在本域按
   确定性量口径（同 seed 复现 <1e-6，由 ``host_rerun`` 在基线期复核）；
   本闸验证验收四层件齐备且正控过。
2. **验收干跑**：正控（合格 record 判 success）+ 负控（逐理由码拒）。
3. **可答性**：D 集每任务的任务书字段 vs 交付 schema 逐字段核对
   （E5 投递缺陷教训在阶段级沿用）。
4. **负载门**：GPU 显存水位 + CPU loadavg 采样（自负载基线 + 裕度）。

产物 ``evidence/stage/precheck.json``（ok/problems/gates）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_baseline_prereg_dir, rsi_s2b1_calibration_evidence_dir,
    rsi_s2b1_stage_evidence_dir)

from scripts.track.s2b import acceptance_state as AS  # noqa: E402
from scripts.track.s2b import briefs as B  # noqa: E402

SCHEMA = "simpraxis.s2b1.precheck.v1"
GPU_REST_LIMIT_MIB = 200


def gate_state_criteria() -> dict:
    checks = {
        "four_layer_modules": all(hasattr(AS, name) for name in
                                  ("build_record", "evaluate", "agreement",
                                   "judge_accuracy")),
        "deterministic_record": AS.build_record(
            initial_position=[0, 0, 0], final_position=[0.2, 0, 0],
            target_position=[0.2, 0, 0], max_penetration=0.0,
            trajectory_steps=20, trajectory_complete=True) == AS.build_record(
            initial_position=[0, 0, 0], final_position=[0.2, 0, 0],
            target_position=[0.2, 0, 0], max_penetration=0.0,
            trajectory_steps=20, trajectory_complete=True),
    }
    return {"ok": all(checks.values()), "checks": checks,
            "policy": ("状态判据为确定性量：同 seed 复现 <1e-6（host_rerun）；"
                       "统计类量走 S2h 方差分量噪声底")}


def gate_acceptance_dryrun() -> dict:
    good = AS.build_record(initial_position=[0, 0, 0],
                           final_position=[0.2, 0, 0],
                           target_position=[0.2, 0, 0],
                           max_penetration=0.0, trajectory_steps=20,
                           trajectory_complete=True)
    positive = AS.evaluate(good)["success"]
    negatives = {}
    bad = dict(good, object_displacement=0.0)
    negatives["displacement"] = AS.evaluate(bad)["success"]
    bad = dict(good, final_pose_in_region=False)
    negatives["pose"] = AS.evaluate(bad)["success"]
    bad = dict(good, penetration_violations=1)
    negatives["penetration"] = AS.evaluate(bad)["success"]
    bad = dict(good, trajectory_complete=False)
    negatives["trajectory"] = AS.evaluate(bad)["success"]
    ok = positive and not any(negatives.values())
    return {"ok": ok, "positive_control": positive,
            "negative_controls": negatives}


def gate_answerability(d_set: Mapping[str, Any]) -> dict:
    problems = []
    tasks = d_set.get("tasks") or []
    if len(tasks) < 5:
        problems.append("TASKS_LT_5")
    for task in tasks:
        tid = task.get("task_id")
        for key in ("objective", "state_thresholds", "base_scene",
                    "stages", "batch_n", "hidden_band", "demo_scenario",
                    "state_criteria", "batch_acceptance"):
            if not task.get(key):
                problems.append(f"{tid}:MISSING_{key.upper()}")
        thresholds = task.get("state_thresholds") or {}
        if int(thresholds.get("min_trajectory_steps") or 0) < 20:
            problems.append(f"{tid}:MIN_TRAJECTORY_STEPS_LT_20")
        for stage in task.get("stages") or []:
            if stage not in B.STAGE_KEYS:
                problems.append(f"{tid}:UNKNOWN_STAGE_{stage}")
            else:
                brief = B.stage_brief(chain={"key": task.get("chain")},
                                      stage=stage, task=task,
                                      thresholds=AS.StateThresholds())
                if not brief.get("deliverable_schema"):
                    problems.append(f"{tid}:{stage}:NO_SCHEMA")
    return {"ok": not problems, "problems": sorted(set(problems)),
            "n_tasks": len(tasks)}


def _gpu_mib() -> "int | None":
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15)
        if out.returncode != 0:
            return None
        return int(str(out.stdout).strip().splitlines()[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def gate_load(samples: int = 3, interval_s: float = 1.0) -> dict:
    gpu = []
    for i in range(max(1, samples)):
        gpu.append(_gpu_mib())
        if i + 1 < samples:
            time.sleep(interval_s)
    loads = [os.getloadavg()[0] for _ in range(samples)]
    known = [g for g in gpu if g is not None]
    ok = bool(known) and max(known) <= GPU_REST_LIMIT_MIB
    return {"ok": ok, "gpu_used_mib": gpu, "loadavg_1m": loads,
            "limit_mib": GPU_REST_LIMIT_MIB,
            "note": "宿主空闲基线；阶段末另测 ≤200MiB 收尾"}


def gate_calibration(calibration_path: Path | None = None) -> dict:
    calib = Path(calibration_path) if calibration_path else (
        rsi_s2b1_calibration_evidence_dir() / "calibration.json")
    if not calib.is_file():
        return {"ok": False, "problems": ["CALIBRATION_MISSING"]}
    doc = json.loads(calib.read_text(encoding="utf-8"))
    problems = []
    for key, chain in (doc.get("chains") or {}).items():
        if not (chain.get("stages") or []):
            problems.append(f"{key}:NO_STAGES")
        if chain.get("stage_first_pass_rate") is None:
            problems.append(f"{key}:NO_FIRST_PASS_RATE")
    return {"ok": not problems, "problems": problems,
            "chains": sorted((doc.get("chains") or {}))}


def precheck(*, d_set_path: Path | None = None,
             calibration_path: Path | None = None) -> dict:
    d_path = Path(d_set_path or (rsi_s2b1_baseline_prereg_dir() / "d_set.json"))
    d_set = json.loads(d_path.read_text(encoding="utf-8")) if d_path.is_file() else {}
    gates = {
        "calibration_first": gate_calibration(calibration_path),
        "state_criteria": gate_state_criteria(),
        "acceptance_dryrun": gate_acceptance_dryrun(),
        "answerability": gate_answerability(d_set),
        "load": gate_load(),
    }
    problems = []
    for name, gate in gates.items():
        if not gate.get("ok"):
            problems.append(name)
    return {"schema": SCHEMA, "created_iso": utc_now_iso_z(),
            "ok": not problems, "problems": problems, "gates": gates}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 四闸预检")
    ap.add_argument("--d-set", default="")
    ap.add_argument("--report", default="")
    ap.add_argument("--calibration", default="")
    args = ap.parse_args(argv)
    res = precheck(d_set_path=Path(args.d_set) if args.d_set else None,
                   calibration_path=Path(args.calibration) if args.calibration else None)
    out = Path(args.report) if args.report else (
        rsi_s2b1_stage_evidence_dir() / "precheck.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2,
                              sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"written": str(out), "ok": res["ok"],
                      "problems": res["problems"]}, ensure_ascii=False))
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
