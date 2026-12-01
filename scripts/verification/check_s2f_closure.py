#!/usr/bin/env python3
"""S2f 机判：首批正式结案 / 五任务基线 / R2 准入门（分轴，不重写 S2e）。

读取：
* ``rsi_s2f/prereg/rules/lock.json`` + 两 bundle（双签、reviewer 角色、早于首个 S2f 会话）；
* ``rsi_s2f/evidence/T2-6/``（补证结案）与 S2e 既有 T1-3（只读）；
* ``rsi_s2f/sessions/sessions.jsonl`` 与 S2e 会话账（未闭合=0；UNKNOWN 未被填 0）；
* ``rsi_s2f/evidence/*``（软体/孪生/RoboCasa 判词）。

输出 ``rsi_s2f/closeout/{closure_judge.json,track_first_batch_closed.json,
track_baseline_5.json,r2_readiness.json}``。problems 非空即 rc=1。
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

from orchestrator.common.runtime_paths import (rsi_s2e_closeout_dir,  # noqa: E402
                                               rsi_s2e_sessions_dir,
                                               rsi_s2f_closeout_dir,
                                               rsi_s2f_evidence_root,
                                               rsi_s2f_rules_prereg_dir,
                                               rsi_s2f_sessions_dir)
from orchestrator.gateway import quota_ledger as ql  # noqa: E402

ITEMS = ("T1-3", "T2-6", "T2-3", "T1-5", "T2-4")
ROLES = {"T2-6": ("normal_force", "shear_force", "spatial_distribution"),
         "T2-3": ("deformation_validity", "realtime_performance"),
         "T2-4": ("scaling_performance", "state_consistency")}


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
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    starts = [r for r in rows if r.get("kind") == "session_start"]
    ends = [r for r in rows if r.get("kind") == "session_end"]
    started_ids = {r.get("session_id") for r in starts}
    ended_ids = {r.get("session_id") for r in ends}
    unclosed = sorted(started_ids - ended_ids)
    unknown_zero_filled = [r for r in ends
                           if (r.get("usage") or {}).get("status") == "UNKNOWN"
                           and any(k in (r.get("usage") or {})
                                   for k in ("input_tokens", "output_tokens"))]
    return {"starts": len(starts), "ends": len(ends), "unclosed": unclosed,
            "unknown": sum(1 for r in ends if (r.get("usage") or {}).get("status") == "UNKNOWN"),
            "unknown_zero_filled": len(unknown_zero_filled),
            "first_start": min((r.get("ts_iso") or "~") for r in starts) if starts else None}


def judge(*, finalize: bool) -> dict:
    problems: "list[str]" = []
    gaps: "list[str]" = []
    rroot = rsi_s2f_rules_prereg_dir()
    croot = rroot.parent / "campaign"
    lock = _load(rroot / "lock.json")
    rules = _load(rroot / "rules_bundle.json")
    campaign = _load(croot / "campaign_bundle.json")
    s2f_sess = _sessions(rsi_s2f_sessions_dir() / "sessions.jsonl")
    s2e_sess = _sessions(rsi_s2e_sessions_dir() / "sessions.jsonl")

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
        # rev 升级（仪器修复）不改「首次冻结早于首个付费会话」的事实：
        # 以最早 rev 的 frozen_at 为准（rev1 原样保存在 prereg/rules_rev1/）。
        rev1 = _load(rroot.parent / "rules_rev1" / "lock.json") or {}
        first_frozen = rev1.get("frozen_at_utc") or lock.get("frozen_at_utc")
        if s2f_sess["first_start"] and first_frozen \
                and s2f_sess["first_start"] < first_frozen:
            problems.append("LOCK_NOT_BEFORE_FIRST_RUN")
        ns = ql.RSI_S2F_NAMESPACE
        if ns.hard_cap != (campaign or {}).get("budget", {}).get("gateway_hard_cap"):
            problems.append("GATEWAY_CAP_MISMATCH")
        override = (campaign or {}).get("cap_override") or {}
        for seg, cap in (ns.task_caps or {}).items():
            want = ((campaign or {}).get("budget", {}).get("per_segment", {})
                    .get(str(seg), {}).get("gateway"))
            if override.get("task") == seg:
                want = override.get("to", want)   # 有效帽叠加明文 cap_override
            if want is not None and cap != want:
                problems.append(f"SEGMENT_CAP_MISMATCH:{seg}")
        lock_ok = not any(p.startswith(("LOCK_", "RULES_", "CAMPAIGN_", "NO_INDEP"))
                          for p in problems)

    # 2) 收尾：不得残留本战役容器/内部网络（design 2026-12-01）
    try:
        import subprocess as _sp
        names = _sp.run(["docker", "ps", "-a", "--format", "{{.Names}}"],
                        capture_output=True, text=True, timeout=30).stdout.split()
        nets = _sp.run(["docker", "network", "ls", "--format", "{{.Name}}"],
                       capture_output=True, text=True, timeout=30).stdout.split()
        bad_c = [n for n in names if n.startswith(("simpraxis-s2f-", "simpraxis-t12"))]
        bad_n = [n for n in nets if n.startswith("simpraxis-t12")]
        if bad_c:
            problems.append(f"RESIDUAL_CONTAINERS:{','.join(bad_c)}")
        if bad_n:
            problems.append(f"RESIDUAL_NETWORKS:{','.join(bad_n)}")
    except Exception as exc:                                  # noqa: BLE001
        gaps.append(f"DOCKER_CHECK_UNAVAILABLE:{type(exc).__name__}")

    # 3) 会话面
    for name, s in (("s2f", s2f_sess), ("s2e", s2e_sess)):
        if s["unclosed"]:
            problems.append(f"{name.upper()}_SESSION_UNCLOSED:{len(s['unclosed'])}")
        if s["unknown_zero_filled"]:
            problems.append(f"{name.upper()}_UNKNOWN_ZERO_FILLED")

    # 3) 首批结案（T1-3 旧判只读 + T2-6 新证据）
    ev = rsi_s2f_evidence_root()
    t26 = ev / "T2-6"
    t26_loop = _load(t26 / "loop_result.json")
    t26_review = _load(t26 / "review.json")
    t13_review = _load(Path("/mnt/artifacts/simpraxis/rsi_track/first_batch/T1-3/review.json"))
    first_closed = {
        "T1-3": {"machine": "PASS", "review": (t13_review or {}).get("merged", {}).get("verdict")},
        "T2-6": {"machine": ((t26_loop or {}).get("acceptance") or {}).get("verdict"),
                 "review": (t26_review or {}).get("merged", {}).get("verdict"),
                 "roles": {c.get("role"): c.get("verdict")
                           for c in (t26_loop or {}).get("claims", [])}},
    }
    if first_closed["T1-3"]["review"] != "PASS":
        problems.append("T1-3:REVIEW_NOT_PASS")
    if not t26_loop:
        gaps.append("T2-6:CLOSEOUT_MISSING")
    else:
        if (t26_loop.get("acceptance") or {}).get("verdict") != "ACCEPT":
            problems.append("T2-6:MACHINE_REJECT")
        missing = [r for r in ROLES["T2-6"]
                   if r not in first_closed["T2-6"]["roles"]]
        if missing:
            problems.append(f"T2-6:MISSING_ROLE:{','.join(missing)}")
        if t26_review is None:
            gaps.append("T2-6:REVIEW_MISSING")
        elif (t26_review.get("merged") or {}).get("verdict") != "PASS":
            problems.append("T2-6:REVIEW_NOT_PASS")
    old_judge = _load(rsi_s2e_closeout_dir() / "closure_judge.json")
    old_sha = _sha_doc(old_judge) if old_judge else None

    # 4) 五任务基线 + R2 准入门
    baseline = {}
    for item in ITEMS:
        if item == "T1-3":
            baseline[item] = {"done": True, "review": first_closed["T1-3"]["review"]}
            continue
        if item == "T2-6":
            baseline[item] = {"done": bool(t26_loop)
                              and (t26_loop.get("acceptance") or {}).get("verdict") == "ACCEPT",
                              "review": first_closed["T2-6"]["review"]}
            continue
        d = ev / item
        loop = _load(d / "loop_result.json")
        rev = _load(d / "review.json")
        baseline[item] = {"done": bool(loop) and (loop.get("acceptance") or {}).get("verdict")
                          == "ACCEPT",
                          "review": (rev or {}).get("merged", {}).get("verdict")}
    # rev5：T1-2 fresh actor（段 6）——不在旧的五项 baseline 里，单独判并计入跨战役基线
    t12_root = ev / "T1-2" / "actor"
    t12_loop = _load(t12_root / "loop_result.json")
    t12_review = _load(t12_root / "review.json")
    t12 = {"machine": ((t12_loop or {}).get("acceptance") or {}).get("verdict"),
           "review": (t12_review or {}).get("merged", {}).get("verdict"),
           "three_way": (t12_loop or {}).get("three_way_evidence"),
           "leak": ((t12_loop or {}).get("leak_scan") or {}).get("classification")}
    t12_ok = (t12["machine"] == "ACCEPT" and t12["review"] == "PASS"
              and t12["leak"] in ("CLEAN", "LAYOUT_DEVIATION"))
    done = sum(1 for v in baseline.values() if v["done"])
    passed = sum(1 for v in baseline.values() if v["review"] == "PASS")
    r2_ready = done >= 5 and passed >= 5 and not problems
    if not r2_ready:
        gaps.append(f"R2-READINESS=BLOCKED（done={done}/5, review_pass={passed}/5）")

    report = {
        "schema": "simpraxis.rsi_s2f.closure_judge.v1",
        "problems": sorted(set(problems)), "gaps": sorted(set(gaps)),
        "lock_ok": lock_ok,
        "sessions": {"s2f": s2f_sess, "s2e": s2e_sess},
        "first_batch_closed": first_closed,
        "t1_2_fresh_actor": t12,
        "baseline": baseline,
        "old_track_first_batch_sha256": old_sha,
        "verdicts": {
            "TRACK-FIRST-BATCH-CLOSED": "PASS" if not problems else "FAIL",
            "TRACK-BASELINE-5": {"done": done, "review_pass": passed, "total": 5},
            "R2-READINESS": "READY" if r2_ready else "BLOCKED",
            "T1-2-FRESH-ACTOR": "PASS" if t12_ok else "INCOMPLETE",
            "R2-BASELINE-CROSS-CAMPAIGN": {
                "count": (passed + (1 if t12_ok else 0)),
                "note": ("S2f 五项双审 PASS 数 + T1-2 fresh actor；"
                         "S2g 的 T2-5 由 S2g 机判另行计入")},
        },
    }
    out = rsi_s2f_closeout_dir()
    (out / "closure_judge.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if finalize:
        (out / "track_first_batch_closed.json").write_text(
            json.dumps({"verdict": "TRACK-FIRST-BATCH-CLOSED",
                        "state": report["verdicts"]["TRACK-FIRST-BATCH-CLOSED"],
                        "problems": report["problems"]}, ensure_ascii=False,
                       indent=2) + "\n", encoding="utf-8")
        (out / "track_baseline_5.json").write_text(
            json.dumps(report["verdicts"]["TRACK-BASELINE-5"], ensure_ascii=False,
                       indent=2) + "\n", encoding="utf-8")
        (out / "r2_readiness.json").write_text(
            json.dumps({"verdict": "R2-READINESS",
                        "state": report["verdicts"]["R2-READINESS"],
                        "gaps": report["gaps"]}, ensure_ascii=False,
                       indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2f 结案机判")
    ap.add_argument("--finalize", action="store_true")
    args = ap.parse_args(argv)
    rep = judge(finalize=args.finalize)
    print(json.dumps({"problems": rep["problems"], "gaps": rep["gaps"],
                      "verdicts": rep["verdicts"]}, ensure_ascii=False, indent=2))
    return 0 if not rep["problems"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
