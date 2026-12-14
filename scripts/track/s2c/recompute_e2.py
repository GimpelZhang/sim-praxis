#!/usr/bin/env python3
"""按 LOCK rev11 规则从已存原始时间戳重算 E2（design 2026-12-14 裁决）。

已跑单元不重跑、不改原始 `*_result.json`；重算件写
``sessions/<unit>_e2_rev11.json`` 与合并 ``review/e2_rev11.json``。
分析器优先使用 rev11 件（统一口径，不取优）。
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
from typing import Any

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_prereg_dir, rsi_s2c_accum_review_dir,
    rsi_s2c_accum_sessions_dir)

from scripts.track.s2c import e2_rules as E2R
from scripts.track.s2c import prereg as PR

SCHEMA = "simpraxis.rsi_s2c.e2_rev11.v1"


def recompute(*, prereg_path: Path, sessions_dir: Path,
              review_dir: Path) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    max_sessions = int(prereg["budget"]["max_sessions_per_unit"])
    out: "dict[str, Any]" = {"schema": SCHEMA,
                             "created_iso": utc_now_iso_z(),
                             "rule": "LOCK rev11 (late-marker tolerance 120s)",
                             "units": {}}
    for unit in prereg["units"]:
        rp = sessions_dir / f"{unit['unit_id']}_result.json"
        if not rp.is_file():
            continue
        res = json.loads(rp.read_text(encoding="utf-8"))
        sessions = res.get("sessions") or []
        e2 = E2R.e2_from_sessions(sessions, max_sessions)
        out["units"][unit["unit_id"]] = e2
        fsutil.atomic_write_text(
            sessions_dir / f"{unit['unit_id']}_e2_rev11.json",
            json.dumps(e2, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    fsutil.atomic_write_text(
        review_dir / "e2_rev11.json",
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C E2 rev11 重算")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--sessions-dir", default=str(rsi_s2c_accum_sessions_dir()))
    ap.add_argument("--review-dir", default=str(rsi_s2c_accum_review_dir()))
    args = ap.parse_args(argv)
    out = recompute(prereg_path=Path(args.prereg),
                    sessions_dir=Path(args.sessions_dir),
                    review_dir=Path(args.review_dir))
    print(json.dumps({u: {"status": v["status"], "reason": v["reason"],
                          "calls": v["tool_calls"], "offset_s": v["offset_s"]}
                      for u, v in out["units"].items()},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
