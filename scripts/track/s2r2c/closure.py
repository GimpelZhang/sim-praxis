#!/usr/bin/env python3
"""RSI-S2-R2c 终测机判：同一 25 checks 终判 + 双轴 POINT1_*/POINT8_* + Q34C_* 总判词（rev2）。

口径（design 2026-12-18 裁决 1/2/5；rev2 修复 review A-03/A-04/A-05/A-07/A-12/B-05/B-06/B-08）：
- verify_lock(check_engine=False)（sha 链 + judge_code + A/B/D 签名绑定）并入 problems；
- 诊断报告必答 §0.2 三问 + conclusion ∈ {repairable, fundamental, mechanism_defect} + q1 一致 +
  非空证据件 sha 复核；
- scope line 仅允许用户冻结清单（USER_FROZEN_SCOPE_LINES => SL-01）生效；非冻结/自签 scope line
  拒绝并记 problem（不得自行降格）；SL-01 与 Q34b 原件逐字段一致 + quote_sha256 重算；
- 盲评由 raw A/B 12 项与 merged 裁决重算（pass_rate>=0.8 两通道、HIGH 未决为空）；
- improvement_curve 逐轮 evaluation/sha/数值重算/newly_passed/失败类上限；stop_record 绑定曲线末轮
  与证据；stop_reason=met 须 point1 与 point8 检查全过；
- Q34C_ESTABLISHED = 点1 ESTABLISHED + E4 全过 + SL-01 生效 + blind pass + stop_reason='met' +
  「在 SL-01 范围内」限定语；FC-03 不是判词门槛；
- INSTRUMENT_DEFECT / INVALID_CONTAMINATED 由 closeout/instrument_status.json 机判触发（最高优先）；
- Q34C_DIAGNOSED_FUNDAMENTAL = conclusion=='fundamental' 且 stop_reason='diagnosed_fundamental'；
- 阶段 2 收尾件 cost_report/recursive_axis 须为 Q34c schema+campaign（不许 Q34b 继承件静默通过）。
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

from scripts.track.s2r2c import spec as S  # noqa: E402
from scripts.track.s2r2c.eval_round import (  # noqa: E402
    _inherited_status, _scope_line_effective, evaluate, plateau_status)


def _load(p, default=None):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _sha(p):
    p = Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def _blind_item_ids(root: Path) -> list[str]:
    cl = _load(root / "instruments/blind_review_checklist.json", {}) or {}
    items = cl.get("items")
    if not isinstance(items, list):
        return []
    out = []
    for it in items:
        if isinstance(it, dict) and isinstance(it.get("id"), str):
            out.append(it["id"])
    return out


def blind_pass(root: Path) -> bool:
    """由 raw blind_review_A/B 与 merged 逐项重算盲评闸门（不信任自报布尔）。"""
    root = Path(root)
    item_ids = _blind_item_ids(root)
    if len(item_ids) != 12:
        return False
    A = _load(root / "review/blind_review_A.json")
    B = _load(root / "review/blind_review_B.json")
    merged = _load(root / "review/blind_review_merged.json")
    if not (isinstance(A, dict) and isinstance(B, dict) and isinstance(merged, dict)):
        return False

    def _valid_items(it):
        return (isinstance(it, dict) and set(it) == set(item_ids)
                and all(isinstance(v, int) and not isinstance(v, bool) and v in (0, 1) for v in it.values()))

    rawA, rawB = A.get("items"), B.get("items")
    if not (_valid_items(rawA) and _valid_items(rawB)):
        return False
    if A.get("channel") not in (None, "A") or B.get("channel") not in (None, "B"):
        return False
    if merged.get("raw_items") != {"A": rawA, "B": rawB}:
        return False
    mitems = merged.get("items") or {}
    if not (isinstance(mitems, dict) and set(mitems) == {"A", "B"}
            and _valid_items(mitems["A"]) and _valid_items(mitems["B"])):
        return False
    for k in item_ids:
        if mitems["A"][k] != mitems["B"][k]:
            return False
    disagreements = {}
    for d in merged.get("disagreements") or []:
        if not isinstance(d, dict) or not isinstance(d.get("item"), str):
            return False
        if d["item"] in disagreements:
            return False
        disagreements[d["item"]] = d
    actual_dis = {k for k in item_ids if rawA[k] != rawB[k]}
    if set(disagreements) != actual_dis:
        return False
    for k, d in disagreements.items():
        if d.get("A") != rawA[k] or d.get("B") != rawB[k]:
            return False
        adj = d.get("adjudicated")
        if adj not in (0, 1) or isinstance(adj, bool):
            return False
        if mitems["A"][k] != adj or mitems["B"][k] != adj:
            return False
    for k in item_ids:
        if k not in actual_dis and mitems["A"][k] != rawA[k]:
            return False
    rates = {ch: sum(mitems[ch][k] for k in item_ids) / len(item_ids) for ch in ("A", "B")}
    if any(v < 0.8 for v in rates.values()):
        return False
    if merged.get("high_unresolved"):
        return False
    pr = merged.get("pass_rates") or {}
    try:
        if abs(float(pr.get("A", -1)) - rates["A"]) > 1e-6 or abs(float(pr.get("B", -1)) - rates["B"]) > 1e-6:
            return False
    except Exception:  # noqa: BLE001
        return False
    if merged.get("e_pass") is not True:
        return False
    return True


def _sl01_inherited_ok(root: Path, sl01: dict | None) -> tuple[bool, list[str]]:
    probs: list[str] = []
    if not sl01:
        return False, ["SL-01 missing"]
    if not _scope_line_effective(sl01):
        probs.append("SL-01 非生效（signed/APPROVE/quote_sha256 绑定不全）")
    q34bp = Path(S.Q34B_SCOPE_LINES_PATH)
    if not q34bp.is_file():
        probs.append("Q34b scope_lines.json missing")
        return False, probs
    if _sha(q34bp) != S.Q34B_SCOPE_LINES_SHA_EXPECT:
        probs.append("Q34b scope_lines.json sha mismatch")
    q34b = _load(q34bp, {})
    qb = next((e for e in q34b.get("entries", []) if e.get("id") == "SL-01"), None)
    if not qb:
        probs.append("Q34b SL-01 missing")
    else:
        for k in ("status", "criterion", "substitution", "difference", "rationale",
                  "inherited_from", "inherited_from_sha256", "baseline_ref", "id"):
            if sl01.get(k) != qb.get(k):
                probs.append(f"SL-01 field {k} differs from Q34b original")
        qu, ou = qb.get("user_signoff") or {}, sl01.get("user_signoff") or {}
        for k in ("verdict", "by", "at_iso", "quote", "quote_sha256", "context_full"):
            if ou.get(k) != qu.get(k):
                probs.append(f"SL-01 user_signoff.{k} differs from Q34b original")
        if hashlib.sha256(str(ou.get("quote", "")).encode("utf-8")).hexdigest() != ou.get("quote_sha256"):
            probs.append("SL-01 quote_sha256 mismatch (recomputed)")
        if ou.get("quote_sha256") != S.USER_FROZEN_SCOPE_LINES["SL-01"]["quote_sha256"]:
            probs.append("SL-01 quote_sha256 differs from frozen user-signed quote")
        if qb.get("inherited_from_sha256") != S.USER_FROZEN_SCOPE_LINES["SL-01"]["inherited_from_sha256"]:
            probs.append("Q34b SL-01 inherited_from_sha256 != frozen Q34 scope_lines sha")
    if Path(S.Q34_SCOPE_LINES_PATH).is_file() and _sha(S.Q34_SCOPE_LINES_PATH) != S.Q34_SCOPE_LINES_SHA_EXPECT:
        probs.append("Q34 scope_lines.json sha mismatch")
    return not probs, probs


def _diagnosis_problems(root: Path) -> tuple[bool, str | None, list[str]]:
    probs: list[str] = []
    diag = _load(root / "instruments/diagnosis_report.json")
    if not diag:
        return False, None, ["diagnosis_report.json missing"]
    if diag.get("schema") != S.SCHEMA_DIAGNOSIS:
        probs.append(f"diagnosis_report schema={diag.get('schema')}")
    questions = diag.get("questions") or {}
    answers = {}
    for q in S.DIAGNOSIS_QUESTIONS:
        qa = questions.get(q) or {}
        ans = qa.get("answer")
        answers[q] = ans
        if not (str(ans or "").strip() if not isinstance(ans, list) else ans):
            probs.append(f"diagnosis question unanswered: {q}")
        if not str(qa.get("summary") or "").strip():
            probs.append(f"diagnosis question summary missing: {q}")
    if answers.get("q1_repairable_or_fundamental") not in S.DIAGNOSIS_CONCLUSIONS:
        probs.append(f"diagnosis q1 answer invalid: {answers.get('q1_repairable_or_fundamental')!r}")
    if answers.get("q2_proposals_exhausted_or_fixes_ineffective") not in ("proposals_exhausted", "fixes_ineffective"):
        probs.append(f"diagnosis q2 answer invalid: {answers.get('q2_proposals_exhausted_or_fixes_ineffective')!r}")
    concl = diag.get("conclusion")
    if concl not in S.DIAGNOSIS_CONCLUSIONS:
        probs.append(f"diagnosis conclusion invalid: {concl}")
    elif answers.get("q1_repairable_or_fundamental") != concl:
        probs.append("diagnosis conclusion != q1 answer")
    ev = diag.get("evidence_files")
    if not isinstance(ev, dict) or not ev:
        probs.append("diagnosis evidence_files empty")
    else:
        for rel, meta in ev.items():
            if not isinstance(meta, dict):
                probs.append(f"diagnosis evidence entry invalid: {rel}")
                continue
            p = Path(meta.get("path", ""))
            if not p.is_file():
                probs.append(f"diagnosis evidence missing: {rel}")
            elif not meta.get("sha256") or _sha(p) != meta.get("sha256"):
                probs.append(f"diagnosis evidence sha mismatch: {rel}")
    return not probs, concl, probs


def _curve_problems(root: Path, curve: dict) -> tuple[list[str], list[dict]]:
    probs: list[str] = []
    if not (root / "runs/improvement_curve.json").is_file():
        return ["improvement_curve.json missing"], []
    if not isinstance(curve, dict) or curve.get("schema") != S.SCHEMA_CURVE:
        probs.append(f"improvement_curve schema={curve.get('schema') if isinstance(curve, dict) else None}")
    rounds = curve.get("rounds") if isinstance(curve, dict) else None
    if not isinstance(rounds, list) or not rounds:
        return probs + ["improvement_curve rounds empty"], []
    nums = [r.get("round") for r in rounds if isinstance(r, dict)]
    if len(nums) != len(rounds) or any(not isinstance(n, int) or isinstance(n, bool) for n in nums):
        return probs + ["improvement_curve round numbers invalid"], []
    if nums != sorted(nums) or len(set(nums)) != len(nums) or nums[0] != 0:
        probs.append(f"improvement_curve rounds must start at 0 and strictly increase: {nums}")
    req = S.ITERATION_PROTOCOL["improvement_curve_fields"]
    valid_fc = {c["id"] for c in S.FAILURE_CLASSES}
    max_fc = S.ITERATION_PROTOCOL["per_round_failure_classes_max"]
    prev_checks = None
    for r in rounds:
        rn = r.get("round")
        for k in req:
            if k not in r:
                probs.append(f"curve round {rn} missing field {k}")
        evf_path = Path(str(r.get("evidence_file") or ""))
        if not evf_path.is_file():
            probs.append(f"curve round {rn} evidence_file missing")
            prev_checks = None
            continue
        if _sha(evf_path) != r.get("evidence_file_sha256"):
            probs.append(f"curve round {rn} evidence_file_sha256 mismatch")
        ev = _load(evf_path, {})
        if ev.get("schema") != S.SCHEMA_ROUND_EVAL:
            probs.append(f"curve round {rn} evaluation schema={ev.get('schema')}")
        if ev.get("round") != rn:
            probs.append(f"curve round {rn} evaluation round={ev.get('round')}")
        checks = ev.get("checks") or {}
        if not isinstance(checks, dict) or not checks:
            probs.append(f"curve round {rn} evaluation checks missing")
            prev_checks = None
            continue
        failed_ids = sorted(k for k, v in checks.items() if not v)
        passed = sum(1 for v in checks.values() if v)
        e1e4 = {k: v for k, v in checks.items() if k.split(".")[0] in ("E1", "E2", "E3", "E4")}
        e1e4_passed = sum(1 for v in e1e4.values() if v)
        exp = {"passed_checks": passed, "failed_checks": len(failed_ids),
               "failed_check_ids": failed_ids, "e1_e4_passed_checks": e1e4_passed}
        for k, v in exp.items():
            if r.get(k) != v:
                probs.append(f"curve round {rn} {k}={r.get(k)!r} != evaluation recompute {v!r}")
        if ev.get("failure_class_instances") != r.get("failure_class_instances"):
            probs.append(f"curve round {rn} failure_class_instances mismatch evaluation")
        if ev.get("failure_class_counts") != r.get("failure_class_counts"):
            probs.append(f"curve round {rn} failure_class_counts mismatch evaluation")
        fct = r.get("failure_classes_targeted") or []
        if not isinstance(fct, list) or len(fct) > max_fc or any(x not in valid_fc for x in fct):
            probs.append(f"curve round {rn} failure_classes_targeted invalid (max {max_fc}): {fct}")
        if prev_checks is None:
            if rn == 0 and r.get("newly_passed_checks") not in ([], None):
                probs.append("curve round 0 newly_passed_checks must be empty")
            newly = sorted(k for k, v in checks.items() if v)
        else:
            newly = sorted(k for k, v in checks.items() if v and not prev_checks.get(k, False))
            if sorted(r.get("newly_passed_checks") or []) != newly:
                probs.append(f"curve round {rn} newly_passed_checks mismatch recompute")
        prev_checks = checks
    return probs, rounds


def _closeout_artifact_problems(root: Path) -> list[str]:
    probs: list[str] = []
    cr = _load(root / S.COST_REPORT_REL)
    if not cr:
        probs.append("cost_report.json missing")
    else:
        if cr.get("schema") != S.COST_REPORT_SCHEMA:
            probs.append(f"cost_report schema={cr.get('schema')} (need {S.COST_REPORT_SCHEMA})")
        if cr.get("campaign") != S.CAMPAIGN_ID:
            probs.append(f"cost_report campaign={cr.get('campaign')} (need {S.CAMPAIGN_ID})")
        stages = cr.get("stages")
        if not (isinstance(stages, list) and len(stages) >= 5
                and all(isinstance(s, dict) and all(k in s for k in ("tool_calls", "wallclock_s", "gpu_seconds", "usd"))
                        for s in stages)):
            probs.append("cost_report stages incomplete (>=5 with tool_calls/wallclock_s/gpu_seconds/usd)")
    ra = _load(root / S.RECURSIVE_AXIS_REL)
    if not ra:
        probs.append("recursive_axis.json missing")
    else:
        if ra.get("schema") != S.RECURSIVE_AXIS_SCHEMA:
            probs.append(f"recursive_axis schema={ra.get('schema')} (need {S.RECURSIVE_AXIS_SCHEMA})")
        if ra.get("campaign") != S.CAMPAIGN_ID:
            probs.append(f"recursive_axis campaign={ra.get('campaign')} (need {S.CAMPAIGN_ID})")
        if not ra.get("cost_curve") or not ra.get("playbook_increment"):
            probs.append("recursive_axis missing cost_curve/playbook_increment")
        if "diagnosis_conclusion" not in ra:
            probs.append("recursive_axis missing diagnosis_conclusion (AC-11)")
    return probs


def _instrument_status_problems(root: Path) -> tuple[dict, list[str]]:
    status = {"instrument_defect": False, "invalid_contaminated": False}
    probs: list[str] = []
    doc = _load(root / S.INSTRUMENT_STATUS_REL)
    if doc is None:
        return status, probs
    if not isinstance(doc, dict) or doc.get("schema") != S.INSTRUMENT_STATUS_SCHEMA:
        probs.append("instrument_status.json schema invalid")
        return status, probs
    for k in ("instrument_defect", "invalid_contaminated"):
        v = doc.get(k, False)
        if not isinstance(v, bool):
            probs.append(f"instrument_status.{k} must be bool")
            continue
        status[k] = v
    if status["instrument_defect"] or status["invalid_contaminated"]:
        files = doc.get("evidence_files")
        if not isinstance(files, list) or not files:
            probs.append("instrument_status flagged true but evidence_files empty")
        else:
            for f in files:
                if not isinstance(f, dict) or not f.get("path") or not f.get("sha256"):
                    probs.append("instrument_status evidence_files entry invalid")
                    continue
                fp = Path(f["path"])
                if not fp.is_file() or _sha(fp) != f["sha256"]:
                    probs.append(f"instrument_status evidence missing/sha mismatch: {f.get('path')}")
    return status, probs


def compute_verdicts(*, p1_fail, p8_fail, p1_coverage_map, p8_coverage_map,
                     effective_criteria, sl_applies_p1, sl_applies_p8, sl01_ok,
                     bp, stop_reason, diag_concl, instrument_status) -> dict:
    """纯函数判词机算（便于单测正/负控；closure.main 调用）。"""
    p1_all_cov = all(p1_coverage_map.get(k, False) for k in p1_fail)
    p1_partial_ok = bool(bp) and bool(effective_criteria) and (
        (not p1_fail and sl_applies_p1) or (bool(p1_fail) and p1_all_cov))
    if not p1_fail and bp and not sl_applies_p1:
        verdict1 = "POINT1_ESTABLISHED"
    elif p1_partial_ok:
        verdict1 = "POINT1_PARTIAL"
    else:
        verdict1 = "POINT1_NOT_ESTABLISHED"
    p8_all_cov = all(p8_coverage_map.get(k, False) for k in p8_fail)
    p8_partial_ok = bool(bp) and bool(effective_criteria) and (
        (not p8_fail and sl_applies_p8) or (bool(p8_fail) and p8_all_cov))
    if not p8_fail and bp and not sl_applies_p8:
        verdict8 = "POINT8_ESTABLISHED"
    elif p8_partial_ok:
        verdict8 = "POINT8_PARTIAL"
    else:
        verdict8 = "POINT8_NOT_ESTABLISHED"
    established_ok = (verdict1 == "POINT1_ESTABLISHED" and not p8_fail and bool(sl01_ok)
                      and not sl_applies_p1 and bool(bp) and stop_reason == "met")
    if instrument_status.get("instrument_defect") is True:
        verdict_q, text = "INSTRUMENT_DEFECT", "INSTRUMENT_DEFECT"
    elif instrument_status.get("invalid_contaminated") is True:
        verdict_q, text = "INVALID_CONTAMINATED", "INVALID_CONTAMINATED"
    elif established_ok:
        verdict_q = "Q34C_ESTABLISHED"
        text = f"Q34C_ESTABLISHED（{S.Q34C_ESTABLISHED_QUALIFIER}）"
    elif stop_reason == "diagnosed_fundamental" and diag_concl == "fundamental":
        verdict_q, text = "Q34C_DIAGNOSED_FUNDAMENTAL", "Q34C_DIAGNOSED_FUNDAMENTAL"
    elif verdict1 == "POINT1_PARTIAL" and bp:
        verdict_q, text = "Q34C_PARTIAL", "Q34C_PARTIAL"
    else:
        verdict_q, text = "Q34C_NOT_ESTABLISHED", "Q34C_NOT_ESTABLISHED"
    return {
        "verdicts": {"point1": verdict1, "point8": verdict8, "q34c": verdict_q,
                     "q34b_preserved": "POINT1_NOT_ESTABLISHED / POINT8_PARTIAL / Q34B_PLATEAU"},
        "verdict_text": text,
        "qualifier_present": S.Q34C_ESTABLISHED_QUALIFIER in text,
        "established_ok": established_ok,
    }



def _effective_scope_entries(sl_entries, sl01, sl01_ok) -> tuple[list[dict], list[str]]:
    """仅用户冻结清单（SL-01）可生效；其它自签/生效 scope line 拒绝并记 problem（B-06）。"""
    eff: list[dict] = []
    probs: list[str] = []
    for e in sl_entries or []:
        if not isinstance(e, dict):
            continue
        if e is sl01:
            if sl01_ok and _scope_line_effective(e):
                eff.append(e)
        elif _scope_line_effective(e) or (
                e.get("status") == "signed" and (e.get("user_signoff") or {}).get("verdict") == "APPROVE"):
            probs.append(f"SCOPE_LINE: non-user-frozen effective scope line rejected: {e.get('id')!r}")
    return eff, probs

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=S.ROOT)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    root = Path(a.root)
    out_path = Path(a.out) if a.out else root / "closeout/closure_check.json"
    problems: list[str] = []

    from scripts.track.s2r2c import lock_s2r2c as LK
    lock_path = root / "prereg/S2R2C-PREREG-LOCK.json"
    lock = _load(lock_path, {})
    if lock_path.is_file():
        for p in LK.verify_lock(lock_path, check_engine=False):
            if p.startswith("engine_head mismatch"):
                continue  # 终测时 HEAD 已含后续提交；judge_code sha 另行校验
            problems.append(f"LOCK_VERIFY: {p}")
    else:
        problems.append("LOCK missing")

    inh = _inherited_status(root)
    for p in inh.get("problems", []):
        problems.append(f"INHERITED: {p}")
    review_dir = root / "review"
    for name, ch in (("lock_review_A.json", "A"), ("lock_review_B.json", "B"),
                     ("lock_review_design.json", "D")):
        rp = review_dir / name
        rd = _load(rp)
        if not rd:
            problems.append(f"REVIEW: {name} missing")
            continue
        if lock.get("lock_sha256") and rd.get("_lock_sha256") != lock.get("lock_sha256"):
            problems.append(f"REVIEW: {name} _lock_sha256 mismatch")
        if lock.get("rules_sha256") and rd.get("_rules_sha256") != lock.get("rules_sha256"):
            problems.append(f"REVIEW: {name} _rules_sha256 mismatch")
        if lock.get("engine_head") and rd.get("_head") != lock.get("engine_head"):
            problems.append(f"REVIEW: {name} _head mismatch")
        if rd.get("_channel") != ch:
            problems.append(f"REVIEW: {name} _channel={rd.get('_channel')} != {ch}")
        if rd.get("verdict") not in ("APPROVE", "APPROVE_WITH_COMMENTS"):
            problems.append(f"REVIEW: {name} verdict={rd.get('verdict')}")

    diag_ok, diag_concl, diag_probs = _diagnosis_problems(root)
    problems.extend(f"DIAGNOSIS: {p}" for p in diag_probs)

    ev = evaluate(root, root / "instruments")
    checks = ev["checks"]
    if not all(v for k, v in checks.items() if k.startswith("E5.")):
        problems.append("E5 报告轴 checks 未全过（closure 要求 25/25 checks 齐备；E5 不进 POINT 判词）")
    problems.extend(f"CLOSEOUT: {p}" for p in _closeout_artifact_problems(root))

    acc = _load(root / "instruments/acceptance_criteria.json", {})
    if not acc:
        problems.append("acceptance_criteria.json missing")
    if not lock.get("baseline_sha256"):
        problems.append("baseline sha missing in LOCK")
    elif _sha(S.BASELINE_PATH) != lock.get("baseline_sha256"):
        problems.append("baseline sha mismatch vs LOCK")
    if _sha(S.Q34B_CLOSURE_PATH) != S.Q34B_CLOSURE_SHA_EXPECT:
        problems.append("Q34b closure sha mismatch")
    if _sha(S.Q34_CLOSURE_PATH) != S.Q34_CLOSURE_SHA_EXPECT:
        problems.append("Q34 closure sha mismatch")

    # scope lines：仅用户冻结清单（SL-01）可生效；自签 scope line 拒绝降格（rev2 / review B-06）
    sl = _load(root / "closeout/scope_lines.json", {})
    sl_entries = sl.get("entries", []) if isinstance(sl, dict) else []
    sl01 = next((e for e in sl_entries if e.get("id") == "SL-01"), None)
    sl01_ok, sl_probs = _sl01_inherited_ok(root, sl01)
    problems.extend(sl_probs)
    effective_entries, scope_probs = _effective_scope_entries(sl_entries, sl01, sl01_ok)
    problems.extend(scope_probs)
    effective_criteria = {e.get("criterion") for e in effective_entries}
    sl_applies_p8 = any(str(c).startswith("8-") for c in effective_criteria)
    sl_applies_p1 = any(str(c).startswith("1-") for c in effective_criteria)

    bp = blind_pass(root)
    p1_checks = {k: v for k, v in checks.items() if k.split(".")[0] in ("E1", "E2", "E3")}
    p8_checks = {k: v for k, v in checks.items() if k.split(".")[0] == "E4"}
    p1_fail = sorted(k for k, v in p1_checks.items() if not v)
    p8_fail = sorted(k for k, v in p8_checks.items() if not v)
    p1_covered_map = {k: bool(S.CHECK_TO_CRITERION.get(k) in effective_criteria) for k in p1_fail}
    p8_covered_map = {k: bool(S.CHECK_TO_CRITERION.get(k) in effective_criteria) for k in p8_fail}

    curve = _load(root / "runs/improvement_curve.json", {})
    curve_probs, curve_rounds = _curve_problems(root, curve)
    problems.extend(f"CURVE: {p}" for p in curve_probs)
    last_round = curve_rounds[-1] if curve_rounds and isinstance(curve_rounds[-1], dict) else {}

    stop = _load(root / "closeout/stop_record.json", {})
    stop_reason = stop.get("stop_reason") if isinstance(stop, dict) else None
    allowed_reasons = set(S.STOP_REASONS)
    if not isinstance(stop, dict) or not stop:
        problems.append("stop_record.json missing（AC-05 要求 stop_record 齐备）")
        stop_ok = False
    else:
        stop_ok = bool(stop_reason in allowed_reasons and isinstance(stop.get("round"), int)
                       and not isinstance(stop.get("round"), bool)
                       and stop.get("evidence_file") and stop.get("evidence_sha256"))
        if not stop_ok:
            problems.append("stop_record 字段不全或 stop_reason 非法（需 stop_reason∈%s/round/evidence_file/evidence_sha256）"
                            % sorted(allowed_reasons))
        else:
            ef = Path(stop.get("evidence_file", ""))
            if not ef.is_file() or _sha(ef) != stop.get("evidence_sha256"):
                problems.append("stop_record evidence_sha256 mismatch")
            if last_round:
                if stop.get("round") != last_round.get("round"):
                    problems.append("stop_record round != improvement_curve last round")
                allowed_files = {
                    str((root / "runs/improvement_curve.json").resolve()): _sha(root / "runs/improvement_curve.json"),
                }
                if last_round.get("evidence_file"):
                    allowed_files[str(Path(last_round["evidence_file"]).resolve())] = last_round.get("evidence_file_sha256")
                if str(ef.resolve()) not in allowed_files or allowed_files[str(ef.resolve())] != stop.get("evidence_sha256"):
                    problems.append("stop_record evidence_file must bind improvement_curve.json or last round evaluation.json")
        if stop_reason == "diagnosed_fundamental" and diag_concl != "fundamental":
            problems.append("stop_reason=diagnosed_fundamental but diagnosis conclusion != fundamental")
        if stop_reason == "met" and (p1_fail or p8_fail):
            problems.append(f"stop_reason=met but point1/point8 checks failed: p1={p1_fail} p8={p8_fail}")

    inst_status, inst_probs = _instrument_status_problems(root)
    problems.extend(f"INSTRUMENT_STATUS: {p}" for p in inst_probs)

    v = compute_verdicts(p1_fail=p1_fail, p8_fail=p8_fail,
                         p1_coverage_map=p1_covered_map, p8_coverage_map=p8_covered_map,
                         effective_criteria=effective_criteria, sl_applies_p1=sl_applies_p1,
                         sl_applies_p8=sl_applies_p8, sl01_ok=sl01_ok, bp=bp,
                         stop_reason=stop_reason, diag_concl=diag_concl,
                         instrument_status=inst_status)
    verdict_q, verdict_text = v["verdicts"]["q34c"], v["verdict_text"]
    if verdict_q == "Q34C_ESTABLISHED" and not v["qualifier_present"]:
        problems.append("Q34C_ESTABLISHED verdict_text missing qualifier")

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
        gaps.append({"axis": "blind_review", "note": "blind_review_pass=false 或未产出/重算不一致"})

    out = {
        "schema": S.SCHEMA_CLOSURE,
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
        "failed_check_ids": ev["failed_check_ids"],
        "e_status": ev["e_status"],
        "point1_failed_checks": p1_fail,
        "point8_failed_checks": p8_fail,
        "point1_criterion_coverage": p1_covered_map,
        "point8_criterion_coverage": p8_covered_map,
        "effective_scope_criteria": sorted(effective_criteria),
        "sl01_inherited_ok": sl01_ok,
        "diagnosis": {"ok": diag_ok, "conclusion": diag_concl,
                      "questions_answered": list(S.DIAGNOSIS_QUESTIONS)},
        "instrument_status": inst_status,
        "verdicts": v["verdicts"],
        "q34c_verdict_text": verdict_text,
        "qualifier_present": v["qualifier_present"],
        "q34c_estimated_scope": S.Q34C_ESTABLISHED_QUALIFIER if verdict_q == "Q34C_ESTABLISHED" else None,
        "diagnosis_conclusion": diag_concl,
        "improvement_curve": curve_rounds,
        "plateau_check": plateau_status(curve),
        "inherited_from_q34b": inh,
        "review_records_required": ["review/lock_review_A.json", "review/lock_review_B.json",
                                    "review/lock_review_design.json"],
        "failure_class_counts_final": ev["failure_class_counts"],
        "failure_class_instances_final": ev["failure_class_instances"],
        "stop_record": stop,
        "problems": problems,
        "gaps": gaps,
        "note": ("判词一经确定不重跑不改阈翻案；改进曲线如实记录不挑好的报；E5 为报告轴不进判词；"
                 "SL-01 由 Q34 用户签收逐字沿用（Q34b 原件 sha 绑定）；非用户冻结 scope line 不得生效；"
                 "Q34C_ESTABLISHED 文本带「在 SL-01 范围内」限定语；FC-03 不是判词门槛（失败类计数如实记录）；"
                 "平台期仅记录不作停止条件；INSTRUMENT_DEFECT/INVALID_CONTAMINATED 由 instrument_status.json 触发。"),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"verdicts": out["verdicts"], "verdict_text": verdict_text,
                      "passed": ev["passed_checks"], "failed": ev["failed_checks"],
                      "failed_ids": ev["failed_check_ids"], "problems": problems}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
