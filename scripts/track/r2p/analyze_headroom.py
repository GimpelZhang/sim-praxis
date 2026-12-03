#!/usr/bin/env python3
"""R2' READINESS 机判：按 LOCK 冻结的顺序门计算 headroom（零付费）。"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (rsi_s2h_baseline_evidence_dir,  # noqa: E402
                                               rsi_s2h_baseline_prereg_dir,
                                               rsi_s2h_closeout_dir)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' READINESS 机判")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    pre = rsi_s2h_baseline_prereg_dir()
    dset = json.loads((pre / "d_set.json").read_text(encoding="utf-8"))
    hset_p = pre / "h_set.json"
    problems: "list[str]" = []
    if len(dset.get("items") or []) < 5:
        problems.append("D_SET_LT_5")
    _h = (json.loads(hset_p.read_text(encoding="utf-8")) if hset_p.is_file() else {})
    if not hset_p.is_file() or _h.get("sealed") is not True or len(_h.get("items") or []) < 5:
        problems.append("H_SET_NOT_SEALED")
    rows = []
    for item in dset["items"]:
        root = rsi_s2h_baseline_evidence_dir() / item["id"]
        loop_p = root / "loop_result.json"
        rev_p = root / "review.json"
        if not loop_p.is_file():
            problems.append(f"LOOP_MISSING:{item['id']}")
            continue
        loop = json.loads(loop_p.read_text(encoding="utf-8"))
        review = (json.loads(rev_p.read_text(encoding="utf-8"))
                  if rev_p.is_file() else {})
        rows.append({
            "id": item["id"], "state": loop.get("state"),
            "first_attempt_accepted": bool(loop.get("first_attempt_accepted")),
            "sessions": loop.get("sessions"), "repairs": loop.get("repairs"),
            "tokens": loop.get("tokens"),
            "repair_failure_classes": loop.get("repair_failure_classes") or [],
            "review": (review.get("merged") or {}).get("verdict"),
            "acceptance": (loop.get("acceptance") or {}).get("level"),
        })
    if problems:
        verdict = "BLOCKED"
        detail = {"problems": problems}
    else:
        n = len(rows)
        first_pass = sum(1 for r in rows if r["first_attempt_accepted"])
        first_rate = first_pass / n if n else 0.0
        from orchestrator.track.r2p_taskset import AVOIDABLE_FAILURE_CLASSES
        retries = []
        for r in rows:
            classes = r.get("repair_failure_classes") or []
            if any(c in AVOIDABLE_FAILURE_CLASSES for c in classes):
                retries.append(r["id"])
        toks = [r["tokens"] or 0 for r in rows]
        # 裁 (e)：text 模式无 usage → 成本轴 UNKNOWN，禁把 0 当数值用
        cost_known = any(t > 0 for t in toks)
        med = statistics.median(toks) if (toks and cost_known) else None
        anomalies = ([r["id"] for r in rows if med and (r["tokens"] or 0) > 1.5 * med]
                     if cost_known else [])
        review_fail = [r["id"] for r in rows if r["review"] != "PASS"]
        detail = {"first_pass_rate": first_rate, "cost_median": med,
                  "cost_axis": "MEASURED" if cost_known else "UNKNOWN",
                  "avoidable_retries": retries, "cost_anomalies": anomalies,
                  "review_fail": review_fail, "rows": rows,
                  # rev16（评审 B M4）：轴级判词显式化——成本轴 UNKNOWN 时顶层 verdict
                  # 只代表首过率轴（design 裁 e），不得被读成「成本轴也饱和」。
                  "axis_verdicts": {
                      "first_pass_rate": ("SATURATED" if first_rate >= 1.0
                                          else "HEADROOM_AVAILABLE"),
                      "cost": ("UNKNOWN" if not cost_known else
                               ("HEADROOM_AVAILABLE"
                                if (len(retries) >= 2 or len(anomalies) >= 2)
                                else "SATURATED"))}}
        if not cost_known:
            detail["qualifiers"] = ["text 模式会话无 usage：成本轴 UNKNOWN，仅首过率轴可判"]
        if review_fail:
            verdict = "BLOCKED"
            detail["problems"] = [f"REVIEW_NOT_PASS:{i}" for i in review_fail]
        elif first_rate < 1.0:
            verdict = "HEADROOM_AVAILABLE"
            detail["primary_metric"] = "first_pass_rate"
        elif cost_known and (len(retries) >= 2 or len(anomalies) >= 2):
            verdict = "HEADROOM_AVAILABLE"
            detail["primary_metric"] = "cost_per_delivery"
        else:
            verdict = "SATURATED_NO_HEADROOM"
    out = Path(args.out) if args.out else (rsi_s2h_closeout_dir() / "headroom.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schema": "simpraxis.rsi_s2h.headroom.v1", "verdict": verdict, **detail}
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"verdict": verdict, "path": str(out),
                      "problems": doc.get("problems", [])}, ensure_ascii=False))
    return 0 if verdict in ("HEADROOM_AVAILABLE", "SATURATED_NO_HEADROOM") else 2


if __name__ == "__main__":
    raise SystemExit(main())
