#!/usr/bin/env python3
"""RSI-S2D1 盲分类合并（双通道 A/B + 可选 design 分歧裁决）。

输入 index.json（单元集合）+ classification_A.json/B.json + adjudication.json。
输出 review/classified_units.json（逐单元 class/reason/通道一致性/分歧裁决）。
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
from orchestrator.common.runtime_paths import rsi_s2d1_review_dir  # noqa: E402

from scripts.track.s2d1 import spec as S  # noqa: E402


def _norm_channel(doc: Any, expected: set[str]) -> "tuple[dict[str, dict], list[str]]":
    problems = []
    cls = (doc or {}).get("classifications") if isinstance(doc, dict) else None
    if not isinstance(cls, dict):
        return {}, ["CLASSIFICATIONS_MISSING"]
    out = {}
    for uid in sorted(expected):
        e = cls.get(uid)
        if not isinstance(e, dict):
            problems.append(f"MISSING_UNIT:{uid}")
            continue
        c = str(e.get("class") or "")
        if c not in S.CLASS_LABELS:
            problems.append(f"BAD_CLASS:{uid}:{c!r}")
            continue
        if not str(e.get("reason") or "").strip():
            problems.append(f"EMPTY_REASON:{uid}")
            continue
        out[uid] = {"class": c, "reason": str(e.get("reason")),
                    "evidence": list(e.get("evidence") or [])}
    extra = set(cls) - expected
    if extra:
        problems.append(f"EXTRA_UNITS:{sorted(extra)}")
    return out, problems


def merge(*, review_dir: "Path | None" = None,
          adjudication_path: "Path | None" = None) -> "dict[str, Any]":
    rd = Path(review_dir) if review_dir else rsi_s2d1_review_dir()
    index = json.loads((rd / "blind_packets" / "index.json").read_text(encoding="utf-8"))
    expected = set(index["failed_ids"])
    problems: "list[str]" = []
    channels: "dict[str, dict[str, dict]]" = {}
    for ch in ("A", "B"):
        p = rd / f"classification_{ch}.json"
        if not p.is_file():
            problems.append(f"MISSING_CHANNEL:{ch}")
            channels[ch] = {}
            continue
        doc = json.loads(p.read_text(encoding="utf-8"))
        ch_out, ch_probs = _norm_channel(doc, expected)
        problems.extend(f"{ch}:{x}" for x in ch_probs)
        channels[ch] = ch_out
    adj_doc: "dict[str, Any]" = {}
    adj_path = adjudication_path or (rd / "adjudication.json")
    if Path(adj_path).is_file():
        adj_doc = json.loads(Path(adj_path).read_text(encoding="utf-8"))
    decisions = adj_doc.get("decisions") or {}
    units = {}
    disagreements = []
    unadjudicated = []
    for uid in sorted(expected):
        a = channels.get("A", {}).get(uid)
        b = channels.get("B", {}).get(uid)
        info = index["units"][uid]
        if a is None or b is None:
            continue
        if a["class"] == b["class"]:
            final = a["class"]
            reason = a["reason"]
            resolution = "channels_agree"
            evidence = a.get("evidence") or []
        else:
            disagreements.append({"unit_id": uid, "A": a["class"], "B": b["class"]})
            dec = decisions.get(uid)
            if isinstance(dec, dict) and dec.get("class") in S.CLASS_LABELS:
                final = str(dec["class"])
                reason = str(dec.get("reason") or "design adjudication")
                resolution = "design_adjudicated"
                evidence = list(dec.get("evidence") or [])
            else:
                unadjudicated.append(uid)
                final = None
                reason = "UNADJUDICATED"
                resolution = "unadjudicated"
                evidence = []
        units[uid] = {
            "split": info["split"], "scene_id": info.get("scene_id"),
            "baseline_y": info.get("y"),
            "class": final, "reason": reason, "evidence": evidence,
            "resolution": resolution,
            "channel_A": a["class"] if a else None,
            "channel_B": b["class"] if b else None,
        }
    if unadjudicated:
        problems.append(f"UNADJUDICATED:{sorted(unadjudicated)}")
    counts = {}
    for sp in ("dev", "validation"):
        counts[sp] = {
            "C": sum(1 for u in units.values() if u["split"] == sp and u["class"] == "C"),
            "M": sum(1 for u in units.values() if u["split"] == sp and u["class"] == "M"),
            "total": sum(1 for u in units.values() if u["split"] == sp),
        }
    doc = {
        "schema": S.SCHEMA_CLASSIFY,
        "created_iso": utc_now_iso_z(),
        "n_units": len(units),
        "counts": counts,
        "disagreements": disagreements,
        "unadjudicated": unadjudicated,
        "problems": problems,
        "rubric": S.CLASS_RUBRIC,
        "decision_rules": S.CLASS_DECISION_RULES,
        "units": units,
    }
    out = rd / "classified_units.json"
    fsutil.atomic_write_text(
        out, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return {"out": str(out), "problems": problems, "counts": counts,
            "disagreements": len(disagreements), "n_units": len(units)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="合并双通道盲分类")
    ap.add_argument("--review-dir", default="")
    ap.add_argument("--adjudication", default="")
    args = ap.parse_args(argv)
    res = merge(review_dir=Path(args.review_dir) if args.review_dir else None,
                adjudication_path=Path(args.adjudication) if args.adjudication else None)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if not res["problems"] else 3


if __name__ == "__main__":
    sys.exit(main())
