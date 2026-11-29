#!/usr/bin/env python3
"""S2e 机判：Track 首批结案（AC-01..17 的机器可判部分）。

读取（全部在 ``$SIMPRAXIS_RSI_S2E_ROOT`` 或其 env 覆盖下）：
* ``prereg/rules/lock.json`` + 两份 bundle（LOCK 早于付费、双签、bundle 未变）；
* ``first_batch/<item>/``：loop_result / gates / fingerprint / pack / review；
* ``sessions/sessions.jsonl``（会话面）与账本 2914（网关面）；
* ``closeout/track_first_batch.json``（``--finalize`` 时写判词）。

输出 ``closeout/closure_judge.json``：``{problems, gaps, readings, verdict}``；
``problems`` 非空即 rc=1（fail-closed）；``gaps`` 是如实挂牌的缺口（不计通过）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (rsi_s2e_closeout_dir,  # noqa: E402
                                               rsi_s2e_first_batch_dir,
                                               rsi_s2e_rules_prereg_dir,
                                               rsi_s2e_sessions_dir)
from orchestrator.gateway import quota_ledger as QL  # noqa: E402

ITEMS = ("T1-3", "T2-6")
VERDICT = "TRACK-FIRST-BATCH"


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _sha(doc: Any) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _sessions(rows: "list[dict]") -> "dict[str, Any]":
    starts = [r for r in rows if r.get("kind") == "session_start"]
    usage: "dict[str, Any]" = {"input_tokens": 0, "output_tokens": 0,
                               "cache_read_input_tokens": 0, "reported": 0,
                               "unknown": 0}
    for r in rows:
        if r.get("kind") != "session_end":
            continue
        u = r.get("usage") or {}
        if u.get("status") == "UNKNOWN":
            usage["unknown"] += 1
            continue
        usage["reported"] += 1
        for k in ("input_tokens", "output_tokens", "cache_read_input_tokens"):
            v = u.get(k)
            if isinstance(v, (int, float)):
                usage[k] += int(v)
    return {"sessions": len(starts), "usage": usage,
            "first_start_ts": min((r.get("ts_iso") or "~") for r in starts) if starts else None}


def judge(*, finalize: bool) -> dict:
    problems: "list[str]" = []
    gaps: "list[str]" = []
    readings: "list[dict]" = []

    # 1) LOCK
    rroot = rsi_s2e_rules_prereg_dir()
    lock = _load(rroot / "lock.json")
    rules = _load(rroot / "rules_bundle.json")
    camp = _load(rsi_s2e_rules_prereg_dir().parent / "campaign" / "campaign_bundle.json")
    lock_ok = False
    if not lock or not rules or not camp:
        problems.append("LOCK_MISSING")
    else:
        if lock.get("schema") != "simpraxis.rsi_s2e.lock.v1":
            problems.append("LOCK_SCHEMA")
        if _sha(rules) != lock.get("rules_sha256"):
            problems.append("RULES_CHANGED")
        if _sha(camp) != lock.get("campaign_sha256"):
            problems.append("CAMPAIGN_CHANGED")
        sigs = lock.get("signatures") or []
        if len(sigs) < 2:
            problems.append("LOCK_SIGNERS<2")
        for s in sigs:
            if s.get("rules_sha256") != lock.get("rules_sha256") \
                    or s.get("campaign_sha256") != lock.get("campaign_sha256"):
                problems.append(f"LOCK_SIG_MISMATCH:{s.get('signer')}")
        lock_ok = not any(p.startswith(("LOCK_", "RULES_", "CAMPAIGN_"))
                          for p in problems)
        # 预算帽未被战役中上调：命名空间 caps 必须等于 LOCK
        ns = QL.RSI_S2E_NAMESPACE
        rules_cap = (rules or {}).get("gateway_hard_cap")
        if rules_cap != ns.hard_cap:
            problems.append(f"CAP_RAISED:{ns.hard_cap}!={rules_cap}")
        for task_id, cap in (ns.task_caps or {}).items():
            expect = (rules or {}).get("task_caps", {}).get(task_id)
            if isinstance(expect, str):
                expect_num = int(expect.split()[-1])
                if cap != expect_num:
                    problems.append(f"TASK_CAP_RAISED:{task_id}")

    # 2) 首批逐项读数
    base = rsi_s2e_first_batch_dir()
    for item in ITEMS:
        wr = base / item
        loop = _load(wr / "loop_result.json")
        g1 = _load(wr / "gates" / "gate1.json")
        g2 = _load(wr / "gates" / "gate2.json")
        review = _load(wr / "review.json")
        fp1 = _load(wr / "fingerprint_e1.json")
        fp4 = _load(wr / "fingerprint_e4.json")
        row = {"item": item, "state": (loop or {}).get("state"),
               "acceptance": (loop or {}).get("acceptance"),
               "sessions": (loop or {}).get("sessions"),
               "repairs": (loop or {}).get("repairs"),
               "assisted": (loop or {}).get("assisted"),
               "first_failure": (loop or {}).get("first_failure"),
               "gate1": bool(g1), "gate2": bool(g2),
               "real_human_cards": bool((g1 or {}).get("real_human_card"))
               and bool((g2 or {}).get("real_human_card")),
               "fingerprint_stable": bool(fp1 and fp4
                                          and fp1.get("sha256") == fp4.get("sha256")),
               "review": (review or {}).get("merged", {}).get("verdict")}
        readings.append(row)
        if not loop:
            problems.append(f"{item}:LOOP_RESULT_MISSING")
            continue
        if loop.get("state") != "DONE":
            problems.append(f"{item}:NOT_DONE({loop.get('state')})")
        acc = loop.get("acceptance") or {}
        if acc.get("verdict") != "ACCEPT":
            problems.append(f"{item}:ACCEPTANCE_REJECT")
        if not g1:
            problems.append(f"{item}:GATE1_MISSING")
        if not g2:
            problems.append(f"{item}:GATE2_MISSING")
        if row["real_human_cards"] is False:
            gaps.append(f"{item}:GATE_CARDS_NOT_REAL_HUMAN（自批，见 gate_record）")
        if item.startswith("T1") and not row["fingerprint_stable"]:
            problems.append(f"{item}:FINGERPRINT_DRIFT")   # Track 1 只认指纹；Track 2 无此面
        if review is None:
            gaps.append(f"{item}:REVIEW_MISSING")
        elif row["review"] != "PASS":
            problems.append(f"{item}:REVIEW_{row['review']}")

    # 3) 预算与计时
    session_rows: "list[dict]" = []
    sp = rsi_s2e_sessions_dir() / "sessions.jsonl"
    if sp.is_file():
        session_rows = [json.loads(line) for line in sp.read_text(encoding="utf-8").splitlines()
                        if line.strip()]
    sess = _sessions(session_rows)
    started_ids = {r.get("session_id") for r in session_rows if r.get("kind") == "session_start"}
    ended_ids = {r.get("session_id") for r in session_rows if r.get("kind") == "session_end"}
    unclosed = sorted(started_ids - ended_ids)
    if unclosed:
        gaps.append(f"SESSION_UNCLOSED:{len(unclosed)}（有 start 无 end，用量未测）")
    if (rules or {}).get("session_hard_cap") and sess["sessions"] > rules["session_hard_cap"]:
        problems.append("SESSION_CAP_EXCEEDED")
    calls = QL.QuotaLedger.rsi_track()._call_rows()  # noqa: SLF001
    if (rules or {}).get("gateway_hard_cap") and len(calls) > rules["gateway_hard_cap"]:
        problems.append("GATEWAY_CAP_EXCEEDED")
    if lock and sess["first_start_ts"] and lock.get("frozen_at_utc"):
        if sess["first_start_ts"] < lock["frozen_at_utc"]:
            problems.append("LOCK_NOT_BEFORE_FIRST_RUN")

    # 4) 判词
    verdict_doc = {"verdict": VERDICT,
                   "completed": sum(1 for r in readings if r["state"] == "DONE"),
                   "accepted": sum(1 for r in readings
                                   if (r["acceptance"] or {}).get("verdict") == "ACCEPT"),
                   "r2_claim": False,
                   "tau_k_includes_human_diagnosis": False,
                   "lock_ok": lock_ok,
                   "sessions": sess, "gateway_calls": len(calls)}
    if verdict_doc["r2_claim"]:
        problems.append("R2_CLAIM_FORBIDDEN")

    report = {"schema": "simpraxis.rsi_s2e.closure_judge.v1",
              "problems": sorted(set(problems)), "gaps": sorted(set(gaps)),
              "readings": readings, "verdict": verdict_doc,
              "lock_ok": lock_ok}
    out = rsi_s2e_closeout_dir()
    (out / "closure_judge.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if finalize:
        (out / "track_first_batch.json").write_text(
            json.dumps(verdict_doc, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
    return report


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2e Track 首批结案机判")
    ap.add_argument("--finalize", action="store_true")
    args = ap.parse_args(argv)
    report = judge(finalize=args.finalize)
    print(json.dumps({"problems": report["problems"], "gaps": report["gaps"],
                      "verdict": report["verdict"]}, ensure_ascii=False, indent=2))
    return 0 if not report["problems"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
