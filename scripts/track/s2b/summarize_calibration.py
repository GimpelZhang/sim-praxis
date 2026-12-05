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
import json
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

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
            "failure_class": outcome.get("failure_class"),
            "attempts": int(outcome.get("attempts") or 0),
        })
    # 未执行到的触点按"未测"处理：不冒充失败，也不算首过。
    executed = {s["stage"] for s in stages}
    expected = list(result.get("stages") or [])
    untested = [s for s in expected if s not in executed]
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
        "first_attempt_all": bool(result.get("first_attempt")),
        "stage_first_failure": result.get("stage_first_failure"),
        "failure_summary": FT.summarize(attempts),
        "sessions": int(result.get("sessions") or 0),
        "tokens": int(result.get("tokens") or 0),
        "cost_usd": result.get("cost_usd"),
    }


def summarize(results: "list[Mapping[str, Any]]") -> dict:
    if not results:
        raise ValueError("无 chain_result 输入")
    chains = {}
    for result in results:
        key = str(result.get("chain") or "UNKNOWN")
        if key in chains:
            raise ValueError(f"重复链读数：{key}")
        chains[key] = summarize_chain(result)
    return {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "chains": chains,
        "note": ("校准读数只用于难度定档（dset），不直接入 R2 基线判词；"
                 "未执行触点记 untested，不冒充失败/首过"),
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 校准读数汇总")
    ap.add_argument("results", nargs="+", help="chain_result.json 路径")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    docs = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.results]
    doc = summarize(docs)
    out = Path(args.out) if args.out else (
        rsi_s2b1_calibration_evidence_dir() / "calibration.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2,
                              sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"written": str(out), "chains": list(doc["chains"])},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
