#!/usr/bin/env python3
"""S2-B1 阶段 1 读数汇总：chain_result → calibration.json（零 LLM）。

产出（``$DATA_ROOT/rsi_s2b1/evidence/calibration/calibration.json``）：

* 每链 stages[{stage, first_attempt, ok, failure_class, attempts}]；
* 失败类分布（八枚举，HARNESS_BUG 唯一仪器类）；
* 会话数 / tokens / USD（缺失=null，不补零）/ 墙钟；
* ``stage_first_pass_rate``（阶段首过率，D 集定档的唯一输入）。

纪律：只做读数转写，不改判定、不重跑取优；superseded 件单列。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_calibration_evidence_dir)

from scripts.track.s2b import failure_taxonomy as FT  # noqa: E402

SCHEMA = "simpraxis.s2b1.calibration.v1"


def summarize_chain(result: Mapping[str, Any]) -> dict:
    outcomes = list(result.get("outcomes") or [])
    stages = []
    for outcome in outcomes:
        stages.append({
            "stage": outcome.get("stage"),
            "first_attempt": bool(outcome.get("ok"))
                             and int(outcome.get("repairs") or 0) == 0,
            "ok": bool(outcome.get("ok")),
            "repairs": int(outcome.get("repairs") or 0),
            "session_rc": outcome.get("session_rc"),
            "hit_max_turns": bool(outcome.get("hit_max_turns")),
            "failure_class": outcome.get("failure_class"),
            "attempts": int(outcome.get("attempts") or 0),
        })
    # 未执行到的触点（链提前失败）：按预注册口径**计为未首过**（保守），
    # 同时在 stages 里以 untested 占位，保证分母=完整阶段集。
    executed = {s["stage"] for s in stages}
    expected = list(result.get("stages") or [])
    untested = [s for s in expected if s not in executed]
    for stage in untested:
        stages.append({"stage": stage, "first_attempt": False, "ok": False,
                       "repairs": 0, "failure_class": None,
                       "session_rc": None, "hit_max_turns": False,
                       "untested": True})
    attempts = [{"failure_class": s["failure_class"]}
                for s in stages if s.get("failure_class")]
    return {
        "chain": result.get("chain"),
        "task_id": result.get("task_id"),
        "stages": stages,
        "untested_stages": untested,
        "stage_first_pass_rate": (
            sum(1 for s in stages if s["first_attempt"]) / len(stages)
            if stages else None),
        "untested_counted_as_fail": True,
        "first_attempt_all": all(s["first_attempt"] for s in stages)
                             if stages else False,
        "stage_first_failure": result.get("stage_first_failure"),
        "failure_summary": FT.summarize(attempts),
        "sessions": int(result.get("sessions") or 0),
        "tokens": int(result.get("tokens") or 0),
        "cost_usd": result.get("cost_usd"),
    }


def merge_chain_results(results: "list[Mapping[str, Any]]") -> dict:
    """同一链的多次 run（如仪器失效重跑）合并为一份读数。

    阶段级：优先取 ``preloaded=False`` 的真实执行记录（同阶段多条时后者胜，
    即重跑读数覆盖预载占位）；会话/tokens/USD 逐 run 求和（消耗发生即计）。
    """
    if not results:
        raise ValueError("空输入")
    chain = str(results[0].get("chain") or "UNKNOWN")
    if any(str(r.get("chain") or "UNKNOWN") != chain for r in results):
        raise ValueError("merge_chain_results 只接受同链")
    by_stage: "dict[str, dict]" = {}
    for result in results:
        for outcome in result.get("outcomes") or []:
            stage = outcome.get("stage")
            prior = by_stage.get(stage)
            # 真实执行记录总是覆盖（后续重跑为有效读数）；preloaded 只补缺。
            if prior is None or not outcome.get("preloaded"):
                by_stage[stage] = dict(outcome)
    merged = {
        "schema": results[0].get("schema"),
        "chain": chain,
        "task_id": results[0].get("task_id"),
        "stages": list(results[-1].get("stages") or []),
        "outcomes": [by_stage[s] for s in
                     (list(results[-1].get("stages") or []) or sorted(by_stage))
                     if s in by_stage],
        "first_attempt": all(bool(o.get("ok")) for o in by_stage.values()),
        "stage_first_failure": next(
            (o["stage"] for o in (by_stage[s] for s in by_stage)
             if not o.get("ok")), None),
        "sessions": sum(int(r.get("sessions") or 0) for r in results),
        "tokens": sum(int(r.get("tokens") or 0) for r in results),
        "cost_usd": (sum(float(r["cost_usd"]) for r in results
                        if r.get("cost_usd") is not None)
                     if any(r.get("cost_usd") is not None for r in results)
                     else None),
    }
    return merged


def summarize(results: "list[Mapping[str, Any]]",
              *, sources: "list[dict[str, Any]] | None" = None) -> dict:
    if not results:
        raise ValueError("无 chain_result 输入")
    grouped: "dict[str, list]" = {}
    for result in results:
        grouped.setdefault(str(result.get("chain") or "UNKNOWN"), []).append(result)
    chains = {key: summarize_chain(merge_chain_results(group))
              for key, group in grouped.items()}
    return {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "chains": chains,
        "sources": list(sources or []),
        "note": ("校准读数只用于难度定档（dset），不直接入 R2 基线判词；"
                 "未执行触点记 untested，不冒充失败/首过；"
                 "superseded 读数见同目录 calibration_superseded_*.json"),
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 校准读数汇总")
    ap.add_argument("results", nargs="+", help="chain_result.json 路径")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    docs = []
    sources = []
    for p in args.results:
        path = Path(p)
        raw = path.read_bytes()
        docs.append(json.loads(raw.decode("utf-8")))
        sources.append({"path": str(path),
                        "sha256": hashlib.sha256(raw).hexdigest()})
    doc = summarize(docs, sources=sources)
    out = Path(args.out) if args.out else (
        rsi_s2b1_calibration_evidence_dir() / "calibration.json")
    fsutil.atomic_write_text(
        out, json.dumps(doc, ensure_ascii=False, indent=2,
                        sort_keys=True) + "\n", mode=0o600)
    print(json.dumps({"written": str(out), "chains": list(doc["chains"])},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
