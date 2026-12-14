#!/usr/bin/env python3
"""S2-C 阶段 3：生成判件 ``closeout/r3_verdict.json``（AC-11）。

输入 ``review/classified_units.json``（双通道合并 + 裁决后的行）；输出含 E1–E5、
功效声明、逐单元表、判词与 LOCK/HEAD 绑定。判词由明细重算，不接受手填。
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
import subprocess
from pathlib import Path
from typing import Any

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_closeout_dir, rsi_s2c_accum_prereg_dir,
    rsi_s2c_accum_review_dir)

from scripts.track.s2c import analyze_accumulation as AA
from scripts.track.s2c import lock_s2c as LK

SCHEMA = "simpraxis.rsi_s2c.r3_verdict.v1"


def _git_head() -> str:
    try:
        return subprocess.run(["git", "-C", str(_REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return "UNKNOWN"


def make(*, review_dir: Path, lock_path: Path, out_path: Path,
         allow_paused: bool = False) -> "dict[str, Any]":
    doc = json.loads((review_dir / "classified_units.json")
                     .read_text(encoding="utf-8"))
    rows = doc.get("rows") or []
    incomplete = [r.get("unit_id") for r in rows
                  if r.get("paused_needs_continuation")
                  or r.get("transient_failure") or r.get("supplier_quota")]
    if incomplete and not allow_paused:
        raise SystemExit(
            "INCOMPLETE_UNITS_PENDING_RERUN/RULING: "
            + ", ".join(map(str, incomplete)))
    summary = AA.summarize(rows)
    verdict = {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "engine_head": _git_head(),
        "lock_sha256": LK.lock_sha(lock_path),
        "verdict": summary["verdict"],
        "summary": summary,
        "units": rows,
        "classification_problems": doc.get("problems"),
        "unadjudicated": doc.get("unadjudicated_disagreements"),
        "power_statement": summary["power"],
        "early_giveup_disclosure": {
            "units": [{"unit_id": r["unit_id"], "arm": r["arm"],
                       "tool_calls_lower_bound": r.get("e2_tool_calls"),
                       "wallclock_s": r.get("e2_wallclock_s")}
                      for r in rows if r.get("e2_status") == "censored_early"],
            "note": ("EARLY_GIVEUP：非墙/无标记/无遥测，E2 右删失、下界=已发生"
                     "工具调用数；不进插补，判定方向对 P 保守；逐单元披露如上"),
        },
        "no_flip": ("判词一经确定，不通过重跑、换种子或改阈值翻案；"
                    "未达显著只能表述为「未检出」"),
    }
    fsutil.ensure_private_dir(Path(out_path).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(out_path),
        json.dumps(verdict, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return verdict


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 生成 R3 判件")
    ap.add_argument("--review-dir", default=str(rsi_s2c_accum_review_dir()))
    ap.add_argument("--lock", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG-LOCK.json"))
    ap.add_argument("--allow-paused", action="store_true",
                    help="仅用户裁决后使用；默认拒绝未决 paused 单元")
    ap.add_argument("--out", default=str(
        Path(rsi_s2c_accum_closeout_dir()) / "r3_verdict.json"))
    args = ap.parse_args(argv)
    verdict = make(review_dir=Path(args.review_dir),
                   lock_path=Path(args.lock), out_path=Path(args.out),
                   allow_paused=args.allow_paused)
    print(json.dumps({"out": args.out, "verdict": verdict["verdict"],
                      "units": len(verdict["units"])},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
