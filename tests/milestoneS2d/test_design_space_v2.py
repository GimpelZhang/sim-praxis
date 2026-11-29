"""S2d 阶段1.1/1.2：DomainBrief v2（题面2因子 + 公开NC协议）与 fold⑥ answers_question 负控。"""
import pytest

from orchestrator.hk.design_space import (BriefError, DomainBrief,
                                          answers_question, VALID_PROPOSITIONS)


def _v2_brief():
    return DomainBrief(
        brief_id="b2", question="damp 是否调节 v0 对 rebound_height_m 的效应（2 因子）？",
        competing_explanations=({"id": "e_null", "desc": "交互可忽略（与零等效）"},
                                {"id": "e_int", "desc": "交互超过 δ"}),
        factor_axes=({"name": "damp", "values": ["0.3", "0.8"], "scene_param": "solref_damping_ratio"},
                     {"name": "v0", "values": ["1.5", "4.5"], "scene_param": "v0_mps"}),
        metrics=("rebound_height_m",), scene_id="C_collision_rebound",
        negative_control_protocol={"nuisance_param": "solref_time_s",
                                    "nuisance_support": ["0.015", "0.025"],
                                    "sham_param": "solimp_damping",
                                    "allowed_perturbation": "0.01",
                                    "equivalence_metric": "rebound_height_m",
                                    "delta": "0.001"},
        true_world="high")


def _good_design():
    return {"metric": "rebound_height_m",
            "conditions": [
                {"id": "c_hh", "factors": {"damp": "0.8", "v0": "4.5"}},
                {"id": "c_hl", "factors": {"damp": "0.8", "v0": "1.5"}},
                {"id": "c_lh", "factors": {"damp": "0.3", "v0": "4.5"}},
                {"id": "c_ll", "factors": {"damp": "0.3", "v0": "1.5"}}],
            "primary_contrast": {"id": "axb", "treatment_high": "c_hh", "treatment_low": "c_hl",
                                 "control_high": "c_lh", "control_low": "c_ll",
                                 "proposition": "decrease_gt"},
            "negative_control": {"base": "c_hl", "sham": "host_sham",
                                 "equivalence_metric": "rebound_height_m"}}


def test_public_document_has_nc_protocol_not_true_world():
    doc = _v2_brief().public_document()
    assert doc["schema"].endswith("domain_brief.v2")
    assert "negative_control_protocol" in doc  # 公开协议块在 actor 面
    assert doc["negative_control_protocol"]["sham_param"] == "solimp_damping"
    assert "true_world" not in doc  # 私有真实世界不进 actor 面
    assert "high" not in str(doc.get("true_world", ""))


def test_answers_question_good_design_passes():
    assert answers_question(_good_design(), _v2_brief()) == []


def test_answers_question_metric_mismatch_rejected():
    d = _good_design(); d["metric"] = "steady_state_amplitude_rad"
    probs = answers_question(d, _v2_brief())
    assert any("主指标" in p for p in probs)


def test_answers_question_nc_metric_mismatch_rejected():
    d = _good_design()
    d["negative_control"]["equivalence_metric"] = "rebound_height_m_negative_equivalence"
    probs = answers_question(d, _v2_brief())
    assert any("NC 等效指标" in p for p in probs)  # 换指标洗白被拒


def test_answers_question_illegal_proposition_rejected():
    d = _good_design(); d["primary_contrast"]["proposition"] = "交互是否随 regime 改变的长叙事"
    probs = answers_question(d, _v2_brief())
    assert any("命题" in p for p in probs)


def test_answers_question_missing_cell_rejected():
    d = _good_design(); d["primary_contrast"].pop("control_low")
    probs = answers_question(d, _v2_brief())
    assert any("非两轴交互" in p or "control_low" in p for p in probs)


def test_nc_protocol_incomplete_rejected():
    # 评审 L5-03：裸 Exception 会吞掉 IndexError/KeyError；钉死实际抛的
    # BriefError 与 NC_PROTOCOL_INCOMPLETE code。
    with pytest.raises(BriefError, match="NC_PROTOCOL_INCOMPLETE"):
        DomainBrief(brief_id="bad", question="q",
                    competing_explanations=({"id": "a", "desc": "x"}, {"id": "b", "desc": "y"}),
                    factor_axes=({"name": "f", "values": ["1", "2"], "scene_param": "p"},),
                    metrics=("m",), scene_id="C_collision_rebound",
                    negative_control_protocol={"nuisance_param": "n"})  # 缺 sham/equiv
