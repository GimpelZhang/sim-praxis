"""验收四层①：状态判据纯函数（AC-02/AC-04）。"""
from __future__ import annotations

import pytest

from scripts.track.s2b import acceptance_state as AS


def test_build_record_four_fields_and_meta():
    rec = AS.build_record(initial_position=[0, 0, 0],
                          final_position=[0.2, 0, 0],
                          target_position=[0.2, 0, 0],
                          max_penetration=0.001,
                          trajectory_steps=10,
                          trajectory_complete=True)
    assert set(AS.RECORD_KEYS) <= set(rec)
    assert rec["object_displacement"] == pytest.approx(0.2)
    assert rec["final_pose_in_region"] is True
    assert rec["penetration_violations"] == 0
    assert rec["trajectory_complete"] is True
    assert rec["_meta"]["trajectory_steps"] == 10


def test_evaluate_rejects_displacement_below_threshold():
    rec = AS.build_record(initial_position=[0, 0, 0],
                          final_position=[0.01, 0, 0],
                          target_position=[0.01, 0, 0],
                          max_penetration=0.0, trajectory_steps=3,
                          trajectory_complete=True)
    ev = AS.evaluate(rec)
    assert ev["success"] is False
    assert ev["checks"]["displacement_ok"] is False
    assert ev["checks"]["pose_ok"] is True


def test_evaluate_penetration_and_trajectory():
    rec = AS.build_record(initial_position=[0, 0, 0],
                          final_position=[0.2, 0, 0],
                          target_position=[0.2, 0, 0],
                          max_penetration=0.02, trajectory_steps=0,
                          trajectory_complete=False)
    ev = AS.evaluate(rec)
    assert ev["checks"]["penetration_ok"] is False
    assert ev["checks"]["trajectory_ok"] is False
    assert ev["success"] is False


def test_evaluate_missing_key_fails_closed():
    with pytest.raises(ValueError):
        AS.evaluate({"object_displacement": 1.0})


def test_threshold_override_changes_verdict():
    rec = AS.build_record(initial_position=[0, 0, 0],
                          final_position=[0.06, 0, 0],
                          target_position=[0.06, 0, 0],
                          max_penetration=0.0, trajectory_steps=2,
                          trajectory_complete=True)
    assert AS.evaluate(rec)["success"] is True
    strict = AS.StateThresholds(min_displacement=0.1)
    assert AS.evaluate(rec, strict)["success"] is False


def test_agreement_and_judge_accuracy():
    ok = AS.evaluate(AS.build_record(
        initial_position=[0, 0, 0], final_position=[0.2, 0, 0],
        target_position=[0.2, 0, 0], max_penetration=0.0,
        trajectory_steps=5, trajectory_complete=True))
    agree = AS.agreement(True, ok)
    mismatch = AS.agreement(False, ok)
    assert agree["agree"] is True and agree["failure_class"] is None
    assert mismatch["agree"] is False
    assert mismatch["failure_class"] == "JUDGE_MISMATCH"
    acc = AS.judge_accuracy([agree, mismatch])
    assert acc == {"schema": AS.SCHEMA, "n": 2, "agree": 1, "rate": 0.5}


def test_judge_accuracy_empty_is_none_not_zero():
    acc = AS.judge_accuracy([])
    assert acc["n"] == 0 and acc["rate"] is None
