"""阶段级验收与 Gate 理由码（AC-02/AC-04/AC-10/AC-11）。"""
from __future__ import annotations

import math

from scripts.track.s2j import campaigns as C
from scripts.track.s2j import stage_acceptance as A


def _reg(camp=None):
    return C.registered_spec(camp or C.get_campaign("MS1"))


def _good_plan(reg):
    return {
        "conditions": [dict(c) for c in reg["conditions"]],
        "n_block": reg["n_block"], "study": reg["campaign_id"],
        "plan_sha256": reg["plan_sha256"],
        "batch_axis": dict(reg["batch_axis"]),
        "hypothesis": "指标随批量轴变化",
        "primary_contrast": dict(reg["primary_contrast"]),
        "freeze_criteria": ["estimate 有限"], "confirm_criteria": ["复跑一致"],
    }


def _row(claim="SUPPORTED", est=0.5, lo=0.1, hi=0.9):
    return {"id": "primary", "metric_id": "period_s", "proposition": "equivalent",
            "delta": 0.2, "estimate": est, "ci_low": lo, "ci_high": hi,
            "n_blocks": 4, "claim": claim}


def test_accept_plan_positive_and_each_reason():
    reg = _reg()
    good = _good_plan(reg)
    assert A.accept_plan(good, reg)["approved"]

    missing = dict(good, conditions=[])
    assert A.accept_plan(missing, reg)["reason_codes"] == ["PLAN_MISSING_CONDITIONS"]

    drift = dict(good, conditions=[{"id": "c01", "params": {}}])
    assert "PLAN_CONDITIONS_DRIFT" in A.accept_plan(drift, reg)["reason_codes"]

    no_hyp = dict(good, hypothesis="")
    assert "PLAN_MISSING_HYPOTHESIS" in A.accept_plan(no_hyp, reg)["reason_codes"]

    no_crit = dict(good, freeze_criteria=[], confirm_criteria=[])
    assert "PLAN_MISSING_CRITERIA" in A.accept_plan(no_crit, reg)["reason_codes"]

    bad_n = dict(good, n_block=0)
    assert "PLAN_N_BLOCK_INVALID" in A.accept_plan(bad_n, reg)["reason_codes"]

    bad_pc = dict(good, primary_contrast={"id": "x"})
    assert "PLAN_PRIMARY_CONTRAST_INVALID" in A.accept_plan(bad_pc, reg)["reason_codes"]

    bad_sha = dict(good, plan_sha256="0" * 64)
    assert "PLAN_CONDITIONS_DRIFT" in A.accept_plan(bad_sha, reg)["reason_codes"]


def test_accept_batch_positive_and_empty(tmp_path):
    reg = _reg()
    plan = _good_plan(reg)
    record = tmp_path / "r.json"
    record.write_text("{}\n")
    manifest = {"runs": [{"condition_id": c["id"], "block_id": b,
                          "record_path": str(record)}
                         for c in plan["conditions"]
                         for b in range(1, plan["n_block"] + 1)]}
    assert A.accept_batch(manifest, plan, check_files=True)["approved"]
    assert A.accept_batch({"runs": []}, plan)["reason_codes"] == ["BATCH_EMPTY"]
    assert "BATCH_RECORD_MISSING" in A.accept_batch(
        {"runs": [{"condition_id": plan["conditions"][0]["id"], "block_id": 1,
                   "record_path": str(tmp_path / "nope")}]},
        plan, check_files=True)["reason_codes"]


def test_analysis_program_and_result():
    assert A.accept_analysis_program({"source": "x=1\n"})["approved"]
    assert A.accept_analysis_program({"source": " "})["reason_codes"] == \
        ["ANALYSIS_PROGRAM_EMPTY"]
    reg = _reg()
    assert A.accept_analysis_result({"contrasts": [_row()]}, reg)["approved"]
    assert A.accept_analysis_result({"contrasts": []}, reg)["reason_codes"] == \
        ["ANALYSIS_ESTIMATE_MISSING"]
    assert "ANALYSIS_CI_INVALID" in A.accept_analysis_result(
        {"contrasts": [_row(lo=1.0, hi=0.0)]}, reg)["reason_codes"]


