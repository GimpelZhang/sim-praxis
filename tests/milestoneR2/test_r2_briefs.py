"""R2 任务书/契约面：哨兵零命中、鲁棒性要求、子问与角色完整。"""
from __future__ import annotations

from orchestrator.track import r2_taskset as TS
from scripts.track.r2 import run_baseline as QB
from scripts.track.r2 import run_baseline_d1 as D1


def test_question_briefs_are_clean_and_robust():
    for task in QB.TASKS:
        brief = QB._brief_text(task, {"studies": {}})
        assert not [s for s in TS.FORBIDDEN_MARKERS if s in brief], task
        assert "鲁棒性要求" in brief
        assert "隐藏" in brief
        contract = QB._output_contract(task)
        assert set(contract["subquestion_ids"]) == {"SQ1", "SQ2", "SQ3"}
        assert contract["fields"]["subquestions"][0]["answer_ref"]


def test_question_roles_match_taskset():
    for task in QB.TASKS:
        required = set(TS.task_by_id(task)["roles"]) - {"boundary"}
        assert set(QB.SPECS[task]["role_keys"]) >= required


def test_d1_brief_contract():
    text = D1._brief_text()
    assert not [s for s in TS.FORBIDDEN_MARKERS if s in text]
    assert D1.BRIEF["deliverable"]["solution_id_literal"] == \
        "track1_tools/05_maniskill_pick"
    for flag in ("--cube-x", "--goal-z", "--seed"):
        assert flag in D1.BRIEF["deliverable"]["cli"]
    assert "不得写死" in text


def test_d1_official_hidden_discriminate():
    assert abs(D1.OFFICIAL["goal_z"] - D1.HIDDEN["goal_z"]) >= 0.01
    assert D1.OFFICIAL["cube_x"] != D1.HIDDEN["cube_x"]
