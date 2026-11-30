#!/usr/bin/env python3
"""S2e 阶段 4：τ_k 交接包（只带轨迹/读数/成本，**不附人工诊断**）。

读会话账（rsi_track/sessions/sessions.jsonl）+ 逐项 summary/loop_result/gates，
产出 ``closeout/tau_k_first_batch.json``：每项完成等级、救援、首失败点、会话数、
token 成本（in/out/cache_read 分列，UNKNOWN 不补零）、Gate 自批标记。
供 R2 侧选择主指标（无救援完成率 / 首失败点后移 / 修复次数）——本文件不含结论。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (rsi_s2e_closeout_dir,  # noqa: E402
                                               rsi_s2e_first_batch_dir,
                                               rsi_s2e_sessions_dir)

ITEMS = ("T1-3", "T2-6")


def _load(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _usage_index(rows: "list[dict]") -> "dict[str, dict]":
    """session_end → usage；按 session_id 索引。"""
    out = {}
    for r in rows:
        if r.get("kind") == "session_end":
            out[str(r.get("session_id"))] = r.get("usage") or {}
    return out


def build() -> dict:
    rows = []
    sp = rsi_s2e_sessions_dir() / "sessions.jsonl"
    if sp.is_file():
        rows = [json.loads(line) for line in sp.read_text(encoding="utf-8").splitlines()
                if line.strip()]
    usage = _usage_index(rows)
    starts = {str(r.get("session_id")): r for r in rows
              if r.get("kind") == "session_start"}
    tot = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
           "reported": 0, "unknown": 0, "unclosed": 0}
    unclosed = 0
    for sid in starts:
        if sid not in usage:
            unclosed += 1          # 有 start 无 end：用量未测（与 closure_judge 的 UNKNOWN 口径分开）
            continue
        u = usage[sid]
        if u.get("status") == "UNKNOWN":
            tot["unknown"] += 1
            continue
        tot["reported"] += 1
        for k in ("input_tokens", "output_tokens", "cache_read_input_tokens"):
            v = u.get(k)
            if isinstance(v, (int, float)):
                tot[k] += int(v)

    tot["unclosed"] = unclosed
    items = []
    base = rsi_s2e_first_batch_dir()
    for item in ITEMS:
        wr = base / item
        summary = _load(wr / "summary.json") or {}
        loop = _load(wr / "loop_result.json") or {}
        g1 = _load(wr / "gates" / "gate1.json") or {}
        g2 = _load(wr / "gates" / "gate2.json") or {}
        review = _load(wr / "review.json") or {}
        merged = (review.get("merged") or {}).get("verdict")
        acc = summary.get("acceptance") or loop.get("acceptance") or {}
        items.append({
            "item": item,
            "state": summary.get("state") or loop.get("state"),
            "acceptance_level": acc.get("level"),
            "acceptance_verdict": acc.get("verdict"),
            "review_verdict": merged,
            "sessions": summary.get("sessions", loop.get("sessions")),
            "repairs": summary.get("repairs", loop.get("repairs")),
            "assisted": summary.get("assisted", loop.get("assisted")),
            "first_failure": summary.get("first_failure", loop.get("first_failure")),
            "gate1_self_declared": bool(g1) and not g1.get("real_human_card"),
            "gate2_self_declared": bool(g2) and not g2.get("real_human_card"),
        })

    return {
        "schema": "simpraxis.rsi_s2e.tau_k.v1",
        "generated_at_iso": utc_now_iso_z(),
        "excludes_human_diagnosis": True,
        "items": items,
        "cost": {"sessions": len(starts), "usage": tot,
                 "note": "价格 UNKNOWN 不补零；cache_read 单列不与 in/out 相加"},
        "first_failure_distribution": {
            str(f): sum(1 for it in items if it["first_failure"] == f)
            for f in {it["first_failure"] for it in items}},
        "r2_claim": False,
    }


def main() -> int:
    doc = build()
    out = rsi_s2e_closeout_dir() / "tau_k_first_batch.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(json.dumps({"path": str(out), "items": [(i["item"], i["state"]) for i in doc["items"]],
                      "sessions": doc["cost"]["sessions"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