def test_freeze_gate_positive_and_codes():
    crit = {"freeze_criteria": ["a"], "confirm_criteria": ["b"]}
    frozen = {"contrasts": [_row()], "runs": [{"x": 1}], "pairs": None,
              "freeze_criteria": ["a"], "confirm_criteria": ["b"], "frozen": True}
    assert A.freeze_gate(frozen, crit)["approved"]
    # NaN → 仪器
    bad = dict(frozen, contrasts=[_row(est=float("nan"))])
    v = A.freeze_gate(bad, crit)
    assert v["reason_codes"] == ["FREEZE_ESTIMATE_NONFINITE"]
    assert v["attribution"] == "instrument"
    # 判据缺失/漂移
    assert A.freeze_gate(dict(frozen, freeze_criteria=[]), crit)["reason_codes"] == \
        ["FREEZE_CRITERIA_MISSING"]
    assert "FREEZE_CRITERIA_DRIFT" in A.freeze_gate(
        dict(frozen, freeze_criteria=["z"]), crit)["reason_codes"]
    # 未冻结
    assert "FREEZE_CONFIRM_PLAN_UNFROZEN" in A.freeze_gate(
        dict(frozen, frozen=False), crit)["reason_codes"]
    # 包装形状：{"confirm_plan": {...}}
    wrapped = {"confirm_plan": frozen, "contrasts": frozen["contrasts"]}
    assert A.freeze_gate(wrapped, crit)["approved"]


def test_confirm_gate_positive_and_rerun_mismatch():
    frozen = {"frozen": True, "analysis_sha256": "abc"}
    good = {"method_sha256": "abc", "contrasts": [_row()]}
    assert A.confirm_gate(good, frozen, host_result=good)["approved"]
    bad = {"method_sha256": "zzz", "contrasts": [_row(est=9.0)]}
    codes = A.confirm_gate(bad, frozen, host_result=good)["reason_codes"]
    assert "CONFIRM_METHOD_DRIFT" in codes
    assert "CONFIRM_RERUN_MISMATCH" in codes
    assert A.confirm_gate({"contrasts": []}, frozen)["reason_codes"] == \
        ["CONFIRM_EVIDENCE_MISSING"]
    assert "CONFIRM_NOT_FROZEN" in A.confirm_gate(good, {"frozen": False})[
        "reason_codes"]


def test_submit_gate_positive_and_codes():
    row = _row(claim="SUPPORTED")
    truth = {"contrasts": [row]}
    report = {k: "这是一个足够长的报告段落。" for k in A._REPORT_SECTIONS}
    claim = {"verdict": "SUPPORTED", "contrasts": [dict(row)], "report": report}
    assert A.submit_gate(claim, truth)["approved"]
    # 判词不符
    bad = dict(claim, verdict="REFUTED")
    assert A.submit_gate(bad, truth)["reason_codes"] == ["CLAIM_VERDICT_MISMATCH"]
    # 转写错
    wrong = dict(claim, contrasts=[dict(row, estimate=1.0)])
    assert "CLAIM_TRANSCRIPTION_MISMATCH" in A.submit_gate(wrong, truth)["reason_codes"]
    # 报告缺段
    incomplete = dict(claim, report={"methods": "太短"})
    assert "CLAIM_REPORT_INCOMPLETE" in A.submit_gate(incomplete, truth)["reason_codes"]


def test_classify_reject_counts():
    counts = A.classify_reject_counts([
        "PLAN_MISSING_CONDITIONS", "PLAN_CONDITIONS_DRIFT",
        "FREEZE_ESTIMATE_NONFINITE"])
    assert counts == {"avoidable": 1, "clarification": 1, "instrument": 1}


def test_mixed_codes_any_instrument_wins():
    """AC-11：混合理由码中任一仪器码 → 判仪器（不占 actor 首败）。"""
    mixed = A.verdict("confirm", ["CONFIRM_NOT_FROZEN", "CONFIRM_RERUN_MISMATCH"])
    assert mixed["attribution"] == "instrument"
    actor_only = A.verdict("K1", ["PLAN_MISSING_CONDITIONS",
                                  "PLAN_MISSING_CRITERIA"])
    assert actor_only["attribution"] == "actor"
