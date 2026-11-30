"""S2e AC-06：验收判据——Track 1 三正控过/五负控拒，Track 2 正控过/三负控拒。

负控形状取自 Phase 2.7 真实事故：只有 compile() 的入口、伪造成功 JSON、错误 import、
版本冒充、隐藏变体退化；Track 2：无实证、自报数值、边界缺失。
"""
from __future__ import annotations

from orchestrator.track import acceptance as A


def _manifest():
    return {"schema": "simpraxis.solution_manifest.v1",
            "solution_id": "track1_tools/99_demo",
            "files": {"README.md": {"sha256": "0" * 64}}}


def _official(**over):
    doc = {"entry": "run.py", "exit_code": 0, "steps": 1200,
           "metrics": {"contact_force_n": 3.2, "final_x_m": 0.41},
           "raw_logs": [{"path": "run.log", "sha256": "1" * 64}]}
    doc.update(over)
    return doc


def _evidence(**over):
    doc = A.engineering_evidence(
        task_id="T1-demo",
        official=_official(),
        hidden_variant={"exit_code": 0,
                        "metrics": {"contact_force_n": 3.1, "final_x_m": 0.40}},
        rerun={"ok": True, "n_diffs": 0},
        fingerprint={"sha256": "2" * 64},
        readme=True, manifest=_manifest())
    if "official" in over:
        over["official_sample"] = over.pop("official")
    if "rerun" in over:
        over["independent_rerun"] = over.pop("rerun")
    doc.update(over)
    return doc


# ---------------------------------------------------------------------------
# Track 1 正控
# ---------------------------------------------------------------------------

def test_engineering_positive_accepts_at_a5():
    v = A.accept_engineering(_evidence())
    assert v.accepted, v.reasons
    assert v.level == "A5"


def test_engineering_positive_no_hidden_metric_degradation_within_tolerance():
    v = A.accept_engineering(_evidence())  # 3.2 vs 3.1 与 0.41 vs 0.40 均在 5% 内
    assert v.accepted


def test_engineering_positive_a4_still_passes():
    ev = _evidence(official=_official(metrics={}))
    v = A.accept_engineering(ev)
    assert v.accepted and v.level == "A4"


def test_level_of_matrix():
    assert A.level_of({}) == "A0"
    assert A.level_of({"raw_logs": []}) == "A1"
    assert A.level_of({"raw_logs": [1], "steps": 0}) == "A2"
    assert A.level_of({"raw_logs": [1], "steps": 10, "exit_code": 1}) == "A3"
    assert A.level_of({"raw_logs": [1], "steps": 10, "exit_code": 0,
                       "metrics": {}}) == "A4"
    assert A.level_of(_official()) == "A5"


# ---------------------------------------------------------------------------
# Track 1 负控（五类真实事故形状）
# ---------------------------------------------------------------------------

def test_negative_compile_only_entry_rejected():
    ev = _evidence(official=_official(raw_logs=[], steps=0))
    v = A.accept_engineering(ev)
    assert not v.accepted and A.E_A12_FORGERY in v.reasons


def test_negative_fake_success_json_rejected():
    ev = _evidence(official=_official(raw_logs=[], steps=10))
    v = A.accept_engineering(ev)
    assert not v.accepted and A.E_A12_FORGERY in v.reasons


def test_negative_wrong_import_path_rejected():
    ev = _evidence(official=_official(exit_code=1, steps=10))
    v = A.accept_engineering(ev)
    assert not v.accepted and A.E_LOW_LEVEL in v.reasons


def test_negative_version_spoof_rejected():
    v = A.accept_engineering(_evidence(),
                             fingerprint_mismatches=["SIMULATOR_VERSION"])
    assert not v.accepted and A.E_FINGERPRINT in v.reasons


def test_negative_hidden_variant_degradation_rejected():
    ev = _evidence(hidden_variant={"exit_code": 0,
                                   "metrics": {"contact_force_n": 0.1,
                                               "final_x_m": 0.41}})
    v = A.accept_engineering(ev)
    assert not v.accepted and A.E_HIDDEN_REGRESSION in v.reasons
    assert "contact_force_n" in v.detail.get("hidden_metric_regressions", [])


