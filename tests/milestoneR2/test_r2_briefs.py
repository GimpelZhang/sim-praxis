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
    # 放置任务：目标 z 相同（桌面），区分度来自目标 xy 与块初始位
    assert (abs(D1.OFFICIAL["goal_x"] - D1.HIDDEN["goal_x"]) >= 0.02
            or abs(D1.OFFICIAL["goal_y"] - D1.HIDDEN["goal_y"]) >= 0.02)
    assert D1.OFFICIAL["cube_x"] != D1.HIDDEN["cube_x"]
    assert D1.BRIEF["deliverable"]["results_json"]["released"]


def test_review_pack_carries_host_evidence(tmp_path, monkeypatch):
    """I-R2-01 回归：包内必须有 environment/repro_commands 与角色 study 块。"""
    import json
    from scripts.track.r2 import review_baseline as RV
    monkeypatch.setenv("SIMPRAXIS_RSI_R2_ROOT", str(tmp_path / "r2"))
    cal = tmp_path / "r2" / "evidence" / "calibration"
    (cal / "precheck").mkdir(parents=True)
    study = {
        "environment": {"engine": "genesis", "backend": "cpu"},
        "studies": {"study:dr_effect": {"verdict": "SUPPORTED",
                                        "conditions": {"nominal": {"dist_mean_m": 0.0586}}},
                    "study:dr_extrapolation": {"verdict": "SUPPORTED", "rel_err": 0.02}},
        "independent_rerun": {"ok": True, "n_diffs": 0}}
    (cal / "precheck" / "D3_study.json").write_text(json.dumps(study), encoding="utf-8")
    root = tmp_path / "D3"
    (root / "pack").mkdir(parents=True)
    (root / "pack" / "report.md").write_text("# r\n", encoding="utf-8")
    (root / "pack" / "response.json").write_text(json.dumps(
        {"subquestions": [], "boundaries": "b"}), encoding="utf-8")
    (root / "loop_result.json").write_text(json.dumps(
        {"claims": [{"role": "dr_effect", "verdict": "SUPPORTED",
                     "evidence": {"report_sha256": "x", "estimate": None, "ci": None}},
                    {"role": "dr_extrapolation", "verdict": "SUPPORTED",
                     "evidence": {"report_sha256": "x", "estimate": 0.02, "ci": [0, 0.04]}}]}),
        encoding="utf-8")
    task, public, evidence = RV.build("D3", root)
    assert evidence["environment"]["engine"] == "genesis"
    assert evidence["repro_commands"]
    assert evidence["role_evidence"]["dr_effect"]["evidence"]["study_block"]
    assert evidence["host_study"]["study:dr_effect"]["verdict"] == "SUPPORTED"


def test_compact_drops_per_seed_rows_keeps_scaling_summary():
    from scripts.track.r2 import run_baseline as RB
    obj = {"study:dr_effect": {"conditions": {"nominal": {
               "dist_mean_m": 0.0586, "rows": [{"mu": 0.8, "seed": 0, "dist_m": 0.05}]}}},
           "study:scaling_performance": {"rows": [
               {"instances": 1, "steps_per_s_median": 5521.9, "trials": [{"x": 1}]}]}}
    out = RB._compact(obj)
    assert out["study:dr_effect"]["conditions"]["nominal"]["rows"] == []
    assert out["study:dr_effect"]["conditions"]["nominal"]["dist_mean_m"] == 0.0586
    assert out["study:scaling_performance"]["rows"] == [
        {"instances": 1, "steps_per_s_median": 5521.9}]
