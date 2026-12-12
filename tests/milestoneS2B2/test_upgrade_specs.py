"""S2-B2 升档轮：目标达成规格 + 双模式判据 + Q11 host 打分 + 预注册。"""
from __future__ import annotations

import math

import pytest

from scripts.track.s2b2 import upgrade_specs as UG
from scripts.track.s2b2 import briefs as BR
from scripts.track.s2b2 import prereg as PR


def test_upgrade_specs_valid():
    assert UG.validate() == []
    for qid in ("Q1", "Q3", "Q7", "Q9", "Q10", "Q11"):
        assert qid in UG.UPGRADE_SPECS
        assert UG.UPGRADE_SPECS[qid].robustness_criteria


def test_q3_two_sided_energy_and_deformation():
    good = {"rtf": 1.2, "max_penetration_mm": 1.0, "deformation_mm": 5.0,
            "energy_gain_ratio": 1.0}
    assert UG.goal_achieved("Q3", good)[0]
    # no-op 假过：无形变、零能量 → 必须拒
    noop = {"rtf": 1.2, "max_penetration_mm": 0.0, "deformation_mm": 0.0,
            "energy_gain_ratio": 0.0}
    assert not UG.goal_achieved("Q3", noop)[0]
    # 能量注入上界
    assert not UG.goal_achieved("Q3", {**good, "energy_gain_ratio": 1.5})[0]


def test_q10_zero_explosion():
    assert UG.goal_achieved("Q10", {"n_exploded": 0, "max_penetration_mm": 1.5})[0]
    assert not UG.goal_achieved("Q10", {"n_exploded": 2, "max_penetration_mm": 1.5})[0]


def test_unit_and_finite_validation():
    ok = UG.goal_achieved(
        "Q9", {"sec_per_frame": 2.0, "frames_per_hour": 1000, "ssim_vs_reference": 85})
    assert ok[0] is False and any("ssim_vs_reference" in p for p in ok[1])
    assert UG.goal_achieved(
        "Q9", {"sec_per_frame": 2.0, "frames_per_hour": 1000, "ssim_vs_reference": 0.95})[0]
    # inf 假过必须堵（hi=None 单位）
    assert not UG.goal_achieved(
        "Q9", {"sec_per_frame": 2.0, "frames_per_hour": math.inf, "ssim_vs_reference": 0.95})[0]
    assert not UG.goal_achieved("Q10", {"n_exploded": False, "max_penetration_mm": 1.0})[0]


def test_q9_cost_and_throughput():
    assert not UG.goal_achieved(
        "Q9", {"sec_per_frame": 10.0, "frames_per_hour": 1000, "ssim_vs_reference": 0.95})[0]
    assert not UG.goal_achieved(
        "Q9", {"sec_per_frame": 2.0, "frames_per_hour": 100, "ssim_vs_reference": 0.95})[0]


def test_q7_speed_and_automation():
    base = {"recall": 0.9, "precision": 0.9, "per_regression_wallclock_s": 100, "human_steps": 0}
    assert UG.goal_achieved("Q7", base)[0]
    assert not UG.goal_achieved("Q7", {**base, "human_steps": 2})[0]
    assert not UG.goal_achieved("Q7", {**base, "per_regression_wallclock_s": 5000})[0]


def test_dual_mode_and_baseline_recompute_guard():
    base = {"n_exploded": 0, "max_penetration_mm": 1.5}
    assert UG.goal_achieved("Q10", base, mode="calibration")[0]
    ok, probs, _ = UG.goal_achieved("Q10", base, mode="baseline")
    assert ok is False and any("_host_recomputed" in p for p in probs)
    assert UG.goal_achieved(
        "Q10", {**base, "ood_n_exploded": 0, "pulse_overshoot_pen_mm": 2.0,
                "_host_recomputed": True}, mode="baseline")[0]
    with pytest.raises(ValueError):
        UG.goal_achieved("Q10", base, mode="Baseline")


def test_score_q11_claims_host_side():
    good = [{"axis": "joint_constraint", "direction": "generalized"},
            {"axis": "contact_richness", "direction": "maximal"},
            {"axis": "parallelism", "direction": "maximal"}]
    assert UG.score_q11_claims(good)[0] == 1.0
    assert UG.score_q11_claims([{"axis": "joint_constraint", "direction": "maximal"}])[0] == 0.0
    assert UG.score_q11_claims([{"claim": "x", "evidence": "y"}]) == (0.0, 0)


def test_public_question_does_not_leak_rubric():
    vis = BR.public_question("Q11", mode="upgrade")
    flat = repr(vis).lower()
    assert "joint_constraint" in flat          # 轴名可下发（非答案）
    for leak in ("expected_advantage", "documented_basis", "featherstone", "todorov"):
        assert leak not in flat                # 答案方向/依据不得下发
    assert vis["goal_achievement"]["criteria"]
    assert "goal_achievement" not in BR.public_question("Q7")


