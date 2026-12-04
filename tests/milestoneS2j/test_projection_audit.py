"""阶段级投影审计（AC-03/AC-04）：E5 型投递缺陷必须前置拦截。"""
from __future__ import annotations

from scripts.track.s2j import campaigns as C
from scripts.track.s2j import stage_projection_audit as P


def test_expected_request_contains_stage_brief_and_inputs():
    camp = C.get_campaign("MS1")
    body = P.expected_stage_request(camp, "K1")
    assert body["stage_brief"]["campaign_id"] == "MS1"
    assert body["experiment_spec"]["conditions"] == camp["conditions"]


def test_audit_passes_when_delivery_is_complete():
    camp = C.get_campaign("MS1")
    expected = P.expected_stage_request(camp, "K1")
    res = P.audit_stage_request("K1", expected, dict(expected))
    assert res["approved"] and res["problems"] == []


def test_audit_catches_missing_mechanism_field():
    """E5 事故复现：d_set 的机制描述未送达 → 审计必须点名字段路径。"""
    camp = C.get_campaign("MS1")
    expected = P.expected_stage_request(camp, "K1")
    actual = {k: v for k, v in expected.items()}
    actual["stage_brief"] = {k: v for k, v in expected["stage_brief"].items()
                             if k != "acceptance"}
    res = P.audit_stage_request("K1", expected, actual)
    assert res["approved"] is False
    assert {p["path"] for p in res["problems"]} == {"stage_brief.acceptance"}
    assert res["attribution"] == "instrument"


def test_audit_catches_value_drift_and_length():
    camp = C.get_campaign("MS1")
    expected = P.expected_stage_request(camp, "K1")
    actual = dict(expected)
    actual["experiment_spec"] = dict(expected["experiment_spec"], delta=9.9)
    res = P.audit_stage_request("K1", expected, actual)
    assert not res["approved"]
    assert any(p["path"] == "experiment_spec.delta" for p in res["problems"])


def test_gate_reason_codes_must_be_pre_registered():
    camp = C.get_campaign("MS1")
    body = P.expected_stage_request(camp, "freeze",
                                    analysis_result={"contrasts": []},
                                    freeze_criteria=["a"], confirm_criteria=["b"])
    codes = body["stage_brief"]["reason_codes"]
    assert codes and all(c in C.REASON_CODES for c in codes)


def test_project_fields_is_the_e5_guard():
    camp = C.get_campaign("MS2")
    reg = C.registered_spec(camp)
    ok = P.project_fields(reg, dict(reg))
    assert ok["approved"]
    broken = {k: v for k, v in reg.items() if k != "batch_axis"}
    res = P.project_fields(reg, broken)
    assert not res["approved"]
    assert any(p["path"] == "batch_axis" for p in res["problems"])
