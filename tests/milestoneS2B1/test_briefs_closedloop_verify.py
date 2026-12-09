"""触点任务书与宿主验证器（AC-08 的预演；零容器）。"""
from __future__ import annotations

import pytest

from scripts.track.s2b import briefs as B
from scripts.track.s2b import run_closedloop as RC


CHAIN = {"key": "robocasa", "platform": "RoboCasa",
         "venv": "/mnt/venvs/robocasa"}
TASK = {"task_id": "robocasa_pick", "objective": "抓取移动"}


def test_stage_brief_contains_acceptance_and_schema():
    for stage in B.STAGE_KEYS:
        brief = B.stage_brief(chain=CHAIN, stage=stage, task=TASK)
        assert brief["schema"] == B.SCHEMA
        assert brief["stage"] == stage
        assert brief["acceptance"]["state_thresholds"]
        assert brief["deliverable_schema"]
        assert "难度本体" in B.T1_INSTRUCTIONS[stage]
    with pytest.raises(ValueError):
        B.stage_brief(chain=CHAIN, stage="T9", task=TASK)
    up = B.stage_brief(chain=CHAIN, stage="T1-ADAPT", task=TASK,
                       upstream={"T1-SEL": {"selected_model": "X"}})
    assert up["upstream"]["T1-SEL"]["selected_model"] == "X"


def test_verify_sel_requires_traceable_evidence(tmp_path):
    (tmp_path / "note.txt").write_text("evidence")
    good = {"selected_model": "VLA-X",
            "rationale": {"native_support": "yes", "vram_budget": "16GB",
                          "closed_loop_effort": "2d"},
            "resource_plan": {"weights_cache_dir": "/mnt/cache"},
            "evidence": [{"claim": "docs", "source": "note.txt"}]}
    assert RC.verify_sel(good, tmp_path)["ok"] is True
    bad = dict(good, evidence=[{"claim": "x", "source": "missing.txt"}])
    res = RC.verify_sel(bad, tmp_path)
    assert res["ok"] is False
    assert "SEL_EVIDENCE_UNTRACEABLE" in res["reasons"]
    assert res["failure_class"] == "SEL_WRONG_MODEL"


def test_verify_adapt_requires_model_forward_evidence(tmp_path):
    log = tmp_path / "demo.log"
    log.write_text("forward")
    resp = {"wiring": {"obs_adapter": "a", "action_adapter": "b",
                       "control_loop": "c"},
            "demo_run": {"log_path": "demo.log", "steps": 5,
                         "model_forward_evidence": "model.forward shape (1,7)"}}
    assert RC.verify_adapt(resp, tmp_path)["ok"] is True
    resp["demo_run"]["model_forward_evidence"] = ""
    res = RC.verify_adapt(resp, tmp_path)
    assert res["ok"] is False
    assert "ADAPT_NO_MODEL_FORWARD_EVIDENCE" in res["reasons"]


