#!/usr/bin/env python3
"""S2-B1 阶段 5：R2 READINESS 机判（计划 §3.5；顺序门，零 LLM）。

顺序（冻结）：
1. ``BLOCKED``：预检/仪器/供应商/样本不全——归因绑定，不进入余量判定；
2. 首过率 <1 → ``HEADROOM_AVAILABLE``（主指标=首过率；附失败类分布与
   自主判断准确率副轴，供 5b 变异面定向）；
3. 成本门（任一任务成本 >1.5×中位，或可避免重试 ≥2）→ ``HEADROOM_AVAILABLE``
   （主指标=成本）；
4. 否则 ``SATURATED_NO_HEADROOM``。

判据零漂移：本模块只读 loop_result，不改阈值、不重跑取优。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_baseline_evidence_dir, rsi_s2b1_campaigns_evidence_dir,
    rsi_s2b1_stage_evidence_dir)

from scripts.track.s2b import failure_taxonomy as FT  # noqa: E402
from scripts.track.s2b import reachability as REACH  # noqa: E402

SCHEMA = "simpraxis.s2b1.headroom_judgment.v1"
COST_FACTOR = 1.5
AVOIDABLE_RETRY_LIMIT = 2
EXPECTED_TASKS = 5


class JudgeError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _task_cost(result: Mapping[str, Any]) -> float:
    return float(result.get("tokens") or 0)


def _blocked(results: Mapping[str, Mapping[str, Any]],
             *, precheck_ok: bool, h_set_ok: bool, lock_ok: bool) -> "list[str]":
    codes = []
    if not lock_ok:
        codes.append("LOCK_NOT_READY")
    if not precheck_ok:
        codes.append("PRECHECK_NOT_GREEN")
    if not h_set_ok:
        codes.append("H_SET_NOT_SEALED")
    if len(results) < EXPECTED_TASKS:
        codes.append("TASKS_INCOMPLETE")
    for tid, res in results.items():
        state = str(res.get("state") or "")
        if state.startswith("BLOCKED"):
            codes.append(f"{tid}:{state}")
        if res.get("instrument_blocked"):
            codes.append(f"{tid}:BLOCKED_INSTRUMENT")
    return codes


def _judge_accuracy(results: Mapping[str, Mapping[str, Any]]) -> "dict[str, Any]":
    n = agree = 0
    for res in results.values():
        for pair in res.get("judge_pairs") or []:
            if "agree" not in pair:
                raise JudgeError("JUDGE_PAIR_SHAPE", "缺 agree")
            n += 1
            agree += bool(pair["agree"])
    return {"n": n, "agree": agree, "rate": (agree / n) if n else None}


def _failure_summary(results: Mapping[str, Mapping[str, Any]]) -> dict:
    attempts = []
    for res in results.values():
        for attempt in res.get("attempts") or []:
            if attempt.get("failure_class"):
                attempts.append({"failure_class": attempt["failure_class"]})
    return FT.summarize(attempts)


def judge(results: Mapping[str, Mapping[str, Any]], *,
          precheck_ok: bool = True, h_set_ok: bool = True,
          lock_ok: bool = True) -> "dict[str, Any]":
    blocked = _blocked(results, precheck_ok=precheck_ok,
                       h_set_ok=h_set_ok, lock_ok=lock_ok)
    fail_summary = _failure_summary(results)
    out: "dict[str, Any]" = {
        "schema": SCHEMA,
        "n_tasks": len(results),
        "blocked": blocked,
        "failure_summary": fail_summary,
        "judge_accuracy": _judge_accuracy(results),
        "reachability": REACH.analyze(fail_summary),
    }
    if blocked:
        out.update(verdict="BLOCKED", reason="归因绑定：预检/仪器/供应商/样本不全",
                   main_metric=None)
        return out
    first_pass = [bool(res.get("first_attempt")) for res in results.values()]
    rate = sum(first_pass) / len(first_pass)
    out["first_pass_rate"] = rate
    out["stage_first_failures"] = {
        tid: res.get("stage_first_failure") for tid, res in results.items()
        if res.get("stage_first_failure")}
    if rate < 1.0:
        out.update(
            verdict="HEADROOM_AVAILABLE",
            main_metric="first_pass_rate",
            reason=(f"任务级首过率 {rate:.2f} < 1；失败类分布与自主判断准确率"
                    "作为副轴供 5b 变异面定向"))
        return out
    costs = {tid: _task_cost(res) for tid, res in results.items()}
    med = statistics.median(costs.values())
    over = [tid for tid, c in costs.items() if med and c > COST_FACTOR * med]
    retries = sum(int(res.get("avoidable_retries") or 0)
                  for res in results.values())
    out["cost"] = {"tokens": costs, "median": med,
                   "over_1_5x": over, "avoidable_retries": retries}
    if over or retries >= AVOIDABLE_RETRY_LIMIT:
        out.update(verdict="HEADROOM_AVAILABLE", main_metric="cost",
                   reason=(f"全首过但成本轴有余量（>1.5×中位：{over}；"
                           f"可避免重试 {retries}）"))
        return out
    out.update(verdict="SATURATED_NO_HEADROOM", main_metric=None,
               reason=("5 任务全首过、成本无超阈、可避免重试不足："
                       "原型域亦无可测余量"))
    return out


def load_results(root: Path | None = None) -> "dict[str, dict[str, Any]]":
    base = Path(root or rsi_s2b1_baseline_evidence_dir())
    out = {}
    for result_path in sorted(base.glob("*/loop_result.json")):
        doc = json.loads(result_path.read_text(encoding="utf-8"))
        tid = doc.get("task_id") or result_path.parent.name
        out[tid] = doc
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 READINESS 机判")
    ap.add_argument("--results-root", default="")
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)
    results = load_results(Path(args.results_root) if args.results_root else None)
    res = judge(results)
    text = json.dumps(res, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if res["verdict"] != "BLOCKED" else 3


if __name__ == "__main__":
    sys.exit(main())
