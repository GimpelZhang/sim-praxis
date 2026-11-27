#!/usr/bin/env python3
"""S2c 结案机判：重读证据复算两判词（V_HEADROOM / R1-DESIGN），比对判件，检不动点，出 problems/gaps。

用法：python scripts/verification/check_s2c_closure.py [--report PATH]
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

EV = Path("/mnt/artifacts/simpraxis/rsi_s2c/evidence")
POOL_P = ("strong_C", "strong_D", "zero_D2", "zero_D3", "near_delta_C", "nc_trap_C")


def _load(p: Path):
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, ValueError):
        return None


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def recompute_v_headroom():
    camp = _load(EV / "pool_p" / "campaign_summary.json") or {}
    rev = _load(EV / "review" / "pool_p_dual_review.json") or {}
    inst = camp.get("instances", {})
    done = [k for k in POOL_P if (inst.get(k) or {}).get("status") == "done"]
    passes = [k for k in POOL_P if (rev.get("merged", {}).get(k) or {}).get("verdict") == "PASS"]
    n, nd, np_ = len(POOL_P), len(done), len(passes)
    if nd == n and np_ == n:
        verdict, pos = "CEILING_NO_HEADROOM", "天花板（全过）"
    elif nd == 0:
        verdict, pos = "FLOOR", "地板（全败）"
    else:
        verdict, pos = "HAS_HEADROOM", "有余量"
    return {"n_instances": n, "n_done": nd, "n_pass": np_, "verdict": verdict, "position": pos}


def recompute_r1_design():
    rev = _load(EV / "review" / "pool_q_dual_review.json") or {}
    completed, dual_pass = [], []
    for d in (EV / "pool_q" / "trial").glob("*/study_report.json"):
        r = _load(d) or {}
        bid = d.parent.name
        if r.get("status") == "DESIGN_READY" and r.get("code") == "APPROVED":
            completed.append(bid)
            if (rev.get("verdicts", {}).get(bid) == "PASS"):
                dual_pass.append(bid)
    est = len(completed) >= 4 and len(dual_pass) >= 4
    return {"n_completed": len(completed), "n_dual_pass": len(dual_pass),
            "completed": sorted(completed), "dual_pass": sorted(dual_pass),
            "threshold": "≥4 完成且双审 PASS ⇒ ESTABLISHED",
            "verdict": "ESTABLISHED" if est else "NOT_ESTABLISHED"}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", type=Path, default=None)
    args = ap.parse_args()
    problems, gaps = [], []
    vh_file = EV / "closeout" / "v_headroom.json"
    rd_file = EV / "closeout" / "r1_design.json"
    vh_recomp = recompute_v_headroom()
    rd_recomp = recompute_r1_design()
    vh_doc = _load(vh_file) or {}
    rd_doc = _load(rd_file) or {}
    # 判件 vs 复算
    vs = "CEILING_NO_HEADROOM" if vh_doc.get("v_headroom") == "CEILING_NO_HEADROOM" else vh_doc.get("v_headroom")
    if vs != vh_recomp["verdict"]:
        problems.append(f"V_HEADROOM 判件 {vh_doc.get('v_headroom')!r} != 复算 {vh_recomp['verdict']!r}")
    if rd_doc.get("verdict") != rd_recomp["verdict"]:
        problems.append(f"R1-DESIGN 判件 {rd_doc.get('verdict')!r} != 复算 {rd_recomp['verdict']!r}")
    # 不动点：判件存在且可复算
    fixed = {}
    for name, p in (("v_headroom", vh_file), ("r1_design", rd_file)):
        fixed[name] = {"exists": p.exists(), "sha256": _sha(p) if p.exists() else None}
    # gaps：收尾缺口（沿 S2d Plan §1）
    if not (EV / "closeout" / "signs").exists():
        gaps.append("S2c 三签缺（closeout/signs 无）——阶段0.2 补")
    if not Path("scripts/verification/check_s2c_closure.py").exists():
        gaps.append("(本条即本机判自身)")
    doc = {"schema": "simpraxis.s2c.closure_judge.v1",
           "v_headroom_recompute": vh_recomp, "r1_design_recompute": rd_recomp,
           "verdicts_file": {"v_headroom": vh_doc.get("v_headroom"), "r1_design": rd_doc.get("verdict")},
           "fixed_points": fixed, "problems": problems, "gaps": gaps,
           "pass": not problems}
    out = args.report or (EV / "closeout" / "closure_judge.json")
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2, default=str))
    print(f"V_HEADROOM 复算: {vh_recomp['verdict']} ({vh_recomp['n_done']}/{vh_recomp['n_instances']} done, {vh_recomp['n_pass']} pass)")
    print(f"R1-DESIGN 复算: {rd_recomp['verdict']} ({rd_recomp['n_completed']} completed, {rd_recomp['n_dual_pass']} dual-pass)")
    print(f"problems={len(problems)} gaps={len(gaps)} pass={not problems}")
    if problems: print("PROBLEMS:", problems)
    print(f"报告: {out}")
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