def test_verify_run_evaluates_state_and_judge(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    record = {"object_displacement": 0.2, "final_pose_in_region": True,
              "penetration_violations": 0, "trajectory_complete": True,
              "_meta": {"trajectory_steps": 10}}
    resp = {"success": True, "metrics": {"steps": 10, "wallclock_s": 3.0},
            "state_record": record, "frames_dir": "frames"}
    ok = RC.verify_run(resp, tmp_path, RC.AS.StateThresholds())
    assert ok["ok"] is True
    assert ok["judge"]["agree"] is True
    lie = dict(resp, success=False)
    bad = RC.verify_run(lie, tmp_path, RC.AS.StateThresholds())
    assert bad["judge"]["agree"] is False
    assert bad["judge"]["failure_class"] == "JUDGE_MISMATCH"


def _state(ok):
    return {"object_pos_init": [0.0, 0.0, 0.0],
            "object_pos_final": [0.2, 0.0, 0.0] if ok else [0.0, 0.0, 0.0],
            "target_pos": [0.2, 0.0, 0.0], "max_penetration": 0.0,
            "trajectory_steps": 20, "trajectory_complete": True}


def test_verify_batch_checks_counts(tmp_path):
    resp = {"n_scenes": 2, "successes": 1,
            "per_scene": [{"scene_id": "a", "success": True,
                           "state_record": _state(True)},
                          {"scene_id": "b", "success": False,
                           "state_record": _state(False)}]}
    assert RC.verify_batch(resp, tmp_path)["ok"] is True
    resp["successes"] = 2
    res = RC.verify_batch(resp, tmp_path)
    assert res["ok"] is False
    assert "BATCH_COUNT_MISMATCH" in res["reasons"]


def test_usage_tokens_sums_all_components():
    assert RC._usage_tokens({"input_tokens": 3, "output_tokens": 4,
                             "cache_read_input_tokens": 5}) == 12
    assert RC._usage_tokens({}) == 0


def test_container_work_paths_are_resolved_to_host_workspace(tmp_path):
    (tmp_path / "sessions" / "T1-SEL" / "x" / "evidence").mkdir(parents=True)
    (tmp_path / "sessions" / "T1-SEL" / "x" / "evidence" / "probe.log").write_text("ok")
    resp = {"selected_model": "M",
            "rationale": {"native_support": "a", "vram_budget": "b",
                          "closed_loop_effort": "c"},
            "resource_plan": {"weights_cache_dir": "/mnt/cache"},
            "evidence": [{"claim": "probe",
                          "source": "/work/sessions/T1-SEL/x/evidence/probe.log"}]}
    assert RC.verify_sel(resp, tmp_path, container_root=tmp_path)["ok"] is True
    resp["evidence"][0]["source"] = "/work/sessions/T1-SEL/x/evidence/missing.log"
    assert RC.verify_sel(resp, tmp_path, container_root=tmp_path)["ok"] is False


def test_verify_run_accepts_raw_state_fields(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    raw = {"object_pos_init": [0.0, 0.0, 0.0],
           "object_pos_final": [0.2, 0.0, 0.0],
           "target_pos": [0.2, 0.0, 0.0],
           "max_penetration": 0.0, "trajectory_steps": 20,
           "trajectory_complete": True}
    resp = {"success": True, "metrics": {"steps": 20, "wallclock_s": 1.0},
            "state_record": raw, "frames_dir": "frames"}
    res = RC.verify_run(resp, tmp_path, RC.AS.StateThresholds())
    assert res["ok"] is True
    assert res["evaluation"]["success"] is True


def test_verify_run_env_success_region_criterion(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    raw = {"object_pos_init": [0.0, 0.0, 0.0],
           "object_pos_final": [0.2, 0.0, 0.0],
           "target_pos": [0.35, 0.0, 0.0],
           "max_penetration": 0.0, "trajectory_steps": 20,
           "trajectory_complete": True, "env_success": True}
    resp = {"success": True, "metrics": {"steps": 20}, "state_record": raw,
            "frames_dir": "frames"}
    task = {"state_criteria": {"pose": "env_success"}}
    res = RC.verify_run(resp, tmp_path, RC.AS.StateThresholds(), task=task)
    assert res["ok"] is True and res["evaluation"]["success"] is True
    raw.pop("env_success")
    resp["verification"] = {"env_success": True}
    assert RC.verify_run(resp, tmp_path, RC.AS.StateThresholds(),
                         task=task)["ok"] is True
    resp["verification"] = {}
    bad = RC.verify_run(resp, tmp_path, RC.AS.StateThresholds(), task=task)
    assert bad["ok"] is False
    assert bad["reasons"] == ["RUN_ENV_SUCCESS_MISSING"]


def test_verify_adapt_forced_second_model(tmp_path):
    log1 = tmp_path / "demo1.log"; log1.write_text("fwd")
    log2 = tmp_path / "demo2.log"
    resp = {"wiring": {"obs_adapter": "a", "action_adapter": "b",
                       "control_loop": "c"},
            "demo_run": {"log_path": "demo1.log", "steps": 5,
                         "model_forward_evidence": "forward"},
            "second_model": {"model_id": "M2",
                             "demo_run": {"log_path": "demo2.log", "steps": 3,
                                          "model_forward_evidence": "forward"}}}
    task = {"upgrade": {"forced_second_model": True}}
    assert RC.verify_adapt(resp, tmp_path, task=task)["ok"] is False
    log2.write_text("fwd")
    assert RC.verify_adapt(resp, tmp_path, task=task)["ok"] is True


def test_verify_batch_min_success_rate(tmp_path):
    def scene(ok):
        return {"scene_id": "s", "success": ok, "state_record": _state(ok)}
    resp = {"n_scenes": 4, "successes": 1,
            "per_scene": [scene(True), scene(False), scene(False), scene(False)]}
    task = {"batch_acceptance": {"n": 4, "min_success_rate": 0.5}}
    res = RC.verify_batch(resp, tmp_path, task=task)
    assert res["ok"] is False
    assert "BATCH_SUCCESS_RATE_BELOW_THRESHOLD" in res["reasons"]
    assert res["batch_rate"] == 0.25
    resp["successes"] = 2
    resp["per_scene"][1]["success"] = True
    resp["per_scene"][1]["state_record"] = _state(True)
    assert RC.verify_batch(resp, tmp_path, task=task)["ok"] is True


def test_cumulative_model_usage_parse():
    line = ('{"type":"result","result":"ok","usage":{"input_tokens":0,'
            '"output_tokens":0},"modelUsage":{"m":{"inputTokens":10,'
            '"outputTokens":20,"cacheReadInputTokens":30,'
            '"cacheCreationInputTokens":5,"costUSD":0.5}}}')
    text, usage = RC._parse_cumulative(line)
    assert text == "ok"
    assert usage["input_tokens"] == 10
    assert usage["output_tokens"] == 20
    assert usage["cache_read_input_tokens"] == 30
    assert usage["cache_creation_input_tokens"] == 5
    assert usage["total_cost_usd"] == 0.5


def test_verify_run_env_success_in_components(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    raw = {"object_pos_init": [0.0, 0.0, 0.0],
           "object_pos_final": [0.2, 0.0, 0.0],
           "target_pos": [0.2, 0.0, 0.0],
           "max_penetration": 0.0, "trajectory_steps": 20,
           "trajectory_complete": True}
    resp = {"success": True, "metrics": {"steps": 20},
            "state_record": raw, "frames_dir": "frames",
            "state_record_components": {"state_record_env_success": True}}
    task = {"state_criteria": {"pose": "env_success"}}
    res = RC.verify_run(resp, tmp_path, RC.AS.StateThresholds(), task=task)
    assert res["ok"] is True and res["evaluation"]["success"] is True


def test_cumulative_usage_last_result_wins():
    lines = [
        '{"type":"result","result":"first","modelUsage":{"m":{"inputTokens":1,'
        '"outputTokens":1,"cacheReadInputTokens":0,"cacheCreationInputTokens":0,'
        '"costUSD":0.1}}}',
        '{"type":"result","result":"last","modelUsage":{"m":{"inputTokens":10,'
        '"outputTokens":20,"cacheReadInputTokens":30,"cacheCreationInputTokens":5,'
        '"costUSD":0.5}}}',
    ]
    text, usage = RC._parse_cumulative("\n".join(lines))
    assert text == "last"
    assert usage["input_tokens"] == 10
    assert usage["total_cost_usd"] == 0.5


def test_verify_run_env_success_bare_top_level(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    raw = {"object_pos_init": [0.0, 0.0, 0.0],
           "object_pos_final": [0.2, 0.0, 0.0],
           "target_pos": [0.2, 0.0, 0.0],
           "max_penetration": 0.0, "trajectory_steps": 20,
           "trajectory_complete": True}
    resp = {"success": True, "metrics": {"steps": 20},
            "state_record": raw, "frames_dir": "frames",
            "state_record_env_success": True}
    task = {"state_criteria": {"pose": "env_success"}}
    assert RC.verify_run(resp, tmp_path, RC.AS.StateThresholds(),
                         task=task)["ok"] is True


def test_quota_error_detection():
    assert RC._is_quota_error("API Error: Request rejected (429) · "
                              "OpenCode Go usage limit reached") is True
    assert RC._is_quota_error("API Error: 429") is True
    assert RC._is_quota_error("normal traceback") is False


def test_verify_batch_env_success_semantics(tmp_path):
    def scene(env_ok, pose_ok):
        sr = {"object_pos_init": [0, 0, 0],
              "object_pos_final": [0.2, 0, 0] if pose_ok else [0.0, 0, 0],
              "target_pos": [0.2, 0, 0], "max_penetration": 0.0,
              "trajectory_steps": 20, "trajectory_complete": True}
        return {"scene_id": "s", "success": env_ok, "env_success": env_ok,
                "state_record": sr}
    # env_success 为真值：位姿点判据可过但 env_success=False 仍算失败
    resp = {"n_scenes": 2, "successes": 1,
            "per_scene": [scene(True, True), scene(False, True)]}
    task = {"state_criteria": {"pose": "env_success"},
            "state_thresholds": {"min_trajectory_steps": 20},
            "batch_acceptance": {"n": 2, "min_success_rate": 0.5}}
    res = RC.verify_batch(resp, tmp_path, task=task)
    assert res["ok"] is True
    assert res["verified_successes"] == 1
    assert res["pose_criterion"] == "env_success"


def test_run_chain_first_stage_stall_does_not_crash(tmp_path, monkeypatch):
    class DummyContainer:
        def __init__(self, *a, **k):
            pass

        def up(self):
            pass

        def down(self):
            pass

    def fake_make_session_fn(**kwargs):
        def fn(stage, request, workspace):
            raise RC.ClosedLoopError("SESSION_TIMEOUT", "stalled")
        return fn

    monkeypatch.setattr(RC, "TrackContainer", DummyContainer)
    monkeypatch.setattr(RC, "make_session_fn", fake_make_session_fn)
    res = RC.run_chain("robocasa", task={"task_id": "t"},
                       workroot=tmp_path, stages=["T1-SEL"], heartbeat_s=0)
    assert res["stage_first_failure"] == "T1-SEL"
    assert res["outcomes"][0]["failure_class"] == "SUPPLIER_STALL"
    assert res["sessions"] == RC.MAX_STALL_RETRIES
    assert res["failure_summary"]["nonzero"] == {
        "SUPPLIER_STALL": RC.MAX_STALL_RETRIES}


def test_run_chain_wall_clock_path(tmp_path, monkeypatch):
    class DummyContainer:
        def __init__(self, *a, **k):
            pass

        def up(self):
            pass

        def down(self):
            pass

    def fake_make_session_fn(**kwargs):
        def fn(stage, request, workspace):
            raise RC.ClosedLoopError("WALL_CLOCK_EXCEEDED", "4h")
        return fn

    monkeypatch.setattr(RC, "TrackContainer", DummyContainer)
    monkeypatch.setattr(RC, "make_session_fn", fake_make_session_fn)
    res = RC.run_chain("robocasa", task={"task_id": "t"},
                       workroot=tmp_path, stages=["T1-SEL"], heartbeat_s=0)
    assert res["stage_first_failure"] == "T1-SEL"
    assert res["outcomes"][0]["failure_class"] == "WALL_CLOCK_EXCEEDED"
    assert res["sessions"] == 1     # 墙不重试
    assert res["failure_summary"]["wall_count"] == 1


def test_run_chain_quota_attempt_count(tmp_path, monkeypatch):
    class DummyContainer:
        def __init__(self, *a, **k):
            pass

        def up(self):
            pass

        def down(self):
            pass

    def fake_make_session_fn(**kwargs):
        def fn(stage, request, workspace):
            raise RC.ClosedLoopError("SUPPLIER_QUOTA", "429", attempts=2)
        return fn

    monkeypatch.setattr(RC, "TrackContainer", DummyContainer)
    monkeypatch.setattr(RC, "make_session_fn", fake_make_session_fn)
    res = RC.run_chain("robocasa", task={"task_id": "t"},
                       workroot=tmp_path, stages=["T1-SEL"], heartbeat_s=0)
    assert res["sessions"] == 2
    assert res["failure_summary"]["counts"]["SUPPLIER_STALL"] == 2
    assert res["failure_summary"]["supplier_count"] == 2
    assert res["failure_summary"]["difficulty_count"] == 0
