#!/usr/bin/env python3
"""S2-C 战役进度（只读；供执行会话在看门狗运行期间核对）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2c_accum_prereg_dir, rsi_s2c_accum_review_dir,
    rsi_s2c_accum_sessions_dir)


def main() -> int:
    prereg = json.loads((Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json")
                        .read_text(encoding="utf-8"))
    sessions = Path(rsi_s2c_accum_sessions_dir())
    rev11_path = Path(rsi_s2c_accum_review_dir()) / "e2_rev11.json"
    rev11 = {}
    if rev11_path.is_file():
        rev11 = json.loads(rev11_path.read_text(encoding="utf-8")).get(
            "units", {})
    done = 0
    rows = []
    total_cost = 0.0
    for unit in sorted(prereg["units"], key=lambda u: u["order"]):
        rp = sessions / f"{unit['unit_id']}_result.json"
        if not rp.is_file():
            rows.append(f"{unit['order']:>2} {unit['unit_id']:<14} {unit['arm']:<3} "
                        "PENDING")
            continue
        r = json.loads(rp.read_text(encoding="utf-8"))
        done += 1
        e2 = rev11.get(unit["unit_id"]) or r.get("e2") or {}
        unit_cost = sum(float((x.get("usage") or {}).get("total_cost_usd") or 0)
                        for x in (r.get("sessions") or []))
        total_cost += unit_cost
        rows.append(
            f"{unit['order']:>2} {unit['unit_id']:<14} {unit['arm']:<3} "
            f"n={r.get('session_count')} del={int(bool(r.get('delivered')))} "
            f"e2={e2.get('status')} calls={e2.get('tool_calls')} "
            f"iso={(r.get('isolation') or {}).get('verdict')} "
            f"handoff={int(bool(r.get('handoff_present')))} "
            f"quota={int(bool(r.get('supplier_quota')))} "
            f"paused={int(bool(r.get('paused_needs_continuation')))} "
            f"cost=${unit_cost:.2f}")
    state_path = sessions / "campaign_state.json"
    state = (json.loads(state_path.read_text(encoding="utf-8"))
             if state_path.is_file() else {})
    ledger = sessions / "sessions.jsonl"
    n_sessions = (sum(1 for line in ledger.read_text(encoding="utf-8").splitlines()
                      if line.strip()) if ledger.is_file() else 0)
    print(f"units {done}/{len(prereg['units'])}; session-ledger rows={n_sessions}; "
          f"stopped={state.get('stopped')!r}; cumulative_cost=${total_cost:.2f}")
    for row in rows:
        print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
