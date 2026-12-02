#!/usr/bin/env python3
"""R2-READINESS：按 LOCK 冻结顺序计算 go/no-go（零付费）。

读取 ``evidence/baseline/<task>/loop_result.json`` 与封存件，调用
``orchestrator.track.r2_evidence.analyze_headroom``；输出 ``closeout/r2_baseline.json``。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (rsi_r2_baseline_evidence_dir,  # noqa: E402
                                               rsi_r2_baseline_prereg_dir,
                                               rsi_r2_closeout_dir)
from orchestrator.track import r2_evidence as E  # noqa: E402
from orchestrator.track import r2_taskset as TS  # noqa: E402
from scripts.track.r2 import lock_baseline as LOCK  # noqa: E402


def _load_items() -> "list[dict]":
    items = []
    base = rsi_r2_baseline_evidence_dir()
    for p in sorted(base.glob("*/loop_result.json")):
        try:
            items.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return items


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2-READINESS go/no-go")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    ver = LOCK.verify()
    problems = list(ver["problems"])
    d_path = rsi_r2_baseline_prereg_dir() / "d_set.json"
    h_path = rsi_r2_baseline_prereg_dir() / "h_set.json"
    dset = json.loads(d_path.read_text(encoding="utf-8")) if d_path.is_file() else {}
    hset = json.loads(h_path.read_text(encoding="utf-8")) if h_path.is_file() else {}
    prechecks = rsi_r2_baseline_prereg_dir().parent.parent / "evidence/calibration/precheck"
    precheck_complete = bool(dset.get("ok")) and all(
        (prechecks / f"{tid}.json").is_file() for tid in dset.get("d_ids") or [])
    items = _load_items()
    current_sha = ver.get("rules_sha256")
    for it in items:
        if str(it.get("rules_sha256") or "") != str(current_sha or ""):
            problems.append(f"RULES_SHA_MISMATCH:{it.get('task_id')}")
    observed = {str(it.get("task_id")) for it in items}
    missing = sorted(set(dset.get("d_ids") or []) - observed)
    if missing:
        problems.append("D_SET_COVERAGE_MISSING:" + ",".join(missing))
    baseline = E.summarize_baseline(items)
    open_defects = sorted({d for it in baseline["items"]
                           for d in it.get("instrument_defects") or []})
    out = E.analyze_headroom(d_ids=dset.get("d_ids") or [], h_set=hset,
                             baseline=baseline, precheck_complete=precheck_complete,
                             open_instrument_defects=open_defects)
    if problems:
        out["verdict"] = "BLOCKED"
        out["blockers"] = out.get("blockers", []) + problems
        out["primary_metric"] = None
    out["lock"] = {"ok": ver["ok"], "problems": ver["problems"],
                   "rules_sha256": ver.get("rules_sha256")}
    out["baseline"] = {k: v for k, v in baseline.items() if k != "items"}
    out["items"] = baseline["items"]
    out["d_ids"] = dset.get("d_ids") or []
    out["h_set"] = {"sealed": bool(hset.get("sealed")),
                    "count": hset.get("count"),
                    "sha256": TS.h_set_sha256(hset) if hset else None}
    path = Path(args.out) if args.out else (rsi_r2_closeout_dir() / "r2_baseline.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    print(json.dumps({k: out.get(k) for k in ("verdict", "primary_metric", "blockers")}
                     | {"first_pass_rate": baseline.get("first_pass_rate"),
                        "accepted": baseline.get("accepted_count"),
                        "n": baseline.get("n_valid"),
                        "path": str(path)}, ensure_ascii=False, indent=2))
    return 0 if out["verdict"] != "BLOCKED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
