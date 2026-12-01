"""S2g I-26 回归：交给 actor 的宿主证据面必须完整（不得被字段白名单滤空）。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track import run_fluid as RF  # noqa: E402


def _study_doc() -> dict:
    return {
        "scenario": {"kind": "dam_break_rigid_paddle", "note": "x"},
        "studies": {
            "study:fluid_dynamics": {"metric": "front_advance_m", "verdict": "SUPPORTED",
                                     "per_level": {"h_0.10": {"estimate": 0.048}}},
            "study:negative_control": {
                "no_fluid": {"estimate": 0.0, "ci": [0.0, 0.0], "verdict": "SUPPORTED",
                             "coverage": {"metric": "paddle_dx_m",
                                          "not_covered": ["front_advance_m"]}},
                "subthreshold_load_perturbation": {"estimate": 0.0018,
                                                   "ci": [0.0013, 0.0023],
                                                   "verdict": "SUPPORTED",
                                                   "non_degenerate": True}},
            "study:cross_backend": {"ok": True, "max_abs_dx_diff_m": 0.00185,
                                    "verdicts_equal": True,
                                    "delta_margins": {"front": {"margin_m": 0.017}}},
        },
        "reproducibility": {"scientific_backend": "cpu"},
        "environment": {"gpu": "A800"},
    }


def test_host_study_payload_keeps_negative_control():
    payload = RF._host_study_payload(_study_doc())
    nc = payload["studies"]["study:negative_control"]
    assert nc["no_fluid"]["coverage"]["not_covered"] == ["front_advance_m"]
    assert nc["subthreshold_load_perturbation"]["non_degenerate"] is True


def test_host_study_payload_keeps_cross_backend():
    payload = RF._host_study_payload(_study_doc())
    cb = payload["studies"]["study:cross_backend"]
    assert cb["ok"] is True and cb["max_abs_dx_diff_m"] == 0.00185
    assert cb["delta_margins"]["front"]["margin_m"] == 0.017


def test_host_study_payload_keeps_reproducibility_and_env():
    payload = RF._host_study_payload(_study_doc())
    assert payload["reproducibility"]["scientific_backend"] == "cpu"
    assert payload["environment"]["gpu"] == "A800"
    assert payload["scenario"]["kind"] == "dam_break_rigid_paddle"
