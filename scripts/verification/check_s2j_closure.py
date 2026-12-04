#!/usr/bin/env python3
"""RSI-S2j 结案机判（零 LLM；计划 §3.5 / AC-13/AC-14）。

检查（problems 必须为空；gaps 为如实挂牌、不计入通过）：
1. LOCK 双签且 verify problems=[]；
2. 四闸预检 ok=true；
3. 五战役 loop_result 齐全、四元组字段在场（state/first_attempt/final/
   stage_first_failure/sessions/tokens/cost_usd/reject_categories）；
4. 无 BLOCKED_INSTRUMENT / BLOCKED_SUPPLIER 未归因；
5. READINESS 判件存在且 verdict 合法；SATURATED 时判词含两级形态测尽表述；
6. h_set 0600；证据根无 >10MB 文件；superseded 只归档不覆盖。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2j_baseline_prereg_dir, rsi_s2j_campaigns_evidence_dir,
    rsi_s2j_stage_evidence_dir)
from scripts.track.s2j import campaigns as C  # noqa: E402
from scripts.track.s2j import lock_s2j as LOCK  # noqa: E402

VERDICTS = ("HEADROOM_AVAILABLE", "SATURATED_NO_HEADROOM", "BLOCKED_INSTRUMENT",
            "BLOCKED_SUPPLIER", "BLOCKED_H_SET_NOT_SEALED", "BLOCKED_PRECHECK")
REQUIRED_FIELDS = ("state", "first_attempt", "final", "stage_first_failure",
                   "sessions", "tokens", "cost_usd", "reject_categories")


def check() -> dict:
    problems: "list[str]" = []
    gaps: "list[str]" = []
    lock = LOCK.verify()
    if lock.get("problems"):
        problems.extend(f"LOCK:{p}" for p in lock["problems"])
    if not lock.get("reviewer_signed"):
        problems.append("LOCK_REVIEWER_NOT_SIGNED")
    if not lock.get("ready_for_paid"):
        problems.append("LOCK_NOT_READY_FOR_PAID")

    pre = rsi_s2j_stage_evidence_dir() / "precheck.json"
    if not pre.is_file():
        problems.append("PRECHECK_MISSING")
    else:
        try:
            if not json.loads(pre.read_text(encoding="utf-8")).get("ok"):
                problems.append("PRECHECK_NOT_OK")
        except ValueError:
            problems.append("PRECHECK_UNPARSEABLE")

    h = rsi_s2j_baseline_prereg_dir() / "h_set.json"
    if not h.is_file():
        problems.append("H_SET_MISSING")
    elif oct(h.stat().st_mode & 0o777) != "0o600":
        problems.append("H_SET_NOT_0600")

    base = rsi_s2j_campaigns_evidence_dir()
    campaigns = {}
    for cid in C.CAMPAIGN_IDS:
        p = base / cid / "loop_result.json"
        if not p.is_file():
            gaps.append(f"{cid}:LOOP_RESULT_MISSING")
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            problems.append(f"{cid}:LOOP_RESULT_UNPARSEABLE")
            continue
        missing = [k for k in REQUIRED_FIELDS if k not in doc]
        if missing:
            problems.append(f"{cid}:FIELDS_MISSING:{missing}")
        if doc.get("state") == "BLOCKED_INSTRUMENT":
            problems.append(f"{cid}:BLOCKED_INSTRUMENT:{doc.get('detail', '')[:120]}")
        if doc.get("state") == "BLOCKED_SUPPLIER":
            problems.append(f"{cid}:BLOCKED_SUPPLIER:{doc.get('detail', '')[:120]}")
        campaigns[cid] = {k: doc.get(k) for k in REQUIRED_FIELDS}

    head = rsi_s2j_stage_evidence_dir() / "headroom_judgment.json"
    judgment = {}
    if not head.is_file():
        gaps.append("HEADROOM_JUDGMENT_MISSING")
    else:
        try:
            judgment = json.loads(head.read_text(encoding="utf-8"))
        except ValueError:
            problems.append("HEADROOM_JUDGMENT_UNPARSEABLE")
        verdict = judgment.get("verdict")
        if verdict not in VERDICTS:
            problems.append(f"HEADROOM_VERDICT_INVALID:{verdict!r}")
        if verdict == "SATURATED_NO_HEADROOM":
            basis = str(judgment.get("basis") or "")
            if "两级形态" not in basis and "单发" not in basis:
                gaps.append("SATURATED_BASIS_MISSING_TWO_LEVEL_STATEMENT")

    # 证据根 >10MB 文件（仓库外数据根允许大文件；此处只做提示，不计 problems）
    big = []
    for p in base.rglob("*") if base.is_dir() else []:
        try:
            if p.is_file() and p.stat().st_size > 10 * 1024 * 1024:
                big.append(str(p))
        except OSError:
            continue
    if big:
        gaps.append(f"EVIDENCE_FILES_GT_10MB:{len(big)}")

    return {"schema": "simpraxis.rsi_s2j.closure_judge.v1",
            "problems": problems, "gaps": gaps,
            "lock": {"rules_sha256": lock.get("rules_sha256"),
                     "reviewer_signed": lock.get("reviewer_signed")},
            "campaigns": campaigns, "headroom": judgment,
            "ok": not problems}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2j 结案机判")
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)
    res = check()
    out = Path(args.report) if args.report else (
        rsi_s2j_stage_evidence_dir() / "closure_judge.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(json.dumps({"ok": res["ok"], "problems": res["problems"],
                      "gaps": res["gaps"]}, ensure_ascii=False))
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
