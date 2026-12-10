"""S2-B2 阶段 1 校准抽样 + 定档决策（§3.1）。"""
from __future__ import annotations

from scripts.track.s2b2 import calibration as CAL


def test_sample_valid_and_covers_spectrum():
    assert CAL.validate_sample() == []
    assert len(CAL.CALIBRATION_SAMPLE) == 6
    assert set(CAL.CALIBRATION_SAMPLE.values()) == set(CAL.REQUIRED_ROLES)


def test_decision_bands():
    assert CAL.decision_from_calibration(1.0)["band"] == "upgrade"
    assert CAL.decision_from_calibration(0.8)["band"] == "upgrade"
    assert CAL.decision_from_calibration(0.85, upgrade_already_done=True)["band"] == "incumbent_strong"
    assert CAL.decision_from_calibration(0.6)["band"] == "build"
    assert CAL.decision_from_calibration(0.5)["band"] == "build"
    assert CAL.decision_from_calibration(0.7)["band"] == "dual_trial"


def test_summarize_calibration():
    results = [
        {"qid": "Q7", "first_pass": True, "failure_class": None},
        {"qid": "Q10", "first_pass": True, "failure_class": None},
        {"qid": "Q9", "first_pass": False, "failure_class": "OBJECTIVE_UNMET"},
        {"qid": "Q11", "first_pass": False, "failure_class": "CLAIM_UNSUPPORTED"},
        {"qid": "Q1", "first_pass": False, "failure_class": "EXPERIMENT_DESIGN_FLAWED"},
        {"qid": "Q3", "first_pass": True, "failure_class": None},
    ]
    s = CAL.summarize_calibration(results)
    assert s["n"] == 6 and s["first_pass_count"] == 3
    assert s["first_pass_rate"] == 0.5
    assert s["decision"]["band"] == "build"
    assert s["failure_classes"]["OBJECTIVE_UNMET"] == 1
