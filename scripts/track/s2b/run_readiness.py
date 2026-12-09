#!/usr/bin/env python3
"""S2-B1 阶段 5：READINESS 机判装配器（非冻结编排层）。

读取 `evidence/baseline/*/loop_result.json`，把 run_baseline 的记录规范化为
冻结 `analyze_headroom_s2b.judge` 的输入（judge_pairs 从 outcomes 派生），
并附加：

* 触发器真复跑对照（`evidence/baseline_trigger/`，原读数保留并列）；
* 可达性 5b 门控注解（share<0.5 → 5b 不开，判词写「余量在声明变异面之外」）；
* 混合 rev provenance（每任务记录 run 来源）。

输出 `evidence/stage/readiness.json`（0600）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_baseline_evidence_dir, rsi_s2b1_stage_evidence_dir)

from scripts.track.s2b import analyze_headroom_s2b as AH  # noqa: E402
from scripts.track.s2b import lock_s2b as LOCK  # noqa: E402
from scripts.track.s2b import reachability as REACH  # noqa: E402

SCHEMA = "simpraxis.s2b1.readiness.v1"


def normalize(result: Mapping[str, Any]) -> dict:
    """loop_result → AH.judge 输入（judge_pairs 从 outcomes 派生）。"""
    judge_pairs = []
    for outcome in result.get("outcomes") or []:
        judge = outcome.get("judge")
        if isinstance(judge, Mapping) and "agree" in judge:
            judge_pairs.append(judge)
    return {
        **{k: result.get(k) for k in
           ("task_id", "state", "first_attempt", "stage_first_failure",
            "sessions", "tokens", "cost_usd", "avoidable_retries",
            "instrument_blocked", "failure_summary")},
        "attempts": list(result.get("attempts") or []),
        "judge_pairs": judge_pairs,
        "judge_accuracy": result.get("judge_accuracy"),
    }


def load(root: Path) -> "dict[str, dict]":
    out = {}
    for path in sorted(Path(root).glob("*/loop_result.json")):
        out[path.parent.name] = normalize(
            json.loads(path.read_text(encoding="utf-8")))
    return out


def _full_rate(task_dir: Path) -> "float | None":
    """从响应件全 20 场景位姿复算成功率（非 host_rerun 抽样）。"""
    from scripts.track.s2b import acceptance_state as AS
    for path in sorted(task_dir.glob("T1-BATCH_response_a*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        scenes = doc.get("per_scene") or []
        if not scenes:
            continue
        th = AS.StateThresholds(min_trajectory_steps=20)
        ok = n = 0
        for scene in scenes:
            sr = (scene or {}).get("state_record") or {}
            try:
                rec = AS.build_record(
                    initial_position=sr["object_pos_init"],
                    final_position=sr["object_pos_final"],
                    target_position=sr["target_pos"],
                    max_penetration=sr["max_penetration"],
                    trajectory_steps=sr["trajectory_steps"],
                    trajectory_complete=sr["trajectory_complete"],
                    thresholds=th)
                ok += int(AS.evaluate(rec, th)["success"])
                n += 1
            except (KeyError, TypeError, ValueError):
                continue
        return (ok / n) if n else None
    return None


def trigger_comparison(base: Path) -> "dict[str, Any]":
    orig = base / "libero_variant" / "loop_result.json"
    trig = base.parent / "baseline_trigger" / "libero_variant" / "loop_result.json"
    if not (orig.is_file() and trig.is_file()):
        return {"available": False}
    def _rate(path: Path) -> "float | None":
        doc = json.loads(path.read_text(encoding="utf-8"))
        hr = path.parent / "host_rerun.json"
        if hr.is_file():
            h = json.loads(hr.read_text(encoding="utf-8"))
            if h.get("n_checked"):
                return h["recomputed_successes"] / h["n_checked"]
        return None
    return {"available": True,
            "original_rate": _rate(orig),
            "trigger_rerun_rate": _rate(trig),
            "original_full_rate": _full_rate(orig.parent),
            "trigger_full_rate": _full_rate(trig.parent),
            "original": json.loads(orig.read_text(encoding="utf-8")),
            "trigger_rerun": json.loads(trig.read_text(encoding="utf-8")),
            "note": "触发器真复跑：同任务/同规格的分布级对照；原读数保留并列"}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 READINESS 装配器")
    ap.add_argument("--results-root", default="")
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)
    base = Path(args.results_root) if args.results_root else \
        rsi_s2b1_baseline_evidence_dir()
    results = load(base)
    lock = LOCK.verify()
    out = AH.judge(results, precheck_ok=True, h_set_ok=True,
                   lock_ok=bool(lock.get("ready_for_paid")))
    out["schema"] = SCHEMA
    out["lock"] = {"ready_for_paid": lock.get("ready_for_paid"),
                   "rules_sha256": lock.get("rules_sha256")}
    comp = trigger_comparison(base)
    out["trigger_comparison"] = comp
    if comp.get("available"):
        orig = comp["original"]
        trig = comp["trigger_rerun"]
        n = len(results)
        base_first = sum(1 for r in results.values() if r.get("first_attempt"))
        trig_first = (base_first
                      - int(bool(orig.get("first_attempt")))
                      + int(bool(trig.get("first_attempt"))))
        rates = sorted({round(base_first / n, 4), round(trig_first / n, 4)})
        out["first_pass_rate_interval"] = rates
        out["libero_class"] = "TRIGGER_REPAIR_JUDGE_MISMATCH"
        # 两种 draw 下的失败分布/可达性
        counts_a = dict((out.get("failure_summary") or {}).get("counts") or {})
        counts_b = dict(counts_a)
        # trigger 首败实为 BATCH_RECOMPUTE_MISMATCH（actor 15 vs host 13），
        # 归 JUDGE_MISMATCH（harness 可达），不是 OBJECTIVE_UNMET。
        counts_b["JUDGE_MISMATCH"] = counts_b.get("JUDGE_MISMATCH", 0) + 1
        shares = sorted({round(REACH.analyze({"counts": counts_a})
                               ["harness_reachable_share"] or 0.0, 4),
                         round(REACH.analyze({"counts": counts_b})
                               ["harness_reachable_share"] or 0.0, 4)})
        out["harness_share_interval"] = shares
        out["verdict_robust"] = (len(rates) == 1 or
                                 max(rates) < 1.0) and max(shares) < 0.5
    reach = out.get("reachability") or {}
    out["five_b_gate"] = ("OPEN" if reach.get("five_b_eligible")
                          else "CLOSED_MODEL_SIDE")
    if out.get("verdict") == "HEADROOM_AVAILABLE" and not reach.get("five_b_eligible"):
        out["verdict_note"] = (
            "余量存在于系统但主要位于声明的变异面之外（harness share "
            f"{reach.get('harness_reachable_share')} < 0.5）；按预注册 5b 不开，"
            "转用户裁（下一步杠杆=模型选型，硬规则 1 范畴）")
    path = Path(args.report) if args.report else (
        rsi_s2b1_stage_evidence_dir() / "readiness.json")
    fsutil.atomic_write_text(
        path, json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600)
    print(json.dumps({k: out.get(k) for k in
                      ("verdict", "main_metric", "first_pass_rate",
                       "five_b_gate", "verdict_note")},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
