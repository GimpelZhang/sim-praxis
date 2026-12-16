#!/usr/bin/env python3
"""S2-E1 阶段 2：合并双通道盲评归类 + design 分歧裁决（AC-07/AC-11）。

输入：``review/classification_A.json``、``review/classification_B.json``、
可选 ``review/adjudication.json``（design 揭盲前裁决，只涉盲 ID）。
输出：``review/classified_units.json``（含执行去重后的逐单元事件与失败类）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2e1_prereg_dir, rsi_s2e1_review_dir)

from scripts.track.s2e1 import prereg as PR  # noqa: E402
from scripts.track.s2e1 import spec as S  # noqa: E402


def _load(path: Path) -> "dict[str, Any]":
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _norm_events(events: Any) -> "tuple[list[dict[str, str]], int]":
    """校验并执行去重（同根因只留一条；记录被去重条数）。"""
    if not isinstance(events, list):
        raise ValueError("events not list")
    seen: "dict[str, dict[str, str]]" = {}
    order: "list[str]" = []
    removed = 0
    for e in events:
        if not isinstance(e, dict):
            raise ValueError("event not object")
        cls = str(e.get("class") or "")
        rc = str(e.get("root_cause") or "").strip()
        if cls not in S.FAILURE_CLASSES:
            raise ValueError(f"unknown class {cls!r}")
        if not rc:
            raise ValueError("empty root_cause")
        key = f"{cls}::{rc}"
        if key in seen:
            removed += 1
            continue
        seen[key] = {"class": cls, "root_cause": rc,
                     "evidence": str(e.get("evidence") or "")}
        order.append(key)
    return [seen[k] for k in order], removed


def _signature(events: "list[dict[str, str]]") -> "frozenset[tuple[str, str]]":
    return frozenset((e["class"], e["root_cause"]) for e in events)


def merge(*, prereg_path: Path, review_dir: Path, out_path: "Path | None" = None
          ) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    rd = Path(review_dir)
    problems: "list[str]" = []
    channels: "dict[str, dict[str, Any]]" = {}
    for ch in ("A", "B"):
        p = rd / f"classification_{ch}.json"
        if not p.is_file():
            problems.append(f"MISSING_CHANNEL_{ch}")
            channels[ch] = {}
        else:
            doc = _load(p)
            channels[ch] = doc.get("classifications") or {}
    adj_path = rd / "adjudication.json"
    adjudication = _load(adj_path) if adj_path.is_file() else {}
    decisions = adjudication.get("decisions") or {}
    rows: "list[dict[str, Any]]" = []
    disagreements: "dict[str, Any]" = {}
    unadjudicated: "list[str]" = []
    dedup_removed_total = 0
    for unit in prereg["units"]:
        blind = unit["blind_id"]
        q = unit["unit_id"]
        per_ch: "dict[str, list[dict[str, str]]]" = {}
        for ch in ("A", "B"):
            entry = channels.get(ch, {}).get(blind)
            if entry is None:
                problems.append(f"{ch}:MISSING_BLIND:{blind}")
                evs: "list[dict[str, str]]" = []
            else:
                try:
                    evs_norm, removed = _norm_events(entry.get("events") or [])
                    dedup_removed_total += removed
                    evs = evs_norm
                except ValueError as exc:
                    problems.append(f"{ch}:{blind}:BAD_EVENTS:{exc}")
                    evs = []
            per_ch[ch] = evs
        sigA = _signature(per_ch["A"])
        sigB = _signature(per_ch["B"])
        if sigA == sigB:
            final = per_ch["A"]
            resolution = "channels_agree"
        else:
            disagreements[blind] = {
                "A": sorted((c, r) for c, r in sigA),
                "B": sorted((c, r) for c, r in sigB),
            }
            dec = decisions.get(blind)
            if dec is not None:
                if isinstance(dec.get("events"), list):
                    try:
                        final, removed = _norm_events(dec["events"])
                        dedup_removed_total += removed
                        resolution = "adjudicated"
                    except ValueError as exc:
                        problems.append(f"ADJ:{blind}:BAD_EVENTS:{exc}")
                        final = []
                        resolution = "adjudicated_invalid"
                else:
                    problems.append(f"ADJ:{blind}:NO_EVENTS_LIST")
                    final = []
                    resolution = "adjudicated_invalid"
            else:
                final = []
                resolution = "unadjudicated"
                unadjudicated.append(blind)
        classes = sorted({e["class"] for e in final})
        rows.append({
            "blind_id": blind,
            "question_id": q,
            "events": final,
            "event_count": len(final),
            "failure_classes": classes,
            "resolution": resolution,
        })
    doc = {
        "schema": "simpraxis.rsi_s2e1.classified_units.v1",
        "created_iso": utc_now_iso_z(),
        "dedup_rule": S.DEDUP_RULE,
        "dedup_removed_total": dedup_removed_total,
        "rows": rows,
        "disagreements": disagreements,
        "unadjudicated_disagreements": unadjudicated,
        "decisions_applied": sorted(decisions.keys()),
        "problems": problems,
    }
    op = Path(out_path) if out_path else rd / "classified_units.json"
    fsutil.ensure_private_dir(op.parent, mode=0o700)
    fsutil.atomic_write_text(
        op, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="合并 S2E1 盲评归类与裁决")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--review-dir", default=str(rsi_s2e1_review_dir()))
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    doc = merge(prereg_path=Path(args.prereg), review_dir=Path(args.review_dir),
                out_path=Path(args.out) if args.out else None)
    print(json.dumps({
        "rows": len(doc["rows"]),
        "disagreements": len(doc["disagreements"]),
        "unadjudicated": doc["unadjudicated_disagreements"],
        "problems": doc["problems"],
        "dedup_removed_total": doc["dedup_removed_total"],
    }, ensure_ascii=False, indent=2))
    return 0 if not doc["problems"] and not doc["unadjudicated_disagreements"] else 3


if __name__ == "__main__":
    sys.exit(main())
