"""S2-B2 Stage 0：验证面 + 效率三项 + 触点投影 + track_2_answer（AC-03/19/20）。"""
from __future__ import annotations

import pytest

from scripts.track.s2b2 import question_specs as QS
from scripts.track.s2b2 import briefs as BR
from scripts.track.s2b2 import answers as AN


def test_specs_validate_clean():
    assert QS.validate() == []
    assert len(QS.QUESTION_SPECS) == 11
    strong = sum(1 for s in QS.QUESTION_SPECS.values() if s.verification == "strong")
    assert strong == 7  # Q3/4/5/6/7/8/10 strong；Q1/2/9/11 medium


def test_efficiency_freeze_complete():
    ef = QS.efficiency_freeze()
    assert set(ef) == set(QS.QUESTION_SPECS)
    for qid, e in ef.items():
        assert 1 <= e["parallel_envs"] <= 4
        assert e["frame_evidence"] in ("keyframes", "full")
        assert e["max_steps"] >= 0 and e["max_steps_basis"]
        # 抓取/移动类（episodic 且非倒水 Q5）≤ 600
        if e["episodic"] and qid != "Q5":
            assert e["max_steps"] <= 600


def test_question_text_has_11():
    texts = BR.load_question_text()
    assert set(texts) == {f"Q{i}" for i in range(1, 12)}
    assert texts["Q7"].startswith("针对每天晚上自动运行的强化学习")


def test_public_question_strips_hidden_keys():
    for qid in QS.QUESTION_SPECS:
        vis = BR.public_question(qid)
        flat = repr(vis)
        for hk in BR.HIDDEN_KEYS:
            assert hk not in flat, f"{qid} 投影泄漏 {hk}"
        assert vis["constraints"]["frame_evidence"] in ("keyframes", "full")


def test_stage_brief_no_hidden_leak():
    for stage in BR.STAGE_KEYS:
        brief = BR.stage_brief(qid="Q7", stage=stage)
        BR.assert_no_hidden_keys(brief)  # fail-closed
        assert brief["question"]["qid"] == "Q7"
        assert brief["deliverable_schema"]


def test_answers_template_and_validate():
    tpl = AN.render_template("Q7", "rl_cicd_gait_diagnosis", 1, "题面")
    assert AN.validate_answer_md(tpl) == []
    # 缺段必须被检出
    assert AN.validate_answer_md("# 只有标题\n") != []


def test_answers_write_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(AN, "human_answers_root", lambda: tmp_path / "human")
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B2_ROOT", str(tmp_path / "root"))
    body = AN.render_template("Q7", "rl_cicd_gait_diagnosis", 1, "题面")
    out = AN.write_answer("Q7", "rl_cicd_gait_diagnosis", 1, body)
    from pathlib import Path
    assert Path(out["human_path"]).is_file()
    assert Path(out["evidence_path"]).is_file()
    # 版本化不覆盖
    with pytest.raises(FileExistsError):
        AN.write_answer("Q7", "rl_cicd_gait_diagnosis", 1, body)
