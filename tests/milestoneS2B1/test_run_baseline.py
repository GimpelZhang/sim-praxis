"""阶段 4 基线汇总与宿主复算抽样（纯函数）。"""
from __future__ import annotations

import json

from scripts.track.s2b import run_baseline as RB


def _result():
    return {
        "chain": "robocasa", "stages": ["T1-SEL", "T1-ADAPT", "T1-RUN", "T1-BATCH"],
        "first_attempt": False, "stage_first_failure": "T1-RUN",
        "sessions": 6, "tokens": 1000, "cost_usd": 1.5,
        "outcomes": [
            {"stage": "T1-SEL", "ok": True, "repairs": 0, "attempts_detail": [],
             "judge": None, "session_rc": 0},
            {"stage": "T1-ADAPT", "ok": True, "repairs": 1, "session_rc": 0,
             "attempts_detail": [{"attempt": 1, "ok": False,
                                  "failure_class": "ADAPT_CRASH"},
                                 {"attempt": 2, "ok": True,
                                  "failure_class": None}], "judge": None},
            {"stage": "T1-RUN", "ok": False, "repairs": 2, "session_rc": 0,
             "attempts_detail": [{"attempt": 1, "ok": False,
                                  "failure_class": "OBJECTIVE_UNMET"}],
             "judge": {"agree": False, "failure_class": "JUDGE_MISMATCH"}},
            {"stage": "T1-BATCH", "ok": False, "repairs": 0,
             "attempts_detail": [], "judge": None},
        ],
    }


def test_summarize_result_fields():
    task = {"task_id": "t", "chain": "robocasa", "difficulty_band": "hard"}
    out = RB.summarize_result(task, _result())
    assert out["first_attempt"] is False
    assert out["stage_first_failure"] == "T1-RUN"
    assert out["sessions"] == 6 and out["tokens"] == 1000
    assert out["avoidable_retries"] == 3
    assert out["failure_summary"]["nonzero"] == {"ADAPT_CRASH": 1,
                                                 "OBJECTIVE_UNMET": 1}
    assert out["judge_accuracy"]["n"] == 1
    assert out["judge_accuracy"]["agree"] == 0
    assert out["state"] == "FAILED"


def test_host_rerun_recomputes_scenes(tmp_path):
    scene_ok = {"scene_id": "a", "success": True,
                "state_record": {"object_pos_init": [0, 0, 0],
                                 "object_pos_final": [0.2, 0, 0],
                                 "target_pos": [0.2, 0, 0],
                                 "max_penetration": 0.0,
                                 "trajectory_steps": 20,
                                 "trajectory_complete": True}}
    scene_bad = {"scene_id": "b", "success": True,
                 "state_record": {"object_pos_init": [0, 0, 0],
                                  "object_pos_final": [0.0, 0, 0],
                                  "target_pos": [0.2, 0, 0],
                                  "max_penetration": 0.0,
                                  "trajectory_steps": 20,
                                  "trajectory_complete": True}}
    doc = {"per_scene": [scene_ok, scene_bad]}
    (tmp_path / "T1-BATCH_response_a1.json").write_text(json.dumps(doc))
    task = {"task_id": "t", "state_thresholds": {"min_trajectory_steps": 20}}
    out = RB.host_rerun(task, tmp_path, full=True)
    assert out["available"] is True
    assert out["n_checked"] == 2
    assert out["recomputed_successes"] == 1
    assert out["actor_successes"] == 2
    assert out["mismatches"] == 1
    assert out["agreement"] is False


def test_supplier_stall_maps_blocked():
    res = _result()
    res["outcomes"] = [{"stage": "T1-SEL", "ok": False, "repairs": 0,
                        "failure_class": "SUPPLIER_STALL",
                        "attempts_detail": [], "judge": None}]
    res["stage_first_failure"] = "T1-SEL"
    res["failure_summary"] = {"instrument_count": 0, "counts": {
        "SUPPLIER_STALL": 1}, "nonzero": {"SUPPLIER_STALL": 1}}
    out = RB.summarize_result({"task_id": "t", "chain": "c"}, res)
    assert out["state"] == "BLOCKED_SUPPLIER"
    assert out["instrument_blocked"] is False


def test_instrument_maps_blocked_instrument():
    res = _result()
    res["failure_summary"] = {"instrument_count": 1, "counts": {
        "HARNESS_BUG": 1}, "nonzero": {"HARNESS_BUG": 1}}
    out = RB.summarize_result({"task_id": "t", "chain": "c"}, res)
    assert out["state"] == "BLOCKED_INSTRUMENT"
    assert out["instrument_blocked"] is True


def test_host_rerun_marks_criteria_recompute(tmp_path):
    doc = {"per_scene": [{"scene_id": "a", "success": True,
                          "state_record": {"object_pos_init": [0, 0, 0],
                                           "object_pos_final": [0.2, 0, 0],
                                           "target_pos": [0.2, 0, 0],
                                           "max_penetration": 0.0,
                                           "trajectory_steps": 20,
                                           "trajectory_complete": True}}]}
    (tmp_path / "T1-BATCH_response_a1.json").write_text(json.dumps(doc))
    out = RB.host_rerun({"task_id": "t"}, tmp_path, full=True)
    assert out["criteria_recompute"] is True
    assert out["independent_state_rerun"] is False


def test_plausibility_gate():
    ok = {"state_record": {"object_pos_init": [0, 0, 0],
                           "object_pos_final": [0.2, 0, 0],
                           "trajectory_steps": 100}}
    assert RB.plausibility_check(ok)["ok"] is True
    over = {"state_record": {"object_pos_init": [0, 0, 0],
                             "object_pos_final": [5.0, 0, 0],
                             "trajectory_steps": 10}}
    res = RB.plausibility_check(over)
    assert res["ok"] is False
    assert res["reason"] == "DISPLACEMENT_OVER_CAP"
    nan = {"state_record": {"object_pos_init": [0, 0, float("nan")],
                            "object_pos_final": [0, 0, 0],
                            "trajectory_steps": 10}}
    assert RB.plausibility_check(nan)["reason"] == "NON_FINITE"


def test_summarize_wall_state():
    res = _result()
    res["outcomes"] = [{"stage": "T1-RUN", "ok": False, "repairs": 0,
                        "failure_class": "WALL_CLOCK_EXCEEDED",
                        "attempts_detail": [], "judge": None}]
    res["stage_first_failure"] = "T1-RUN"
    res["failure_summary"] = {"instrument_count": 0, "wall_count": 1,
                              "counts": {"WALL_CLOCK_EXCEEDED": 1},
                              "nonzero": {"WALL_CLOCK_EXCEEDED": 1}}
    out = RB.summarize_result({"task_id": "t", "chain": "c"}, res)
    assert out["state"] == "BLOCKED_WALL_CLOCK"
    assert out["wall_clock"] is True
    assert out["instrument_blocked"] is False
