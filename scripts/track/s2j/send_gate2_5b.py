#!/usr/bin/env python3
"""5b Gate2 卡补发/重发工具（非冻结面；只读 confirm_result.json，不跑两臂）。

2026-12-05 真人打回「我没有看到结果，验收指标是空的」：冻结版
`run_confirm_5b.send_gate2` 只传判词计数，卡片渲染器不认 S2j 键。
本工具在**不改冻结实验代码**的前提下，用同一份 `confirm_result.json`
构造 `s2j_5b_confirm` metrics（两臂明细 + 仪器注记 + 意见必填提示），
走真实飞书 Gateway 发卡并落 `gate2_decision.json`。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2j_campaigns_evidence_dir)

TITLE = "RSI-S2j 5b 配对确认终判（baseline vs candidate K1 模板）"


def _instrument_notes(result: dict) -> "list[str]":
    """从两臂结果提取仪器失败行，供卡片如实展示（非 actor/候选）。"""
    notes = []
    for arm, rows in (result.get("arms") or {}).items():
        if not isinstance(rows, dict):
            continue
        for cid, r in rows.items():
            if isinstance(r, dict) and r.get("state") == "BLOCKED_INSTRUMENT":
                notes.append(
                    f"{arm}/{cid}：阶段 {r.get('stage_first_failure') or '-'} "
                    f"仪器失败（actor 首败={r.get('actor_first_failure')}）")
    return notes


def build_metrics(result: dict) -> dict:
    return {
        "metrics_kind": "s2j_5b_confirm",
        "judgment": result.get("judgment"),
        "baseline_k1_first_failure": result.get("baseline_k1_first_failure_count"),
        "candidate_k1_first_failure": result.get("candidate_k1_first_failure_count"),
        "candidate_other_stage_first_failure":
            result.get("candidate_other_stage_first_failure_count"),
        "candidate_final_done": result.get("candidate_final_done_count"),
        "baseline_final_done": result.get("baseline_final_done_count"),
        "arms": result.get("arms"),
        "instrument_notes": _instrument_notes(result),
        "card_note": ("本卡要求非空意见：请在意见栏填写通过/打回的理由后再提交；"
                      "空意见按无效处理（预注册）。"),
        "power_note": "5 对单侧 p=0.5，描述性，不作显著性主张",
    }


def send(result: dict, thread: str, *, max_wait: float = 3600) -> dict:
    """发 Gate2 真人卡；空意见按无效处理（valid=false，不落通过）。"""
    from orchestrator.feishu_gateway.client import gateway_from_env

    metrics = build_metrics(result)
    gw = gateway_from_env()
    try:
        dec = gw.request_gate2_approval(thread, TITLE, metrics, max_wait=max_wait)
    finally:
        gw.close()
    notes = str(dec.get("human_notes") or "").strip()
    decision = dec.get("decision")
    valid = bool(notes) and decision in ("approve", "reject")
    out = {"schema": "simpraxis.rsi_s2j.gate2_decision.v1",
           "thread": thread, "decision": decision,
           "choice": dec.get("choice"), "human_notes": notes,
           "operator_open_id": dec.get("operator_open_id"),
           "valid": valid, "metrics": metrics,
           "received_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    path = rsi_s2j_campaigns_evidence_dir() / "5b" / "gate2_decision.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    if not valid:
        out["error"] = ("GATE2_EMPTY_OPINION_INVALID" if not notes
                        else "GATE2_DECISION_INVALID")
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="5b Gate2 卡补发/重发")
    ap.add_argument("--candidate-id", required=True)
    ap.add_argument("--thread", default="")
    ap.add_argument("--max-wait", type=float, default=3600)
    args = ap.parse_args(argv)
    p = (rsi_s2j_campaigns_evidence_dir() / "5b" / args.candidate_id
         / "confirm_result.json")
    result = json.loads(p.read_text(encoding="utf-8"))
    thread = args.thread or f"rsi-s2j-5b-gate2-{args.candidate_id}"
    dec = send(result, thread, max_wait=args.max_wait)
    print(json.dumps(dec, ensure_ascii=False))
    return 0 if dec.get("valid") else 2


if __name__ == "__main__":
    sys.exit(main())
