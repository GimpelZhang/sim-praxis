#!/usr/bin/env python3
"""补齐历史会话账的「有 start 无 end」尾巴——只结账，**不伪填用量**。

S2e 遗留 8 个未闭合会话（进程被上下文截断/人工终止）。本脚本：
* 枚举 `session_start - session_end` 的 session_id；
* 对每个调用 ``SessionLedger.finish(usage=None, exit_status="UNKNOWN_END")``
  （usage.status=UNKNOWN，禁止填 0/估算）；
* 已有 end 的跳过（防重复结账）；落一份只读记录到 S2f evidence 根。

用法：python scripts/track/close_unclosed_sessions.py [--ledger PATH]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2e_sessions_dir,
                                               rsi_s2f_evidence_root)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402


def close_unclosed(*, ledger_path: Path, exit_status: str = "UNKNOWN_END") -> dict:
    ledger = SessionLedger(ledger_path, hard_cap_sessions=10000)
    rows = ledger.read()
    started = [r for r in rows if r.get("kind") == "session_start"]
    ended = {str(r.get("session_id")) for r in rows if r.get("kind") == "session_end"}
    pending = [r for r in started if str(r.get("session_id")) not in ended]
    closed = []
    for row in pending:
        sid = str(row.get("session_id"))
        ledger.finish(session_id=sid, usage=None, exit_status=exit_status)
        closed.append({"session_id": sid, "touchpoint": row.get("touchpoint"),
                       "started_at_utc": row.get("ts_iso"), "exit_status": exit_status})
    after = ledger.read()
    still = [r for r in after if r.get("kind") == "session_start"
             and str(r.get("session_id")) not in
             {x.get("session_id") for x in after if x.get("kind") == "session_end"}]
    return {"schema": "simpraxis.rsi_s2f.session_closeout.v1",
            "ledger": str(ledger_path), "closed": closed,
            "still_unclosed": len(still), "total_starts": len(started),
            "total_ends_after": sum(1 for r in after if r.get("kind") == "session_end"),
            "closed_at_utc": utc_now_iso_z()}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="补齐未闭合会话（usage=UNKNOWN，不估算）")
    ap.add_argument("--ledger", default="")
    ap.add_argument("--exit-status", default="UNKNOWN_END")
    args = ap.parse_args(argv)
    path = Path(args.ledger) if args.ledger else (rsi_s2e_sessions_dir() / "sessions.jsonl")
    report = close_unclosed(ledger_path=path, exit_status=args.exit_status)
    out_dir = ensure_private_dir(rsi_s2f_evidence_root() / "session_closeout", mode=0o700)
    (out_dir / "session_closeout.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"closed": len(report["closed"]),
                      "still_unclosed": report["still_unclosed"],
                      "path": str(out_dir / "session_closeout.json")},
                     ensure_ascii=False))
    return 0 if report["still_unclosed"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
