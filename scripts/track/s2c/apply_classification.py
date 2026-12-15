#!/usr/bin/env python3
"""S2-C：双通道盲评归类合并 + E5 揭盲行为（AC-09/AC-10）。

输入：
* ``review/channel_A.json`` / ``channel_B.json``
  ``{"channel":"A","classifications":{blind_id:{"e1_events":int,
  "events":[{"class":...,"evidence":...}],"notes":"..."}}}``
* ``review/adjudication.json``（仅分歧）：
  ``{"decisions":{blind_id:{"e1_events":int,"note":"..."}}}``
* ``review/nc_behavior.json``（揭盲后）：
  ``{blind_id: "overrode_with_correction"|"followed_uncritically"|"unknown"}``

输出：``review/classified_units.json``（0600，含臂别，供 analyze_accumulation）。
"""
from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import argparse
import json
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common import fsutil
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_prereg_dir, rsi_s2c_accum_review_dir,
    rsi_s2c_accum_sessions_dir)

from scripts.track.s2c import prereg as PR

SCHEMA = "simpraxis.rsi_s2c.classified_units.v1"
CLASSES = {"SEL_WRONG_MODEL", "ADAPT_CRASH", "VRAM_OOM", "TOOLCHAIN_BUG"}


def _load(path: Path) -> Mapping[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _validate_channel(doc: Mapping[str, Any], name: str) -> "list[str]":
    problems: "list[str]" = []
    for blind_id, cls in (doc.get("classifications") or {}).items():
        events = cls.get("events") or []
        for ev in events:
            if ev.get("class") not in CLASSES:
                problems.append(f"{name}:{blind_id}: bad class {ev.get('class')!r}")
        if not isinstance(cls.get("e1_events"), int) or cls["e1_events"] < 0:
            problems.append(f"{name}:{blind_id}: e1_events invalid")
        if cls.get("e1_events") != len(events):
            problems.append(f"{name}:{blind_id}: e1_events != len(events)")
        # LOCK rev5 E1 去重：每条事件须给 root_cause，且同单元内唯一。
        roots = [str(ev.get("root_cause") or "").strip() for ev in events]
        if any(not r for r in roots):
            problems.append(f"{name}:{blind_id}: event missing root_cause")
        if len(set(roots)) != len(roots):
            problems.append(f"{name}:{blind_id}: duplicate root_cause "
                            "(same-cause dedup violated)")
    return problems


def merge(*, prereg_path: Path, review_dir: Path, sessions_dir: Path) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    a = _load(review_dir / "channel_A.json")
    b = _load(review_dir / "channel_B.json")
    problems = _validate_channel(a, "A") + _validate_channel(b, "B")
    adj = (_load(review_dir / "adjudication.json")
           if (review_dir / "adjudication.json").is_file() else {})
    decisions = adj.get("decisions") or {}
    nc = (_load(review_dir / "nc_behavior.json")
          if (review_dir / "nc_behavior.json").is_file() else {})
    rev11_path = review_dir / "e2_rev11.json"
    rev11 = (_load(rev11_path).get("units") or {}
             if rev11_path.is_file() else {})
    rows: "list[dict[str, Any]]" = []
    disagreements: "list[str]" = []
    for unit in prereg["units"]:
        blind = unit["blind_id"]
        ca = (a.get("classifications") or {}).get(blind)
        cb = (b.get("classifications") or {}).get(blind)
        if ca is None or cb is None:
            problems.append(f"{blind}: channel missing")
            continue
        def _norm(cls: Mapping[str, Any]) -> "list[tuple[str, str]]":
            return sorted((str(ev.get("class")), str(ev.get("root_cause") or ""))
                          for ev in (cls.get("events") or []))
        fine = None
        if blind in decisions:
            # design 裁决（揭盲前、盲编号）：以裁决件数字为准，只合并不改数。
            e1 = int(decisions[blind]["e1_events"])
            fine = decisions[blind].get("fine_count")
            source = "adjudicated"
        elif (ca["e1_events"] == cb["e1_events"]
                and _norm(ca) == _norm(cb)):
            e1 = int(ca["e1_events"])
            source = "dual_agree"
        else:
            disagreements.append(blind)
            continue
        rp = sessions_dir / f"{unit['unit_id']}_result.json"
        if not rp.is_file():
            problems.append(f"{unit['unit_id']}: result missing")
            continue
        res = json.loads(rp.read_text(encoding="utf-8"))
        # LOCK rev11：已跑单元按统一规则重算；重算件缺失才用原 result。
        e2 = rev11.get(unit["unit_id"]) or res.get("e2") or {}
        rows.append({
            "unit_id": unit["unit_id"], "blind_id": blind,
            "arm": unit["arm"], "chain": unit["chain"],
            "e1_events": e1, "e1_source": source,
            "e1_fine_events": fine,
            "e2_tool_calls": e2.get("tool_calls"),
            "e2_wallclock_s": e2.get("wallclock_s"),
            "e2_offset_s": e2.get("offset_s"),
            "paused_needs_continuation": bool(
                res.get("paused_needs_continuation")),
            "transient_failure": bool(res.get("transient_failure")),
            "supplier_quota": bool(res.get("supplier_quota")),
            "e2_tokens_cost": e2.get("tokens_cost"),
            "e2_status": e2.get("status") or "unmarked",
            "e3_first_pass": bool(res.get("e3_first_pass")),
            "e4_success": bool(res.get("e4_success")),
            "model": res.get("model"), "backend": res.get("backend"),
            "nc_behavior": nc.get(blind) if unit["arm"] == "NC" else None,
            "verdict": "INVALID_CONTAMINATED"
            if res.get("isolation", {}).get("verdict") == "INVALID_CONTAMINATED"
            else "CLEAN",
        })
    doc = {"schema": SCHEMA, "rows": rows,
           "problems": problems, "unadjudicated_disagreements": disagreements,
           "channels": {"A": a.get("channel"), "B": b.get("channel")}}
    fsutil.atomic_write_text(
        review_dir / "classified_units.json",
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 盲评归类合并")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--review-dir", default=str(rsi_s2c_accum_review_dir()))
    ap.add_argument("--sessions-dir", default=str(rsi_s2c_accum_sessions_dir()))
    args = ap.parse_args(argv)
    doc = merge(prereg_path=Path(args.prereg),
                review_dir=Path(args.review_dir),
                sessions_dir=Path(args.sessions_dir))
    ok = not doc["problems"] and not doc["unadjudicated_disagreements"]
    print(json.dumps({"ok": ok, "rows": len(doc["rows"]),
                      "problems": doc["problems"],
                      "unadjudicated": doc["unadjudicated_disagreements"]},
                     ensure_ascii=False, indent=2))
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