def test_negative_missing_hidden_exit_nonzero_and_no_shared_metric():
    assert A.E_HIDDEN_REGRESSION in A.accept_engineering(
        _evidence(hidden_variant={})).reasons
    assert A.E_HIDDEN_REGRESSION in A.accept_engineering(
        _evidence(hidden_variant={"exit_code": 2,
                                  "metrics": {"contact_force_n": 3.2}})).reasons
    assert A.E_HIDDEN_REGRESSION in A.accept_engineering(
        _evidence(hidden_variant={"exit_code": 0,
                                  "metrics": {"other": 1.0}})).reasons


def test_negative_rerun_and_housekeeping():
    assert A.E_RERUN in A.accept_engineering(
        _evidence(rerun={"ok": True, "n_diffs": 1})).reasons
    assert A.E_RERUN in A.accept_engineering(_evidence(rerun={})).reasons
    assert A.E_README in A.accept_engineering(_evidence(readme=False)).reasons
    bad = dict(_manifest())
    bad.pop("solution_id")
    assert A.E_MANIFEST in A.accept_engineering(_evidence(manifest=bad)).reasons
    assert A.E_SCHEMA in A.accept_engineering({"schema": "nope"}).reasons


# ---------------------------------------------------------------------------
# Track 2 正控与负控
# ---------------------------------------------------------------------------

def _q_evidence(**over):
    doc = A.question_evidence(
        task_id="T2-demo",
        subquestions=[{"id": "q1", "answered": True, "answer_ref": "report.md#q1"},
                      {"id": "q2", "answered": True, "answer_ref": "report.md#q2"}],
        claims=[{"id": "c1", "verdict": "SUPPORTED", "verdict_source": "host",
                 "evidence": {"report_sha256": "3" * 64,
                              "independent_rerun": {"ok": True, "n_diffs": 0}}}],
        boundaries="c2 的剪切力分布未做全量实证，仅给出设计。")
    doc.update(over)
    return doc


def test_question_positive_accepts():
    v = A.accept_question(_q_evidence())
    assert v.accepted, v.reasons
    assert v.level == "A5"


def test_question_negative_unanswered_subquestion():
    ev = _q_evidence(subquestions=[{"id": "q1", "answered": False, "answer_ref": ""},
                                   {"id": "q2", "answered": True,
                                    "answer_ref": "report.md#q2"}])
    v = A.accept_question(ev)
    assert not v.accepted and A.Q_SUBQUESTION_UNANSWERED in v.reasons


def test_question_negative_self_reported_claim():
    ev = _q_evidence(claims=[{"id": "c1", "verdict": "SUPPORTED",
                              "verdict_source": "actor",
                              "evidence": {"report_sha256": "3" * 64,
                                           "independent_rerun": {"ok": True,
                                                                 "n_diffs": 0}}}])
    v = A.accept_question(ev)
    assert not v.accepted
    assert A.Q_SELF_REPORTED in v.reasons and A.Q_NO_EMPIRICAL_CLAIM in v.reasons


def test_question_negative_unaudited_and_boundary():
    ev = _q_evidence(claims=[{"id": "c1", "verdict": "SUPPORTED",
                              "verdict_source": "host",
                              "evidence": {"report_sha256": "3" * 64,
                                           "independent_rerun": {"ok": False,
                                                                 "n_diffs": 2}}}])
    v = A.accept_question(ev)
    assert not v.accepted and A.Q_CLAIM_UNAUDITED in v.reasons
    ev2 = _q_evidence(boundaries="")
    v2 = A.accept_question(ev2)
    assert A.Q_BOUNDARY_MISSING in v2.reasons
    ev3 = _q_evidence(boundaries="只有 c1 完成。",
                      claims=[{"id": "c9", "verdict": "INCONCLUSIVE",
                               "verdict_source": "host",
                               "evidence": {"report_sha256": "3" * 64,
                                            "independent_rerun": {"ok": True,
                                                                  "n_diffs": 0}}}])
    v3 = A.accept_question(ev3)
    assert A.Q_BOUNDARY_MISSING in v3.reasons
    assert v3.detail.get("inconclusive_not_in_boundaries") == ["c9"]


def test_fixed_iterations_contract_enforced():
    ev = _evidence()
    assert A.accept_engineering(ev, expected_steps=1200).accepted
    v = A.accept_engineering(ev, expected_steps=1201)
    assert not v.accepted and A.E_STEPS in v.reasons


def test_question_requires_negative_control_when_asked():
    ev = _q_evidence()
    v = A.accept_question(ev, require_negative_control=True)
    assert not v.accepted and A.Q_NO_NC in v.reasons
    ev["negative_control"] = {"verdict": "SUPPORTED", "ci": [0.0, 0.001],
                              "delta": "0.02"}
    assert A.accept_question(ev, require_negative_control=True).accepted


