#!/usr/bin/env python3
"""R2 结案机判：重读证据复算基线/go-no-go/候选/配对/预算/收尾（零付费）。

用法：python scripts/verification/check_r2_closure.py [--report out.json]
退出码：0 = 无 problems（gaps 不计）；2 = 有 problems。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_r2_baseline_evidence_dir, rsi_r2_baseline_prereg_dir, rsi_r2_closeout_dir,
    rsi_r2_evidence_root)
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_R2,  # noqa: E402
                                               RSI_R2_HARD_CAP, QuotaLedger)
from orchestrator.track import r2_evidence as E  # noqa: E402
from orchestrator.track import r2_taskset as TS  # noqa: E402
from scripts.track.r2 import lock_baseline as LOCK  # noqa: E402


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _ledger_rows() -> "list[dict]":
    p = rsi_r2_baseline_prereg_dir().parent.parent / "quota" / "ledger.jsonl"
    rows = []
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def check() -> dict:
    problems: "list[str]" = []
    gaps: "list[str]" = []
    try:
        ver = LOCK.verify()
    except (OSError, ValueError):
        ver = {"ok": False, "problems": ["LOCK_MISSING"], "rules_sha256": None}
    if not ver["ok"]:
        problems.extend(f"LOCK:{p}" for p in ver["problems"])
    dset = _load(rsi_r2_baseline_prereg_dir() / "d_set.json") or {}
    hset = _load(rsi_r2_baseline_prereg_dir() / "h_set.json") or {}
    if not dset.get("ok"):
        problems.append("D_SET_NOT_OK")
    if not hset.get("sealed") or hset.get("problems"):
        problems.append("H_SET_NOT_SEALED")
    items = []
    for p in sorted(rsi_r2_baseline_evidence_dir().glob("*/loop_result.json")):
        doc = _load(p)
        if doc:
            items.append(doc)
    baseline = E.summarize_baseline(items)
    # R2 入口：宿主验收 + 独立复跑 + 双审 PASS 同时成立；review FAIL 是基线有效性缺口
    for r in baseline["items"]:
        if r.get("review") and r["review"] != "PASS":
            problems.append(f"REVIEW_NOT_PASS:{r.get('task_id')}:{r.get('review')}")
    if baseline["problems"]:
        problems.extend(f"BASELINE:{p}" for p in baseline["problems"][:20])
    closeout = _load(rsi_r2_closeout_dir() / "r2_baseline_rev11.json") or \
        _load(rsi_r2_closeout_dir() / "r2_baseline_clean.json") or \
        _load(rsi_r2_closeout_dir() / "r2_baseline.json") or {}
    if not closeout:
        gaps.append("R2_BASELINE_NOT_ANALYZED")
    else:
        if closeout.get("first_pass_rate") is not None and \
                abs(float(closeout["first_pass_rate"]) - baseline["first_pass_rate"]) > 1e-9:
            problems.append("BASELINE_FIRST_PASS_RATE_CHANGED")
        accepted = closeout.get("accepted")
        if accepted is None:
            accepted = (closeout.get("baseline") or {}).get("accepted_count")
        if accepted is None or int(accepted) != baseline["accepted_count"]:
            problems.append("BASELINE_ACCEPTED_CHANGED")
    if baseline["n_valid"] != len(dset.get("d_ids") or []):
        gaps.append(f"BASELINE_COVERAGE={baseline['n_valid']}/{len(dset.get('d_ids') or [])}")
    rows = _ledger_rows()
    calls = [r for r in rows if r.get("event") in (None, "call")]
    if len(calls) > RSI_R2_HARD_CAP:
        problems.append(f"LEDGER_CALLS>{RSI_R2_HARD_CAP}")
    # 残留容器/网络（只查本战役命名）
    ps = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"],
                        capture_output=True, text=True).stdout.split()
    residue = [n for n in ps if n.startswith("simpraxis-r2")]
    if residue:
        problems.append("CONTAINER_RESIDUE:" + ",".join(residue))
    nets = subprocess.run(["docker", "network", "ls", "--format", "{{.Name}}"],
                          capture_output=True, text=True).stdout.split()
    if "simpraxis-t12-int" in nets:
        gaps.append("INTERNAL_NETWORK_PRESENT (runner 会复用；收尾须删除)")
    # 候选/配对轴（存在才检查）
    select = _load(rsi_r2_evidence_root() / "select" / "select.json") or {}
    if closeout.get("verdict") in ("HEADROOM_AVAILABLE",):
        if not select:
            gaps.append("CANDIDATE_AXIS_NOT_RUN")
        else:
            if select.get("p") is None:
                problems.append("SELECT_NO_P_VALUE")
            ev = Path(select.get("evidence_path", ""))
            if not ev.is_relative_to(rsi_r2_evidence_root().resolve(strict=False)) \
                    if str(ev) else True:
                problems.append("SELECT_EVIDENCE_OUTSIDE_R2_ROOT")
    r2 = _load(rsi_r2_closeout_dir() / "r2.json") or {}
    return {"schema": "simpraxis.rsi_r2.closure_check.v1",
            "ledger_phase": LEDGER_RSI_R2, "problems": problems, "gaps": gaps,
            "baseline": {k: v for k, v in baseline.items() if k != "items"},
            "d_ids": dset.get("d_ids"), "h_set_sha256": TS.h_set_sha256(hset) if hset else None,
            "r2_verdict": r2.get("verdict"),
            "lock": {"ok": ver["ok"], "rules_sha256": ver.get("rules_sha256")}}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)
    rep = check()
    text = json.dumps(rep, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if not rep["problems"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
