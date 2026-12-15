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
    rsi_s2c_accum_review_dir, rsi_s2c_accum_sessions_dir)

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
         allow_paused: bool = False,
         sessions_dir: "Path | None" = None) -> "dict[str, Any]":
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
    costs: "dict[str, Any]" = {}
    if sessions_dir is not None:
        units_cost = {}
        for r in rows:
            uid = r["unit_id"]
            rp = Path(sessions_dir) / f"{uid}_result.json"
            if rp.is_file():
                res = json.loads(rp.read_text(encoding="utf-8"))
                c = sum(float((x.get("usage") or {}).get(
                    "total_cost_usd") or 0) for x in res.get("sessions") or [])
                units_cost[uid] = round(c, 6)
                r["cost_usd"] = round(c, 2)
                if uid == "robocasa-N3":
                    r["cost_note"] = "timeout kill; terminal usage absent -> UNKNOWN"
        costs = {
            "valid_units_exact_usd": round(sum(units_cost.values()), 6),
            "sunk_known_usd": 59.0,
            "sunk_known_detail": {"N1_instrument_v1": 21.19,
                                  "N1_quota_v1": 23.56,
                                  "NC2_transient_v1": 14.25},
            "sunk_unknown_count": 4,
            "unknown_cost_items": ["robocasa-N3 (valid unit, timeout kill)",
                                   "N2_partial", "N1_rev9", "P1_rev10", "P1_rev11"],
            "known_total_usd": round(sum(units_cost.values()) + 59.0, 6),
            "review_sessions_cost": "UNKNOWN (external agent sessions)",
        }
    verdict = {
        "schema": SCHEMA,
        "sensitivity": summary.get("sensitivity"),
        "e1_fine": summary.get("e1_fine"),
        "limitations": [
            "I-08: actor could see group label via /proc/mounts; mechanical scan found 0 label mentions in actor text across 14 units; predefined sensitivity analysis not triggered; future campaigns must use neutral workspace/mount names.",
            "I-09: blind packet v1 truncated to 40x400-char tool results without commands and carried a stale raw e2 field for early units; supplementary v2 packets carry all pre-marker candidates with command/exit code/head-tail results and rev11 E2; adjudication based on v2.",
            "E1 adjudication uses obstacle counts (one obstacle with a chain of errors counts once); fine-grained count is sensitivity analysis only, not verdict.",
            "E2 = tool_use count before first real closed-loop marker; late markers (telemetry before marker) recorded as observed_late_marker with disclosed offset; robocasa-N3 timeout kill has no terminal usage -> cost UNKNOWN; all 14 units have observed/observed_late E2.",
        ],
        "costs": costs,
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
    ap.add_argument("--sessions-dir", default=str(rsi_s2c_accum_sessions_dir()))
    ap.add_argument("--allow-paused", action="store_true",
                    help="仅用户裁决后使用；默认拒绝未决 paused 单元")
    ap.add_argument("--out", default=str(
        Path(rsi_s2c_accum_closeout_dir()) / "r3_verdict.json"))
    args = ap.parse_args(argv)
    verdict = make(review_dir=Path(args.review_dir),
                   lock_path=Path(args.lock), out_path=Path(args.out),
                   allow_paused=args.allow_paused,
                   sessions_dir=Path(args.sessions_dir))
    print(json.dumps({"out": args.out, "verdict": verdict["verdict"],
                      "units": len(verdict["units"])},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
