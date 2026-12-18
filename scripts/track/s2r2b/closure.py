#!/usr/bin/env python3
"""RSI-S2-R2b 终测机判：同一 25 checks 终判 + 双轴判词 POINT1_*/POINT8_* + Q34B_* 总判词（design 2026-12-18 裁决）。

机判自验（review B-05/B-06/B-11/A-05/A-13）：
- verify_lock(check_engine=False)（重算 sha 链 + judge_code sha + A/B/D 签名绑定 + signs.json 一致）并入 problems；
- 点 1 scope line 覆盖按 CHECK_TO_CRITERION 逐子判据校验；
- Q34B_PLATEAU 由 improvement_curve.json 机算 plateau_status + stop_record 齐备（stop_reason/round/evidence_file/evidence_sha256）+ blind pass；
- Q34B_ESTABLISHED 判词文本须含「在 SL-01 范围内」限定语（机判子串）；
- SL-01 继承须与 Q34 原件一致（Q34 scope_lines.json sha a7acd5eb… + quote/sha 重算）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track.s2r2b import spec as S  # noqa: E402
from scripts.track.s2r2b.eval_round import (  # noqa: E402
    _inherited_status, _scope_line_effective, evaluate, plateau_status)


def _load(p, default=None):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _sha(p):
    p = Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def blind_pass(root: Path) -> bool:
    m = _load(root / "review/blind_review_merged.json")
    if not m:
        return False
    return bool(m.get("e_pass")) and bool(m.get("pass_rates", {}).get("A", 0) >= 0.8) \
        and bool(m.get("pass_rates", {}).get("B", 0) >= 0.8) and not m.get("high_unresolved")


def _sl01_inherited_ok(root: Path, sl01: dict | None) -> tuple[bool, list[str]]:
    probs: list[str] = []
    if not sl01:
        return False, ["SL-01 missing"]
    if not _scope_line_effective(sl01):
        probs.append("SL-01 非生效（signed/APPROVE/quote_sha256 绑定不全）")
    if sl01.get("inherited_from_sha256") != S.SL01_INHERITED["inherited_from_sha256"]:
        probs.append("SL-01 inherited_from_sha256 missing/mismatch")
    q34p = Path(S.Q34_SCOPE_LINES_PATH)
    if not q34p.is_file():
        probs.append("Q34 scope_lines.json missing")
        return False, probs
    if _sha(q34p) != S.SL01_INHERITED["inherited_from_sha256"]:
        probs.append("Q34 scope_lines.json sha mismatch")
    q34 = _load(q34p, {})
    qs = next((e for e in q34.get("entries", []) if e.get("id") == "SL-01"), None)
    if not qs:
        probs.append("Q34 SL-01 missing")
    else:
        for k in ("status", "criterion", "substitution", "difference", "rationale"):
            if sl01.get(k) != qs.get(k):
                probs.append(f"SL-01 field {k} differs from Q34 original")
        qu, ou = qs.get("user_signoff") or {}, sl01.get("user_signoff") or {}
        for k in ("verdict", "by", "at_iso", "quote", "quote_sha256", "context_full"):
            if ou.get(k) != qu.get(k):
                probs.append(f"SL-01 user_signoff.{k} differs from Q34 original")
        if hashlib.sha256(str(ou.get("quote", "")).encode("utf-8")).hexdigest() != ou.get("quote_sha256"):
            probs.append("SL-01 quote_sha256 mismatch (recomputed)")
    return not probs, probs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=S.ROOT)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    root = Path(a.root)
    out_path = Path(a.out) if a.out else root / "closeout/closure_check.json"
    problems: list[str] = []

    # 0) LOCK 链自验（review B-11）
    from scripts.track.s2r2b import lock_s2r2b as LK
    lock_path = root / "prereg/S2R2B-PREREG-LOCK.json"
    if lock_path.is_file():
        for p in LK.verify_lock(lock_path, check_engine=False):
            if p == "engine_head mismatch: " or p.startswith("engine_head mismatch"):
                continue  # 终测时 HEAD 已含后续提交；judge_code sha 另行校验
            problems.append(f"LOCK_VERIFY: {p}")
    else:
        problems.append("LOCK missing")

    # 继承清单（review B-19）与 LOCK 评审记录（review A2-05）
    inh = _inherited_status(root)
    for p in inh.get("problems", []):
        problems.append(f"INHERITED: {p}")
    review_dir = root / "review"
    for name in ("lock_review_A.json", "lock_review_B.json", "lock_review_design.json"):
        rp = review_dir / name
        rd = _load(rp)
        if not rd:
            problems.append(f"REVIEW: {name} missing")
        elif lock.get("lock_sha256") and rd.get("_lock_sha256") != lock.get("lock_sha256"):
            problems.append(f"REVIEW: {name} _lock_sha256 mismatch")
        elif rd.get("verdict") not in ("APPROVE", "APPROVE_WITH_COMMENTS"):
            problems.append(f"REVIEW: {name} verdict={rd.get('verdict')}")

    ev = evaluate(root, root / "instruments")
    checks = ev["checks"]
    if not all(v for k, v in checks.items() if k.startswith("E5.")):
        problems.append("E5 报告轴 checks 未全过（closure 要求 25/25 checks 齐备；E5 不进 POINT 判词）")

    acc = _load(root / "instruments/acceptance_criteria.json", {})
    if not acc:
        problems.append("acceptance_criteria.json missing")
    lock = _load(lock_path, {})
    if Path(S.BASELINE_PATH).is_file() and _sha(S.BASELINE_PATH) != lock.get("baseline_sha256"):
        problems.append("baseline sha mismatch vs LOCK")
    if Path(S.Q34_CLOSURE_PATH).is_file() and _sha(S.Q34_CLOSURE_PATH) != S.Q34_CLOSURE_SHA_EXPECT:
        problems.append("Q34 closure sha mismatch")

    sl = _load(root / "closeout/scope_lines.json", {})
    sl_entries = sl.get("entries", [])
    sl01 = next((e for e in sl_entries if e.get("id") == "SL-01"), None)
    sl01_ok, sl_probs = _sl01_inherited_ok(root, sl01)
    problems.extend(sl_probs)
    effective_entries = [e for e in sl_entries if _scope_line_effective(e)]
    effective_criteria = {e.get("criterion") for e in effective_entries}
    sl_applies_p8 = any(str(c).startswith("8-") for c in effective_criteria)
    sl_applies_p1 = any(str(c).startswith("1-") for c in effective_criteria)

    bp = blind_pass(root)
    p1_checks = {k: v for k, v in checks.items() if k.split(".")[0] in ("E1", "E2", "E3")}
    p8_checks = {k: v for k, v in checks.items() if k.split(".")[0] == "E4"}
    p1_fail = sorted(k for k, v in p1_checks.items() if not v)
    p8_fail = sorted(k for k, v in p8_checks.items() if not v)

    # 点 1：逐 check 经 CHECK_TO_CRITERION 映射到子判据，要求每个失败 check 对应子判据有生效 scope line（review B-06）
    p1_covered_map = {k: bool(S.CHECK_TO_CRITERION.get(k) in effective_criteria) for k in p1_fail}
    p1_covered = bool(p1_fail) and all(p1_covered_map.values()) and bool(effective_criteria)
    verdict1 = "POINT1_ESTABLISHED" if (not p1_fail and bp and not sl_applies_p1) else (
        "POINT1_PARTIAL" if (p1_covered and bp) else "POINT1_NOT_ESTABLISHED")

    # 点 8：E4 全过或未过项全部由生效 scope line 覆盖（SL-01 覆盖 8-measure-physcal）
    p8_covered_map = {k: bool(S.CHECK_TO_CRITERION.get(k) in effective_criteria) for k in p8_fail}
    p8_covered = bool(effective_criteria) and all(p8_covered_map.values())
    verdict8 = "POINT8_ESTABLISHED" if (not p8_fail and bp and not sl_applies_p8) else (
        "POINT8_PARTIAL" if (p8_covered and bp) else "POINT8_NOT_ESTABLISHED")

    # 停止记录与平台期（机算，review B-05/A2-03/A2-07）
    curve = _load(root / "runs/improvement_curve.json", {})
    curve_rounds = curve.get("rounds", [])
    pstat = plateau_status(curve)
    stop = _load(root / "closeout/stop_record.json", {})
    stop_reason = stop.get("stop_reason") if isinstance(stop, dict) else None
    allowed_reasons = set(S.ITERATION_PROTOCOL["plateau_definition"]["stop_record_stop_reason_allowed"])
    if not isinstance(stop, dict) or not stop:
        problems.append("stop_record.json missing（AC-05 要求 stop_record 齐备）")
        stop_ok = False
    else:
        stop_ok = bool(stop_reason in allowed_reasons and stop.get("round") is not None
                       and stop.get("evidence_file") and stop.get("evidence_sha256"))
        if not stop_ok:
            problems.append("stop_record 字段不全或 stop_reason 非法（需 stop_reason∈%s/round/evidence_file/evidence_sha256）"
                            % sorted(allowed_reasons))
        else:
            ef = Path(stop.get("evidence_file", ""))
            if not ef.is_file() or _sha(ef) != stop.get("evidence_sha256"):
                problems.append("stop_record evidence_sha256 mismatch")
            if stop_reason == "plateau" and not pstat["plateau"]:
                problems.append("stop_record stop_reason=plateau but machine plateau_check=false")

    established_ok = (verdict1 == "POINT1_ESTABLISHED" and not p8_fail and sl01_ok and not sl_applies_p1 and bp)
    if established_ok:
        verdict_q = "Q34B_ESTABLISHED"
        verdict_text = f"Q34B_ESTABLISHED（{S.Q34B_ESTABLISHED_QUALIFIER}）"
        if stop_reason != "met":
            problems.append("Q34B_ESTABLISHED requires stop_reason=='met'")
    elif verdict1 == "POINT1_PARTIAL" and bp:
        verdict_q = "Q34B_PARTIAL"
        verdict_text = "Q34B_PARTIAL"
    elif stop_reason == "plateau" and pstat["plateau"] and bp:
        verdict_q = "Q34B_PLATEAU"
        verdict_text = "Q34B_PLATEAU"
    else:
        verdict_q = "Q34B_NOT_ESTABLISHED"
        verdict_text = "Q34B_NOT_ESTABLISHED"
    qualifier_present = S.Q34B_ESTABLISHED_QUALIFIER in verdict_text
    if verdict_q == "Q34B_ESTABLISHED" and not qualifier_present:
        problems.append("Q34B_ESTABLISHED verdict_text missing qualifier")

    # 失败类分布最终值（由 eval 给出）
    gaps = []
    if p1_fail:
        gaps.append({"axis": "point1", "failed_checks": p1_fail,
                     "criterion_coverage": p1_covered_map,
                     "note": "点 1 失败项未全部由对应子判据的生效 scope line 覆盖"})
    if p8_fail:
        gaps.append({"axis": "point8", "failed_checks": p8_fail,
                     "criterion_coverage": p8_covered_map,
                     "note": "点 8 未通过项；SL-01 生效时 Table 3 缺口归 Q35=R2"})
    if not bp:
        gaps.append({"axis": "blind_review", "note": "blind_review_pass=false 或未产出"})

    out = {
        "schema": "simpraxis.s2r2b.closure_check.v1",
        "baseline_sha256": _sha(S.BASELINE_PATH),
        "lock_sha256": lock.get("lock_sha256"),
        "scope_lines_sha256": _sha(root / "closeout/scope_lines.json"),
        "blind_review_pass": bp,
        "checks": checks,
        "checks_total": ev["checks_total"],
        "passed_checks": ev["passed_checks"],
        "e1_e4_total_checks": ev["e1_e4_total_checks"],
        "e1_e4_passed_checks": ev["e1_e4_passed_checks"],
        "failed_checks": ev["failed_checks"],
        "e_status": ev["e_status"],
        "point1_failed_checks": p1_fail,
        "point8_failed_checks": p8_fail,
        "point1_criterion_coverage": p1_covered_map,
        "point8_criterion_coverage": p8_covered_map,
        "sl01_inherited_ok": sl01_ok,
        "verdicts": {"point1": verdict1, "point8": verdict8, "q34b": verdict_q},
        "q34b_verdict_text": verdict_text,
        "qualifier_present": qualifier_present,
        "q34b_estimated_scope": S.Q34B_ESTABLISHED_QUALIFIER if verdict_q == "Q34B_ESTABLISHED" else None,
        "improvement_curve": curve_rounds,
        "plateau_check": pstat,
        "inherited_from_q34": inh,
        "review_records_required": ["review/lock_review_A.json", "review/lock_review_B.json", "review/lock_review_design.json"],
        "failure_class_counts_final": ev["failure_class_counts"],
        "failure_class_instances_final": ev["failure_class_instances"],
        "stop_record": stop,
        "problems": problems,
        "gaps": gaps,
        "note": ("判词一经确定不重跑不改阈翻案；改进曲线如实记录不挑好的报；E5 为报告轴不进判词；"
                 "SL-01 由 Q34 用户签收沿用，Q34B_ESTABLISHED 判词文本带「在 SL-01 范围内」限定语；"
                 "closure 机判自验 LOCK sha 链/judge_code/签名绑定/停表/平台期。"),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"verdicts": out["verdicts"], "verdict_text": verdict_text,
                      "passed": ev["passed_checks"], "failed": ev["failed_checks"],
                      "failed_ids": ev["failed_check_ids"], "problems": problems}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
