#!/usr/bin/env python3
"""S2-E1 战役进度器（零 LLM，只读）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2e1_prereg_dir, rsi_s2e1_units_dir)

from scripts.track.s2e1 import prereg as PR  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--units-dir", default=str(rsi_s2e1_units_dir()))
    args = ap.parse_args(argv)
    prereg = PR.load_prereg(Path(args.prereg))
    ud = Path(args.units_dir)
    state = {}
    sp = ud / "campaign_state.json"
    if sp.is_file():
        state = json.loads(sp.read_text(encoding="utf-8"))
    rows = []
    for u in prereg["units"]:
        blind = u["blind_id"]
        rp = ud / f"{blind}_result.json"
        if rp.is_file():
            r = json.loads(rp.read_text(encoding="utf-8"))
            rows.append({
                "question": u["unit_id"], "blind_id": blind,
                "hidden_pass": r.get("hidden_pass"),
                "e1_first_pass": r.get("e1_first_pass"),
                "failure_classes": r.get("failure_classes"),
                "sessions": r.get("session_count"),
                "cont": r.get("continuation_count"),
                "tools": r.get("tool_calls_total"),
                "cost_usd": (r.get("usage_total") or {}).get("total_cost_usd"),
                "isolation": (r.get("isolation") or {}).get("verdict"),
                "finished": r.get("finished_iso"),
            })
        else:
            rows.append({"question": u["unit_id"], "blind_id": blind,
                         "status": "pending"})
    ledger_rows = 0
    lp = ud / "sessions.jsonl"
    if lp.is_file():
        ledger_rows = sum(1 for ln in lp.read_text().splitlines() if ln.strip())
    print(json.dumps({
        "order": prereg["run_order"],
        "completed": state.get("completed"),
        "stopped": state.get("stopped"),
        "reserve_used": state.get("reserve_used"),
        "continuation_used": state.get("continuation_used"),
        "session_ledger_rows": ledger_rows,
        "units": rows,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
