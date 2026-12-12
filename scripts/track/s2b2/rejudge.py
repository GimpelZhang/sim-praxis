#!/usr/bin/env python3
"""S2-B2 升档轮：从**已存响应**重判 goal_achieved（I2 判据修正后，零重跑）。

I2：judge 原先只认标量，actor 报富结构 measurement（value/median/mean）→ 假负。
`_check` 已加 `_scalarize`。本工具把每题的 Q-REPORT/Q-EXEC response.json 重建为
`reported`（与 run_calibration 一致），重跑 goal_achieved，给出修正后读数。
"""
from __future__ import annotations

import glob
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_s2b2_calibration_evidence_dir  # noqa: E402
from scripts.track.s2b2 import upgrade_specs as UG  # noqa: E402


def _newest(pattern: str) -> "str | None":
    files = glob.glob(pattern, recursive=True)
    files = [f for f in files if os.path.isfile(f)]
    return max(files, key=os.path.getmtime) if files else None


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if not str(k).startswith("_")}


def _reported(qid: str, runs_root: Path) -> "tuple[dict, dict]":
    qroot = runs_root / qid
    reported: dict = {}
    rep_f = _newest(str(qroot / "q-report" / "**" / "response.json"))
    rep = {}
    if rep_f:
        rep = json.load(open(rep_f, encoding="utf-8"))
        m = rep.get("measurements")
        if isinstance(m, dict):
            reported.update(_clean(m))
            gm = m.get("goal_metrics")
            if isinstance(gm, dict):
                for kk, vv in _clean(gm).items():
                    reported.setdefault(kk, vv)
    # Q-EXEC runs
    for exe_f in sorted(glob.glob(str(qroot / "q-exec" / "**" / "response.json"), recursive=True),
                        key=os.path.getmtime):
        try:
            exe = json.load(open(exe_f, encoding="utf-8"))
        except Exception:
            continue
        for run in (exe.get("runs") or []):
            mm = run.get("measurements")
            if isinstance(mm, dict):
                for k, v in _clean(mm).items():
                    reported.setdefault(k, v)
    if qid == "Q11":
        acc, n = UG.score_q11_claims(rep.get("claims"))
        reported["rubric_direction_accuracy"] = acc
        reported["_q11_host_scored"] = True
        reported["_q11_n_scored"] = n
    return reported, rep


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="升档轮从已存响应重判")
    ap.add_argument("--runs-root", type=Path,
                    default=rsi_s2b2_calibration_evidence_dir() / "runs")
    ap.add_argument("--qids", default="Q10,Q1,Q7,Q9,Q3,Q11")
    ap.add_argument("--report", type=Path, default=None)
    args = ap.parse_args(argv)
    out = []
    for qid in [q.strip() for q in args.qids.split(",") if q.strip()]:
        if qid not in UG.UPGRADE_SPECS:
            continue
        reported, _rep = _reported(qid, args.runs_root)
        ok, problems, detail = UG.goal_achieved(qid, reported)
        out.append({"qid": qid, "goal_achieved": ok, "problems": problems,
                    "detail": {k: (detail[k] if not isinstance(detail[k], dict)
                                   else "<dict>") for k in detail}})
        print(f"[{qid}] goal_achieved={ok}  " +
              ("OK" if ok else f"problems={problems[:4]}"))
    doc = {"schema": "simpraxis.rsi_s2b2.rejudge.v1", "results": out}
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        print("wrote", args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
