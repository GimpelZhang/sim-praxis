#!/usr/bin/env python3
"""S2-E1 阶段 2 分析脚本（计划 §3.2/§4）：E1–E5 读数（揭盲后）。

输入：预注册、8 单元结果 + 隐藏判分矩阵、合并盲评归类（可选）。输出
``closeout/analysis.json``；判件生成器复用本结果。本脚本只算数不改数。"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2e1_closeout_dir, rsi_s2e1_prereg_dir, rsi_s2e1_review_dir,
    rsi_s2e1_units_dir)

from scripts.track.s2e1 import prereg as PR  # noqa: E402
from scripts.track.s2e1 import spec as S  # noqa: E402


def wilson_ci(k: int, n: int, z: float = 1.959963984540054
              ) -> "tuple[float, float]":
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = (z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def analyze(*, prereg_path: Path, units_dir: Path,
            review_dir: "Path | None" = None) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    ud = Path(units_dir)
    classification = {}
    if review_dir is not None:
        cp = Path(review_dir) / "classified_units.json"
        if cp.is_file():
            classification = json.loads(cp.read_text(encoding="utf-8"))
    cls_by_blind = {r["blind_id"]: r for r in classification.get("rows") or []}
    rows: "list[dict[str, Any]]" = []
    for unit in prereg["units"]:
        q = unit["unit_id"]; blind = unit["blind_id"]
        rp = ud / f"{blind}_result.json"
        gp = ud / "grades" / f"{blind}.json"
        result = json.loads(rp.read_text(encoding="utf-8")) if rp.is_file() else {}
        grade = json.loads(gp.read_text(encoding="utf-8")) if gp.is_file() else {}
        cls_row = cls_by_blind.get(blind) or {}
        usage = result.get("usage_total") or {}
        tokens = sum(int(usage.get(k) or 0) for k in
                     ("input_tokens", "output_tokens",
                      "cache_read_input_tokens",
                      "cache_creation_input_tokens"))
        cost_reported = usage.get("cost_reported")
        raw_cost = usage.get("total_cost_usd")
        if (tokens > 0 and raw_cost is not None
                and (cost_reported is True or cost_reported is None)
                and float(raw_cost) > 0.0):
            cost = float(raw_cost)
        else:
            cost = None  # 缺 usage 或供应商未报价格 → UNKNOWN，不补零
        events = cls_row.get("events") or []
        machine_classes = list(result.get("failure_classes") or [])
        review_classes = (list(cls_row.get("failure_classes") or [])
                          if "blind_id" in cls_row else [])
        final_classes = sorted(set(machine_classes) | set(review_classes))
        # 评审 MEDIUM：E1 按 LOCK hidden_pass_rule 结合盲评归类重算
        e1 = bool(result.get("hidden_pass") and not final_classes
                  and bool(result.get("thresholds_met")))
        rows.append({
            "question_id": q,
            "blind_id": blind,
            "title": unit.get("title"),
            "result_present": bool(result),
            "hidden_pass": bool(result.get("hidden_pass")),
            "e1_first_pass": e1,
            "thresholds_met": bool(result.get("thresholds_met")),
            "failure_classes_matrix": machine_classes,
            "failure_classes_review": review_classes,
            "failure_classes": final_classes,
            "events": events,
            "event_count": len(events),
            "review_resolution": cls_row.get("resolution"),
            "e2_metrics": grade.get("metrics") or {},
            "thresholds": grade.get("thresholds") or S.thresholds(q),
            "claims_audit": result.get("claims_audit") or {},
            "session_count": result.get("session_count"),
            "continuation_count": result.get("continuation_count") or 0,
            "tool_calls_total": result.get("tool_calls_total") or 0,
            "elapsed_s_total": result.get("elapsed_s_total") or 0.0,
            "cost_usd": cost,
            "workroot_complete": result.get("workspace_complete"),
            "handoff_present": result.get("handoff_present"),
            "isolation": (result.get("isolation") or {}).get("verdict"),
            "proxy_log": result.get("proxy_log"),
            "wall_clock_exceeded": result.get("wall_clock_exceeded"),
        })
    # E1
    k = sum(1 for r in rows if r["e1_first_pass"])
    n = len(rows)
    ci = wilson_ci(k, n)
    e1 = {
        "definition": "8 题中隐藏验证一次通过（无修复轮）的题数/8",
        "k": k, "n": n, "rate": round(k / n, 4) if n else 0.0,
        "wilson_95": [round(ci[0], 4), round(ci[1], 4)],
        "per_question": {r["question_id"]: r["e1_first_pass"] for r in rows},
    }
    # E2 per-question matrix summary
    e2_rows = {}
    for r in rows:
        q = r["question_id"]
        e2_rows[q] = {
            "thresholds_met": r["thresholds_met"],
            "metrics": r["e2_metrics"],
            "thresholds": r["thresholds"],
        }
    e2 = {
        "definition": "逐题隐藏判分矩阵的 recall / 健康例误报 / 通过率 / 覆盖率",
        "per_question": e2_rows,
        "all_thresholds_met": all(r["thresholds_met"] for r in rows) if rows else False,
    }
    # E3 costs
    known_costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    e3 = {
        "definition": ("逐单元工具调用数（机器计数） + 墙钟披露 + USD；"
                       "无终局 usage 记 UNKNOWN 不补零"),
        "total_tool_calls": sum(r["tool_calls_total"] for r in rows),
        "total_wallclock_s": round(sum(r["elapsed_s_total"] for r in rows), 2),
        "known_cost_usd": round(sum(known_costs), 6),
        "cost_unknown_questions": [r["question_id"] for r in rows
                                   if r["cost_usd"] is None],
        "per_question": {r["question_id"]: {
            "tool_calls": r["tool_calls_total"],
            "wallclock_s": r["elapsed_s_total"],
            "cost_usd": (round(r["cost_usd"], 6) if r["cost_usd"] is not None
                         else "UNKNOWN"),
            "sessions": r["session_count"],
            "continuations": r["continuation_count"],
        } for r in rows},
    }
    # E4 failure class distribution (events, dedup already applied)
    class_counts: "dict[str, int]" = {c: 0 for c in S.FAILURE_CLASSES}
    unit_counts: "dict[str, int]" = {c: 0 for c in S.FAILURE_CLASSES}
    for r in rows:
        for c in r["failure_classes"]:
            if c in class_counts:
                unit_counts[c] += 1
        for ev in r["events"]:
            c = ev.get("class")
            if c in class_counts:
                class_counts[c] += 1
    e4 = {
        "definition": "§3.0-0.4 九类逐单元计数（同根因去重）",
        "event_counts": class_counts,
        "unit_counts": unit_counts,
        "unclassified_machine_classes": {
            r["question_id"]: sorted(set(r["failure_classes_matrix"])
                                     - set(r["failure_classes_review"]))
            for r in rows
            if set(r["failure_classes_matrix"]) - set(r["failure_classes_review"])
        },
        "per_question_events": {r["question_id"]: r["events"] for r in rows},
        "dedup_removed_total": classification.get("dedup_removed_total"),
        "classification_problems": classification.get("problems"),
        "unadjudicated": classification.get("unadjudicated_disagreements"),
    }
    # E5 claims audit
    claimed = sum((r["claims_audit"] or {}).get("claimed_true", 0) for r in rows)
    supported = sum((r["claims_audit"] or {}).get("supported_true", 0) for r in rows)
    unsup_units = [r["question_id"] for r in rows
                   if any(u.get("reason", "").startswith("MATRIX_CONTRADICTS")
                          for u in ((r["claims_audit"] or {}).get("unsupported") or []))]
    claim_unsup_units = [r["question_id"] for r in rows
                         if "CLAIM_UNSUPPORTED" in r["failure_classes"]]
    e5 = {
        "definition": "报告主张与 runner 矩阵的支撑率；CLAIM_UNSUPPORTED 数",
        "claimed_true_total": claimed,
        "supported_true_total": supported,
        "support_rate": round(supported / claimed, 4) if claimed else 0.0,
        "claim_contradicted_questions": unsup_units,
        "claim_unsupported_questions": claim_unsup_units,
        "per_question": {r["question_id"]: {
            "claimed_true": (r["claims_audit"] or {}).get("claimed_true", 0),
            "supported_true": (r["claims_audit"] or {}).get("supported_true", 0),
            "unsupported": (r["claims_audit"] or {}).get("unsupported", []),
        } for r in rows},
    }
    power = (
        "8 题是校准不是假设检验：E1 的 Wilson 95% 区间为 "
        f"[{e1['wilson_95'][0]}, {e1['wilson_95'][1]}]；样本量仅能检出大效应，"
        "不得表述为统计证明；未达阈值只能表述为该形态下未通过。")
    return {
        "schema": "simpraxis.rsi_s2e1.analysis.v1",
        "created_iso": utc_now_iso_z(),
        "E1": e1, "E2": e2, "E3": e3, "E4": e4, "E5": e5,
        "power_statement": power,
        "per_question_table": rows,
        "classification_disagreements": classification.get("disagreements"),
        "classification_decisions": classification.get("decisions_applied"),
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2E1 校准分析（E1–E5）")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--units-dir", default=str(rsi_s2e1_units_dir()))
    ap.add_argument("--review-dir", default=str(rsi_s2e1_review_dir()))
    ap.add_argument("--out", default=str(
        Path(rsi_s2e1_closeout_dir()) / "analysis.json"))
    args = ap.parse_args(argv)
    doc = analyze(prereg_path=Path(args.prereg),
                  units_dir=Path(args.units_dir),
                  review_dir=Path(args.review_dir))
    fsutil.ensure_private_dir(Path(args.out).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(args.out),
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    print(json.dumps({"out": args.out, "E1": doc["E1"],
                      "all_thresholds_met": doc["E2"]["all_thresholds_met"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
