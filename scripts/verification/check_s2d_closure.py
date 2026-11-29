#!/usr/bin/env python3
"""S2d 结案机判：复算 R1-DESIGN（基线完成+双审）与 go/no-go 分支；检不动点，出 problems/gaps。

用法：python scripts/verification/check_s2d_closure.py [--report PATH]
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from orchestrator.common.fsutil import atomic_write_text, ensure_private_dir

EV = Path("/mnt/artifacts/simpraxis/rsi_s2d/evidence")
B_IDS = ("B_c_damp_v0", "B_c_damp_drop", "B_c_v0_drop",
         "B_d_freq_damping", "B_d_freq_spring", "B_d_damping_spring")


def _load(p: Path):
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, ValueError):
        return None


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


def recompute_r1_design():
    rev = _load(EV / "review" / "baseline_dual.json") or {}
    completed, dual_pass, first_pass = [], [], []
    for bid in B_IDS:
        r = _load(EV / "baseline" / "trial" / bid / "study_report.json") or {}
        if r.get("status") == "DESIGN_READY" and r.get("code") == "APPROVED":
            completed.append(bid)
            if rev.get("verdicts", {}).get(bid) == "PASS":
                dual_pass.append(bid)
            if r.get("repairs") == 0:
                first_pass.append(bid)
    est = len(completed) >= 4 and len(dual_pass) >= 4
    return {"n_briefs": len(B_IDS), "completed": completed, "dual_pass": dual_pass,
            "first_pass_gate": first_pass,
            "threshold": "≥4 完成且双审 PASS ⇒ ESTABLISHED",
            "r1_design": "ESTABLISHED" if est else "NOT_ESTABLISHED"}


def go_no_go(rd: dict) -> dict:
    bpass = len(rd["dual_pass"]); fp = len(rd["first_pass_gate"]); n = rd["n_briefs"]
    if bpass < n:
        return {"branch": "有余量·主指标=通过数",
                "raw": {"dual_pass": bpass, "first_pass": fp, "n": n}}
    if fp < n:
        return {"branch": "主指标=设计一次过", "raw": {"dual_pass": bpass, "first_pass": fp, "n": n}}
    # 三项都满：成本维度（会话数）由 run_baseline 报告另判；此处标「需看成本」
    return {"branch": "通过/一次过皆满 → 需判成本（每完成研究会话数）；若成本无余量则不开 R2",
            "raw": {"dual_pass": bpass, "first_pass": fp, "n": n}}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--finalize", action="store_true", help="写 R1-DESIGN 封存件 + go/no-go 判件")
    args = ap.parse_args()
    rd = recompute_r1_design()
    gng = go_no_go(rd)
    co = ensure_private_dir(EV / "closeout")
    if args.finalize:
        atomic_write_text(co / "r1_design_s2d.json", json.dumps(
            {"schema": "simpraxis.s2d.r1_design.v1", **rd}, ensure_ascii=False, indent=2, default=str))
        atomic_write_text(co / "go_no_go_s2d.json", json.dumps(
            {"schema": "simpraxis.s2d.go_no_go.v1", **gng}, ensure_ascii=False, indent=2, default=str))
    changes = _load(co / "r1_design_s2d.json")
    problems, gaps = [], []
    if changes:
        if changes.get("r1_design") != rd["r1_design"]:
            problems.append(f"R1-DESIGN 判件 {changes.get('r1_design')!r} != 复算 {rd['r1_design']!r}")
    else:
        # 评审 R2：判件缺失不得静默 pass（与 R2 脚本口径一致）——缺失即 problem、rc=1。
        problems.append("R1-DESIGN 判件缺（closeout/r1_design_s2d.json 不存在；跑 --finalize 生成）")
    gg = _load(co / "go_no_go_s2d.json")
    if gg and gg.get("branch") != gng["branch"]:
        problems.append("go/no-go 判件分支 != 复算")
    fixed = {n: _sha(co / n) for n in ("r1_design_s2d.json", "go_no_go_s2d.json")}
    doc = {"schema": "simpraxis.s2d.closure_judge.v1", "r1_design_recompute": rd,
           "go_no_go": gng, "fixed_points": fixed, "problems": problems, "gaps": gaps,
           "pass": not problems}
    out = args.report or (co / "closure_judge_s2d.json")
    atomic_write_text(out, json.dumps(doc, ensure_ascii=False, indent=2, default=str))
    print(f"R1-DESIGN 复算: {rd['r1_design']} (完成 {len(rd['completed'])}/6, 双审 {len(rd['dual_pass'])}, "
          f"一次过门 {len(rd['first_pass_gate'])})")
    print(f"go/no-go: {gng['branch']}")
    print(f"problems={len(problems)} gaps={len(gaps)} pass={not problems}  报告 {out}")
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