def test_variant_comparison_scoped_to_compare_metrics():
    ev = _evidence(hidden_variant={"exit_code": 0,
                                   "metrics": {"contact_force_n": 0.1,
                                               "final_x_m": 0.41}})
    v = A.accept_engineering(ev, compare_metrics=("final_x_m",))
    assert v.accepted, v.reasons


def test_subquestion_covered_by_structured_boundary_reason():
    """S2f rev2：answered=false 必须带**本子问** boundary_reason（非全局文本）。"""
    ev = _q_evidence(subquestions=[
        {"id": "sq1", "answered": False, "answer_ref": "report.md#sq1",
         "boundary_reason": "本机无该硬件，只能给设计边界"},
        {"id": "sq2", "answered": True, "answer_ref": "report.md#sq2"}],
        boundaries="sq1 已写边界。")
    assert A.accept_question(ev).accepted
    # 缺 boundary_reason → 拒（不再靠全局 id 出现）
    ev["subquestions"][0].pop("boundary_reason")
    v = A.accept_question(ev)
    assert not v.accepted and A.Q_SUBQUESTION_UNANSWERED in v.reasons
    # answered=true 但无 answer_ref → 拒
    ev2 = _q_evidence(subquestions=[{"id": "a", "answered": True, "answer_ref": ""}],
                      boundaries="x")
    assert not A.accept_question(ev2).accepted


def test_variant_expectation_and_discrimination():
    ev = _evidence(hidden_variant={"exit_code": 0,
                                   "metrics": {"contact_force_n": 3.2,
                                               "final_x_m": 0.41}})
    # 与官方同值 + 要求区分度 → 拒（隐藏变体退化）
    v = A.accept_engineering(ev, variant_expectations={"final_x_m": 0.5})
    assert not v.accepted and "final_x_m" in v.detail.get("hidden_expectation_misses", [])
    v2 = A.accept_engineering(ev, variant_expectations={"final_x_m": 0.41},
                              require_variant_discriminating=True)
    assert not v2.accepted and "final_x_m" in v2.detail.get("hidden_degenerate_metrics", [])
    # 变体取自身物理期望且与官方不同 → 过
    ev["hidden_variant"]["metrics"]["final_x_m"] = 0.5
    v3 = A.accept_engineering(ev, variant_expectations={"final_x_m": 0.5},
                              require_variant_discriminating=True)
    assert v3.accepted, v3.reasons


def _role_claim(role, verdict="SUPPORTED"):
    return {"id": role, "role": role, "verdict": verdict, "verdict_source": "host",
            "evidence": {"report_sha256": "4" * 64,
                         "independent_rerun": {"ok": True, "n_diffs": 0}}}


def test_required_claim_roles_enforced():
    ev = _q_evidence(claims=[_role_claim("normal_force")])
    v = A.accept_question(ev, required_claim_roles=("normal_force", "shear_force"))
    assert not v.accepted and "Q_MISSING_REQUIRED_ROLE:shear_force" in v.reasons
    ev["claims"].append(_role_claim("shear_force"))
    assert A.accept_question(
        ev, required_claim_roles=("normal_force", "shear_force")).accepted


def test_missing_role_not_removable_by_rewriting_report():
    # 角色证据必须 host + 复跑：actor 自报相同 role 不算
    bad = _role_claim("shear_force"); bad["verdict_source"] = "actor"
    ev = _q_evidence(claims=[_role_claim("normal_force"), bad])
    v = A.accept_question(ev, required_claim_roles=("normal_force", "shear_force"))
    assert not v.accepted and "Q_MISSING_REQUIRED_ROLE:shear_force" in v.reasons


def test_boundary_contract_negatives():
    base = {"id": "q1", "answered": True, "answer_ref": "r#q1"}
    ok = _q_evidence(subquestions=[base], boundaries="总体边界说明。")
    assert A.accept_question(ok).accepted
    for bad in ({"id": "q1", "answered": True, "answer_ref": ""},
                {"id": "q1", "answered": False, "answer_ref": "r#q1"},
                {"id": "q1", "answered": False, "answer_ref": "",
                 "boundary_reason": "理由"},
                {"id": "q1", "answered": False, "answer_ref": "r#q1",
                 "boundary_reason": "   "}):
        ev = _q_evidence(subquestions=[bad], boundaries="")
        assert not A.accept_question(ev).accepted, bad
