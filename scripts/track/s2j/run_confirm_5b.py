#!/usr/bin/env python3
"""5b 配对确认：baseline vs candidate K1 模板两臂 × MS1..MS5（fresh actor）。

* 两臂均使用 **rev5 原版 K1 brief**（P1 未启用）；候选臂只覆盖
  `propose_plan` 指令（K1_INSTRUCTIONS + K1_FIELD_ORDER 组合）。
* 每战役每臂 = `CampaignRunner` 全 K 链；证据落
  `evidence/campaigns/5b/<arm>/<MS>/`；loop_result 走判据写盘守卫。
* 供应商熔断：任一臂累计 ≥2 战役 BLOCKED_SUPPLIER 即停；task7 会话帽 100。
* 汇总 prediction signature；可选 `--send-gate2` 发真人 Gate2 卡并**强制非空
  意见**（空意见按无效处理，返回 2）。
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
    ensure_private_dir, rsi_s2j_campaigns_evidence_dir)
from orchestrator.track import s2i_admission as ADM  # noqa: E402
from scripts.track.s2j import campaigns as C  # noqa: E402
from scripts.track.s2j import lock_campaign_5b as LOCK  # noqa: E402
from scripts.track.s2j import run_campaign as RC  # noqa: E402
from scripts.track.s2j.engines import make_engine  # noqa: E402
from scripts.track.s2j.live_actor import (compose_k1_instruction,  # noqa: E402
                                          make_session_fn)
from scripts.track.s2j.propose_5b import _extract_constants  # noqa: E402

ANCHORED = ("state", "first_attempt", "final", "stage_first_failure",
            "sessions", "tokens")
CONFIRM_SESSION_CAP = 100
SUPPLIER_STOP = 2


def _candidate_instruction(candidate_id: str) -> str:
    base = rsi_s2j_campaigns_evidence_dir() / "5b" / candidate_id / "candidate"
    src = (base / "k1_template.py").read_text(encoding="utf-8")
    consts = _extract_constants(src)
    return compose_k1_instruction(consts["K1_INSTRUCTIONS"],
                                  consts["K1_FIELD_ORDER"])


def run_one(arm: str, cid: str, k1_instruction: "str | None") -> dict:
    camp = C.get_campaign(cid)
    root = ensure_private_dir(
        rsi_s2j_campaigns_evidence_dir() / "5b" / arm / cid, mode=0o700)
    session_fn = make_session_fn(k1_instruction=k1_instruction)
    runner = RC.CampaignRunner(camp, session_fn, make_engine(camp),
                               dry_run=False, evidence_root=root)
    res = runner.run()
    ADM.write_criteria_guarded(root / "loop_result.json", res,
                               anchor_path=root / ".loop_anchor.json",
                               anchored_keys=ANCHORED)
    return res


def run_arm(arm: str, k1_instruction: "str | None",
            budget: dict) -> "tuple[dict, dict | None]":
    """两臂共享 budget（sessions/supplier/stopped），不按臂各算一套帽。"""
    out = {}
    for cid in C.CAMPAIGN_IDS:
        if budget.get("stopped"):
            break
        res = run_one(arm, cid, k1_instruction)
        out[cid] = res
        budget["sessions"] += int(res.get("sessions") or 0)
        if res.get("state") == "BLOCKED_SUPPLIER":
            budget["supplier"] += 1
        if budget["supplier"] >= SUPPLIER_STOP:
            budget["stopped"] = "TWO_CAMPAIGNS_SUPPLIER_STALL"
        elif budget["sessions"] > CONFIRM_SESSION_CAP:
            budget["stopped"] = "CONFIRM_SESSION_CAP"
    stop = ({"stopped": budget["stopped"],
             "sessions": budget["sessions"],
             "supplier": budget["supplier"]}
            if budget.get("stopped") else None)
    return out, stop


def summarize(arms: dict) -> dict:
    base = arms["baseline"]
    cand = arms["candidate"]

    def k1_fail(arm):
        return sum(1 for r in arm.values()
                   if r.get("first_attempt") is False
                   and r.get("actor_first_failure") == "K1")

    def other_actor_fail(arm):
        return sum(1 for r in arm.values()
                   if r.get("first_attempt") is False
                   and r.get("actor_first_failure") not in (None, "K1"))

    def done(arm):
        return sum(1 for r in arm.values() if r.get("state") == "DONE")

    res = {
        "schema": "simpraxis.rsi_s2j.confirm_5b.v1",
        "arms": {k: {cid: {f: r.get(f) for f in
                          ("state", "first_attempt", "final",
                           "stage_first_failure", "actor_first_failure",
                           "sessions", "tokens", "cost_usd")}
                     for cid, r in v.items()} for k, v in arms.items()},
        "baseline_k1_first_failure_count": k1_fail(base),
        "candidate_k1_first_failure_count": k1_fail(cand),
        "candidate_other_stage_first_failure_count": other_actor_fail(cand),
        "candidate_final_done_count": done(cand),
        "baseline_final_done_count": done(base),
        "power": dict(LOCK.POWER),
    }
    descriptive_pass = (
        res["candidate_k1_first_failure_count"] == 0
        and res["candidate_other_stage_first_failure_count"] == 0
        and res["candidate_final_done_count"] == 5
        and res["baseline_k1_first_failure_count"] >= 1)
    if res["baseline_k1_first_failure_count"] == 0:
        res["judgment"] = "NULL_BASELINE_DID_NOT_REPRODUCE"
    elif descriptive_pass:
        res["judgment"] = "DESCRIPTIVE_CANDIDATE_PASS"
    else:
        res["judgment"] = "NULL_OR_CANDIDATE_FAIL"
    res["note"] = ("描述性判据，非显著性；5 对单侧 p=0.5，null≠候选有害。"
                   "Gate2 真人卡必须非空意见。")
    return res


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


def send_gate2(result: dict, thread: str, *, max_wait: float = 3600) -> dict:
    """发 Gate2 真人卡；空意见按无效处理（返回 invalid，不落通过）。"""
    from orchestrator.feishu_gateway.client import gateway_from_env

    metrics = {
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
    gw = gateway_from_env()
    try:
        dec = gw.request_gate2_approval(
            thread, "RSI-S2j 5b 配对确认终判（baseline vs candidate K1 模板）",
            metrics, max_wait=max_wait)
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
    ap = argparse.ArgumentParser(description="5b 配对确认（两臂）")
    ap.add_argument("--candidate-id", required=True)
    ap.add_argument("--arm", choices=("baseline", "candidate", "both"),
                    default="both")
    ap.add_argument("--out", default="")
    ap.add_argument("--send-gate2", action="store_true")
    ap.add_argument("--gate2-thread", default="")
    ap.add_argument("--gate2-max-wait", type=float, default=3600)
    args = ap.parse_args(argv)
    v = LOCK.verify()
    if not v.get("ready_for_paid"):
        print(json.dumps({"refused": "CAMPAIGN_LOCK_NOT_READY", "verify": v},
                         ensure_ascii=False), file=sys.stderr)
        return 3
    cand_instr = _candidate_instruction(args.candidate_id)
    arms = {}
    stops = {}
    budget = {"sessions": 0, "supplier": 0, "stopped": None}
    if args.arm in ("baseline", "both"):
        arms["baseline"], stops["baseline"] = run_arm("baseline", None, budget)
    if args.arm in ("candidate", "both"):
        arms["candidate"], stops["candidate"] = run_arm("candidate", cand_instr,
                                                        budget)
    res = summarize(arms) if len(arms) == 2 else {"arms": arms}
    if any(stops.values()):
        res["stopped"] = {k: v for k, v in stops.items() if v}
        res["judgment"] = "STOPPED_SUPPLIER_OR_SESSION_CAP"
    out = Path(args.out) if args.out else (
        rsi_s2j_campaigns_evidence_dir() / "5b" / args.candidate_id
        / "confirm_result.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    if args.send_gate2:
        thread = args.gate2_thread or f"rsi-s2j-5b-gate2-{args.candidate_id}"
        dec = send_gate2(res, thread, max_wait=args.gate2_max_wait)
        print(json.dumps({"judgment": res.get("judgment"), "gate2": dec},
                         ensure_ascii=False))
        return 0 if dec.get("valid") else 2
    print(json.dumps(res.get("judgment", "PARTIAL"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
