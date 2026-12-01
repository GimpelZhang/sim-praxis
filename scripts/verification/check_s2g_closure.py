#!/usr/bin/env python3
"""S2g 机判：T2-5 流体独立预注册的结案面（不重写 S2e/S2f）。

读取：
* ``rsi_s2g/prereg/rules/lock.json`` + 两 bundle（双签、reviewer 角色、
  早于首个 S2g 会话）；
* ``rsi_s2g/evidence/T2-5/``（宿主参考正控 + actor 答案报告 + 双通道审查）；
* ``rsi_s2g/sessions/sessions.jsonl``（未闭合=0；UNKNOWN 未被填 0）。

输出 ``rsi_s2g/closeout/{closure_judge.json,t2_5_closed.json}``。
problems 非空即 rc=1。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (rsi_s2g_closeout_dir,  # noqa: E402
                                               rsi_s2g_evidence_root,
                                               rsi_s2g_rules_prereg_dir,
                                               rsi_s2g_sessions_dir)
from orchestrator.gateway import quota_ledger as ql  # noqa: E402

TASK = "T2-5"
ROLES = ("fluid_dynamics", "rigid_fluid_coupling", "coupling_efficiency")


def _load(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _sha_doc(doc: Any) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _sessions(path: Path) -> dict:
    rows: "list[dict]" = []
    if path.is_file():
        rows = [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()
                if ln.strip()]
    starts = [r for r in rows if r.get("kind") == "session_start"]
    ends = [r for r in rows if r.get("kind") == "session_end"]
    unclosed = sorted({r.get("session_id") for r in starts}
                      - {r.get("session_id") for r in ends})
    zero_filled = [r for r in ends
                   if (r.get("usage") or {}).get("status") == "UNKNOWN"
                   and any(k in (r.get("usage") or {})
                           for k in ("input_tokens", "output_tokens"))]
    return {"starts": len(starts), "ends": len(ends), "unclosed": unclosed,
            "unknown": sum(1 for r in ends
                           if (r.get("usage") or {}).get("status") == "UNKNOWN"),
            "unknown_zero_filled": len(zero_filled),
            "first_start": min((r.get("ts_iso") or "~") for r in starts) if starts else None}


def judge(*, finalize: bool) -> dict:
    problems: "list[str]" = []
    gaps: "list[str]" = []
    rroot = rsi_s2g_rules_prereg_dir()
    croot = rroot.parent / "campaign"
    lock = _load(rroot / "lock.json")
    rules = _load(rroot / "rules_bundle.json")
    campaign = _load(croot / "campaign_bundle.json")
    sess = _sessions(rsi_s2g_sessions_dir() / "sessions.jsonl")

    # 1) LOCK
    lock_ok = False
    if not (lock and rules and campaign):
        problems.append("LOCK_MISSING")
    else:
        if _sha_doc(rules) != lock.get("rules_sha256"):
            problems.append("RULES_CHANGED")
        if _sha_doc(campaign) != lock.get("campaign_sha256"):
            problems.append("CAMPAIGN_CHANGED")
        sigs = lock.get("signatures") or []
        if len(sigs) < 2:
            problems.append("LOCK_SIGNERS<2")
        if not any(s.get("role") == "reviewer" for s in sigs):
            problems.append("NO_INDEPENDENT_REVIEWER_SIGN")
        if sess["first_start"] and lock.get("frozen_at_utc") \
                and sess["first_start"] < lock["frozen_at_utc"]:
            problems.append("LOCK_NOT_BEFORE_FIRST_RUN")
        ns = ql.RSI_S2G_NAMESPACE
        if ns.hard_cap != (campaign or {}).get("budget", {}).get("gateway_hard_cap"):
            problems.append("GATEWAY_CAP_MISMATCH")
        for seg, cap in (ns.task_caps or {}).items():
            want = ((campaign or {}).get("budget", {}).get("per_segment", {})
                    .get(str(seg), {}).get("gateway"))
            if want is not None and cap != want:
                problems.append(f"SEGMENT_CAP_MISMATCH:{seg}")
        lock_ok = not any(p.startswith(("LOCK_", "RULES_", "CAMPAIGN_", "NO_INDEP"))
                          for p in problems)

    # 2) 会话面
    session_cap = ((campaign or {}).get("budget", {}).get("session_hard_cap"))
    if session_cap is not None and sess["starts"] > int(session_cap):
        problems.append(f"S2G_SESSION_CAP_EXCEEDED:{sess['starts']}>{session_cap}")
    if sess["unclosed"]:
        problems.append(f"S2G_SESSION_UNCLOSED:{len(sess['unclosed'])}")
    if sess["unknown_zero_filled"]:
        problems.append("S2G_UNKNOWN_ZERO_FILLED")

    # 3) T2-5 结案面
    ev = rsi_s2g_evidence_root() / TASK
    loop = _load(ev / "loop_result.json")
    review = _load(ev / "review.json")
    host = _load(ev / "host" / "fluid_study.json")
    t25 = {"machine": ((loop or {}).get("acceptance") or {}).get("verdict"),
           "review": (review or {}).get("merged", {}).get("verdict"),
           "roles": {c.get("role"): c.get("verdict")
                     for c in (loop or {}).get("claims", [])},
           "design_ready": (host or {}).get("design_ready"),
           "independent_rerun": (host or {}).get("independent_rerun")}
    if not loop:
        gaps.append("T2-5:LOOP_MISSING")
    else:
        if (loop.get("acceptance") or {}).get("verdict") != "ACCEPT":
            problems.append("T2-5:MACHINE_REJECT")
        missing = [r for r in ROLES if r not in t25["roles"]]
        if missing:
            problems.append(f"T2-5:MISSING_ROLE:{','.join(missing)}")
        if review is None:
            gaps.append("T2-5:REVIEW_MISSING")
        elif (review.get("merged") or {}).get("verdict") != "PASS":
            problems.append("T2-5:REVIEW_NOT_PASS")
    if host is not None and not host.get("design_ready"):
        problems.append("T2-5:HOST_STUDY_NOT_READY")
    if host is not None and not (host.get("independent_rerun") or {}).get("ok"):
        problems.append("T2-5:HOST_RERUN_FAILED")

    closed = not problems and loop is not None and review is not None
    report = {
        "schema": "simpraxis.rsi_s2g.closure_judge.v1",
        "problems": sorted(set(problems)), "gaps": sorted(set(gaps)),
        "lock_ok": lock_ok, "sessions": sess, "t2_5": t25,
        "verdicts": {
            "S2G-T2-5-CLOSED": "PASS" if closed else "INCOMPLETE",
            "R2_BASELINE_CONTRIBUTION": bool(closed),
        },
    }
    out = rsi_s2g_closeout_dir()
    (out / "closure_judge.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if finalize:
        (out / "t2_5_closed.json").write_text(
            json.dumps({"verdict": "S2G-T2-5-CLOSED",
                        "state": report["verdicts"]["S2G-T2-5-CLOSED"],
                        "problems": report["problems"]}, ensure_ascii=False,
                       indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2g 结案机判")
    ap.add_argument("--finalize", action="store_true")
    args = ap.parse_args(argv)
    rep = judge(finalize=args.finalize)
    print(json.dumps({"problems": rep["problems"], "gaps": rep["gaps"],
                      "verdicts": rep["verdicts"]}, ensure_ascii=False, indent=2))
    return 0 if not rep["problems"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