def test_prereg_build_frozen():
    doc = PR.build()
    assert doc["validation_problems"] == []
    assert doc["wave"] == "upgrade_round_1" and doc["mode"] == "upgrade"
    assert len(doc["questions"]) == 6
    assert set(doc["questions"]) <= set(doc["upgrade_goals"])
    assert doc["q11_rubric"] and doc["sha256"]
    vs = doc["volume_dual_sentence"]
    assert "R2 测量口径" in vs["measurement"] and "产品完成口径" in vs["product"]
    assert "自报" in vs["self_report"]
    assert doc["judge_mode"]["baseline"] and doc["judge_mode"]["calibration"]


def test_decision_carries_reporting_basis():
    from scripts.track.s2b2 import calibration as CAL
    for rate in (0.5, 0.7, 0.9):
        d = CAL.decision_from_calibration(rate)
        assert d["reporting_basis"] == "自报口径、待基线复算确认"
    s = CAL.summarize_calibration([{"qid": "Q10", "first_pass": True, "failure_class": None}])
    assert s["decision"]["reporting_basis"] == "自报口径、待基线复算确认"


def test_q11_forged_self_score_rejected():
    # actor 在 measurements 里伪造 rubric_direction_accuracy，但无 _q11_host_scored → 拒
    ok, probs, _ = UG.goal_achieved(
        "Q11", {"rubric_direction_accuracy": 1.0, "claims_reproduced_rate": 1.0})
    assert ok is False and any("_q11_host_scored" in p for p in probs)
    # 宿主注入 + 够覆盖度后才认
    assert UG.goal_achieved(
        "Q11", {"rubric_direction_accuracy": 1.0, "claims_reproduced_rate": 1.0,
                "_q11_host_scored": True, "_q11_n_scored": 4})[0]
    # 覆盖不足（<3 轴）→ 拒（防单条正解抬过 0.8）
    ok2, probs2, _ = UG.goal_achieved(
        "Q11", {"rubric_direction_accuracy": 1.0, "claims_reproduced_rate": 1.0,
                "_q11_host_scored": True, "_q11_n_scored": 1})
    assert ok2 is False and any("覆盖不足" in p for p in probs2)


def test_q11_qreport_schema_structured():
    b = BR.stage_brief(qid="Q11", stage="Q-REPORT", mode="upgrade")
    assert "axis" in b["deliverable_schema"] and "direction" in b["deliverable_schema"]
    # 标准模式/其它题仍是通用 schema（不带 axis）
    assert "axis" not in BR.stage_brief(qid="Q7", stage="Q-REPORT", mode="upgrade")["deliverable_schema"]


def test_scalarize_rich_measurement():
    # I2：富结构 measurement 抽标量（value/value_median/mean/median/cost_s）
    assert UG._scalarize({"value_median": 2.33, "p95": 2.9, "pass": True}) == 2.33
    assert UG._scalarize({"value": 1205.0, "n_frames": 3000}) == 1205.0
    # op=None + 多候选歧义 → None（要求扁平/带 op）
    assert UG._scalarize({"mean": 0.966, "min": 0.94}) is None
    assert UG._scalarize({"mean": 0.966, "min": 0.94}, ">=") == 0.94
    assert UG._scalarize({"mean": 0.966, "min": 0.94}, "<=") == 0.966
    assert UG._scalarize(0.5) == 0.5
    assert UG._scalarize({"foo": 1}) is None       # 抽不到
    assert UG._scalarize(True) is None             # bool 不当标量
    # 富结构经 _check 判过（Q9 假负修复的回归）
    ok, probs, _ = UG.goal_achieved("Q9", {
        "sec_per_frame": {"value_median": 2.33},
        "frames_per_hour": {"value": 1205.0},
        "ssim_vs_reference": {"mean": 0.966}})
    assert ok, probs


def test_scalarize_op_aware_no_hidden_max():
    # C1 回归：<= 上界取最大候选，{mean:1.0,max:5.0} 不得被均值掩成 pass
    assert UG._scalarize({"mean": 1.0, "max": 5.0}, "<=") == 5.0
    assert not UG.goal_achieved(
        "Q10", {"n_exploded": 0, "max_penetration_mm": {"mean": 1.0, "max": 5.0}})[0]
    # >= 下界取最小候选（Q9 ssim {mean:0.966,min:0.937} 仍应过 0.9）
    assert UG._scalarize({"mean": 0.966, "min": 0.937}, ">=") == 0.937
    assert UG.goal_achieved("Q9", {
        "sec_per_frame": 2.33, "frames_per_hour": 1205.0,
        "ssim_vs_reference": {"mean": 0.966, "min": 0.937}})[0]
