"""S2-B2 升档轮：目标达成规格 + 判据 + 预注册（design 2026-12-12 裁定 ④）。"""
from __future__ import annotations

from scripts.track.s2b2 import upgrade_specs as UG
from scripts.track.s2b2 import briefs as BR
from scripts.track.s2b2 import prereg as PR


def test_upgrade_specs_valid():
    assert UG.validate() == []
    for qid in ("Q1", "Q3", "Q7", "Q9", "Q10", "Q11"):
        assert qid in UG.UPGRADE_SPECS


def test_goal_achieved_q3():
    ok = UG.goal_achieved("Q3", {"rtf": 1.2, "max_penetration_mm": 1.0, "shape_error_pct": 5})
    assert ok[0] is True
    bad = UG.goal_achieved("Q3", {"rtf": 0.5, "max_penetration_mm": 1.0, "shape_error_pct": 5})
    assert bad[0] is False and any("rtf" in p for p in bad[1])
    missing = UG.goal_achieved("Q3", {})
    assert missing[0] is False


def test_goal_achieved_q10_zero_explosion():
    assert UG.goal_achieved("Q10", {"n_exploded": 0, "max_penetration_mm": 1.5})[0]
    assert not UG.goal_achieved("Q10", {"n_exploded": 2, "max_penetration_mm": 1.5})[0]


def test_public_question_upgrade_surfaces_goals():
    vis = BR.public_question("Q7", mode="upgrade")
    assert vis["mode"] == "upgrade"
    ga = vis["goal_achievement"]
    assert ga["criteria"] and ga["measurement_protocol"]
    # 标准模式不带 goal_achievement
    assert "goal_achievement" not in BR.public_question("Q7")


def test_prereg_build_frozen():
    doc = PR.build()
    assert doc["validation_problems"] == []
    assert doc["wave"] == "upgrade_round_1" and doc["mode"] == "upgrade"
    assert len(doc["questions"]) == 6
    assert set(doc["questions"]) <= set(doc["upgrade_goals"])
    assert doc["sha256"]
    vs = doc["volume_dual_sentence"]
    assert "R2 测量口径" in vs["measurement"] and "产品完成口径" in vs["product"]


def test_unit_validation_rejects_pct_vs_fraction():
    # SSIM 报成百分数 85 应被单位校验拒绝（85 不在 ssim [0,1] 内），而非误判 85>=0.9 通过
    ok, probs, _ = UG.goal_achieved("Q9", {"ior_abs_error": 0.02, "ssim_vs_reference": 85})
    assert ok is False and any("ssim_vs_reference" in p for p in probs)
    # 正确单位 0.95 → 过
    assert UG.goal_achieved("Q9", {"ior_abs_error": 0.02, "ssim_vs_reference": 0.95})[0]
    # bool 不被当成 0（n_exploded=False 应被 count 单位拒绝）
    assert not UG.goal_achieved("Q10", {"n_exploded": False, "max_penetration_mm": 1.0})[0]


def test_validate_requires_numeric_band():
    # 所有升档题鲁棒带都含数值键（validate 通过即证）
    assert UG.validate() == []


def test_summarize_upgrade_round_incumbent_strong():
    from scripts.track.s2b2 import calibration as CAL
    results = [{"qid": q, "first_pass": True, "failure_class": None} for q in ("Q10", "Q1", "Q7", "Q9", "Q3", "Q11")]
    s = CAL.summarize_calibration(results, upgrade_already_done=True)
    assert s["decision"]["band"] == "incumbent_strong"
    # 非升档轮同数据仍判 upgrade
    s2 = CAL.summarize_calibration(results, upgrade_already_done=False)
    assert s2["decision"]["band"] == "upgrade"
