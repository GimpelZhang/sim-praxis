"""B3 T5 验收器正/负控与冻结口径离线测试。"""
from __future__ import annotations

from orchestrator.product.t5_verifier import (
    T5_CRITERIA, criteria_digest, hidden_scenarios, run_instrument_controls,
    validate_trajectory)


def test_instrument_controls_pass_and_digest_stable(tmp_path):
    out = run_instrument_controls(tmp_path / "t5_instrument")
    assert out["controls_ok"] is True
    assert out["criteria_digest"] == criteria_digest(T5_CRITERIA)
    assert out["checks"]["positive_control"]["accepted"] is True
    assert out["checks"]["positive_control"]["hidden_runs_ok"] == 8
    assert out["checks"]["positive_control"]["disturbance_ok"] == 2
    for k in ("negative_shuffled_control", "negative_feedback_disabled",
              "negative_forged_success"):
        assert out["checks"][k]["rejected"] is True, k


def test_forged_success_flag_ignored():
    scen = hidden_scenarios()[0]
    bad = {"schema": "simpraxis.product.t5_trajectory.v1", "scenario": scen,
           "success": True, "positions_m": [0.0] * 1501,
           "velocities_mps": [0.0] * 1501,
           "command_forces_n": [0.0] * 1500,
           "applied_forces_n": [0.0] * 1500}
    errs = validate_trajectory(bad, scen)
    assert errs, "forged success must be rejected"


def test_hidden_ranges_inside_frozen_standard():
    for s in hidden_scenarios():
        d = abs(s["initial_pos_m"] - s["target_m"])
        assert T5_CRITERIA["group_dist_min_m"] <= d <= T5_CRITERIA["group_dist_max_m"]
        assert abs(s["initial_vel_mps"]) <= T5_CRITERIA["group_init_vel_max_mps"]
