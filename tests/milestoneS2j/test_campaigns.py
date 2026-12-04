"""S2j D''' 战役定义（AC-06）与理由码预注册（AC-04）。"""
from __future__ import annotations

from scripts.track.s2j import campaigns as C


def test_five_campaigns_and_ids():
    assert len(C.CAMPAIGNS) >= 5
    assert C.CAMPAIGN_IDS == ("MS1", "MS2", "MS3", "MS4", "MS5")


def test_each_campaign_passes_four_conditions():
    for camp in C.CAMPAIGNS:
        assert C.validate_campaign_shape(camp) == [], camp["id"]


def test_stage_order_has_at_least_six_and_two_gates():
    assert len(C.STAGE_ORDER) >= 6
    assert "freeze" in C.STAGE_ORDER and "confirm" in C.STAGE_ORDER
    for gate in ("freeze", "confirm"):
        brief = C.stage_brief(C.CAMPAIGNS[0], gate)
        assert brief["reason_codes"], gate


def test_reason_codes_single_truth_and_categories():
    assert C.REASON_CODES
    for code, meta in C.REASON_CODES.items():
        assert meta["category"] in C.REASON_CATEGORIES, code
        assert meta["stage"] in C.STAGE_ORDER, code
        assert meta["detail"], code


def test_registered_spec_never_exposes_hidden_variant():
    for camp in C.CAMPAIGNS:
        reg = C.registered_spec(camp)
        assert "hidden_variant" not in reg
        # 登记规格的可见面必须含条件矩阵与 plan_sha
        assert reg["conditions"] and reg["plan_sha256"]


def test_conditions_matrix_shape():
    for camp in C.CAMPAIGNS:
        conds = camp["conditions"]
        axis = camp["batch_axis"]
        assert len(conds) == len(camp["scenarios"]) * len(axis["values"])
        for cond in conds:
            assert cond["params"]["scenario"] in camp["scenarios"]
            assert cond["params"][axis["name"]] in axis["values"]


def test_primary_contrast_references_known_conditions():
    for camp in C.CAMPAIGNS:
        ids = {c["id"] for c in camp["conditions"]}
        pc = camp["primary_contrast"]
        assert pc["treatment_condition"] in ids
        assert pc["control_condition"] in ids
        assert pc["proposition"] in ("equivalent", "increase_gt",
                                     "decrease_gt", "abs_gt")
        assert pc["delta"] > 0


def test_platform_gates_layered_criteria():
    assert C.PLATFORM_GATES["mujoco"]["deterministic_tol"] == 1e-6
    for name in ("robocasa", "isaac_arena"):
        gate = C.PLATFORM_GATES[name]
        assert gate["noise_floor_required"] is True
        assert gate["accept_floor_cap"] == 0.50
        assert gate["wall_clock_cap_s"] in (4 * 3600, 6 * 3600)


def test_bad_campaign_shape_detected():
    bad = dict(C.CAMPAIGNS[0])
    bad["conditions"] = []
    bad["hidden_variant"] = None
    problems = C.validate_campaign_shape(bad)
    assert "CONDITIONS_EMPTY" in problems
    assert "HIDDEN_VARIANT_MISSING" in problems


def test_hidden_variant_is_off_grid():
    """AC-06 条件 4：隐藏变体不得等于任一可见批量轴取值。"""
    for camp in C.CAMPAIGNS:
        hv = camp["hidden_variant"]
        values = camp["batch_axis"]["values"]
        assert hv["axis_name"] == camp["batch_axis"]["name"]
        assert hv["value"] not in values, (camp["id"], hv["value"], values)
