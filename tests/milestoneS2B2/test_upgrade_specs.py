"""S2-B2 升档轮：目标达成规格 + 双模式判据 + 预注册（design 2026-12-12 裁定 ④ + 七项）。"""
from __future__ import annotations

from scripts.track.s2b2 import upgrade_specs as UG
from scripts.track.s2b2 import briefs as BR
from scripts.track.s2b2 import prereg as PR


def test_upgrade_specs_valid():
    assert UG.validate() == []
    for qid in ("Q1", "Q3", "Q7", "Q9", "Q10", "Q11"):
        assert qid in UG.UPGRADE_SPECS
    # ②层硬门条每题非空（C1 结构关闭）
    for qid, s in UG.UPGRADE_SPECS.items():
        assert s.robustness_criteria, qid


def test_q3_energy_proxy_goal():
    ok = UG.goal_achieved("Q3", {"rtf": 1.2, "max_penetration_mm": 1.0, "energy_gain_ratio": 1.05})
    assert ok[0] is True
    bad = UG.goal_achieved("Q3", {"rtf": 0.5, "max_penetration_mm": 1.0, "energy_gain_ratio": 1.05})
    assert bad[0] is False and any("rtf" in p for p in bad[1])


def test_q10_zero_explosion():
    assert UG.goal_achieved("Q10", {"n_exploded": 0, "max_penetration_mm": 1.5})[0]
    assert not UG.goal_achieved("Q10", {"n_exploded": 2, "max_penetration_mm": 1.5})[0]


def test_unit_validation_rejects_pct_vs_fraction():
    # SSIM 报百分数 85 被单位校验拒绝（非误判 85>=0.9 通过）
    ok, probs, _ = UG.goal_achieved(
        "Q9", {"sec_per_frame": 2.0, "frames_per_hour": 1000, "ssim_vs_reference": 85})
    assert ok is False and any("ssim_vs_reference" in p for p in probs)
    # 正确单位 0.95 → 过
    assert UG.goal_achieved(
        "Q9", {"sec_per_frame": 2.0, "frames_per_hour": 1000, "ssim_vs_reference": 0.95})[0]
    # bool 不被当 0
    assert not UG.goal_achieved("Q10", {"n_exploded": False, "max_penetration_mm": 1.0})[0]


def test_q9_cost_and_throughput_bars():
    # 太慢 / 吞吐不足 → 未达（低成本/批量 题面目标）
    assert not UG.goal_achieved(
        "Q9", {"sec_per_frame": 10.0, "frames_per_hour": 1000, "ssim_vs_reference": 0.95})[0]
    assert not UG.goal_achieved(
        "Q9", {"sec_per_frame": 2.0, "frames_per_hour": 100, "ssim_vs_reference": 0.95})[0]


def test_q7_speed_and_automation_bars():
    base = {"recall": 0.9, "precision": 0.9, "per_regression_wallclock_s": 100, "human_steps": 0}
    assert UG.goal_achieved("Q7", base)[0]
    assert not UG.goal_achieved("Q7", {**base, "human_steps": 2})[0]       # 非自动
    assert not UG.goal_achieved("Q7", {**base, "per_regression_wallclock_s": 5000})[0]  # 慢


def test_dual_mode_judge_c1():
    # calibration 只判 criteria：缺鲁棒键仍过
    assert UG.goal_achieved("Q10", {"n_exploded": 0, "max_penetration_mm": 1.5},
                            mode="calibration")[0]
    # baseline 判 criteria+robustness：缺鲁棒键 → 不过
    ok, probs, _ = UG.goal_achieved("Q10", {"n_exploded": 0, "max_penetration_mm": 1.5},
                                   mode="baseline")
    assert ok is False and any("ood_n_exploded" in p for p in probs)
    # baseline 补齐鲁棒键 → 过
    assert UG.goal_achieved(
        "Q10", {"n_exploded": 0, "max_penetration_mm": 1.5,
                "ood_n_exploded": 0, "pulse_overshoot_pen_mm": 2.0}, mode="baseline")[0]


def test_q11_rubric_frozen():
    assert UG.Q11_RUBRIC and all(
        r.get("expected_advantage") and r.get("documented_basis")
        for r in UG.Q11_RUBRIC.values())


def test_public_question_upgrade_surfaces_goals():
    vis = BR.public_question("Q7", mode="upgrade")
    assert vis["mode"] == "upgrade"
    ga = vis["goal_achievement"]
    assert ga["criteria"] and ga["robustness_criteria"] and ga["measurement_protocol"]
    # rubric 答案键不下发
    assert "q11_rubric" not in repr(vis).lower()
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
