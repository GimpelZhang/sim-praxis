"""S2f AC-03..06：触觉剪切宿主实证——三角色判词、NC 非退化、复跑一致。"""
from __future__ import annotations

from orchestrator.track import tactile_shear_study as T


def test_full_study_roles_and_verdicts():
    s = T.full_study()
    st = s["studies"]
    assert set(st) == {"study:normal_force", "study:shear_force",
                       "study:spatial_distribution", "study:negative_control"}
    assert st["study:normal_force"]["verdict"] == "SUPPORTED"
    assert st["study:shear_force"]["verdict"] == "SUPPORTED"
    assert st["study:shear_force"]["verdict_high"] == "SUPPORTED"
    assert st["study:shear_force"]["levels_distinguishable"] is True
    assert st["study:spatial_distribution"]["verdict"] == "SUPPORTED"


def test_negative_controls_subthreshold_and_nondegenerate():
    nc = T.full_study()["studies"]["study:negative_control"]
    assert nc["normal_mass_0.5pct"]["verdict"] == "SUPPORTED"
    assert nc["shear_small_force_0.03n"]["verdict"] == "SUPPORTED"
    # 剪切 NC 的 CI 必须非退化（block 间变差来自质量 nuisance）
    assert nc["shear_small_force_0.03n"]["non_degenerate"] is True
    lo, hi = nc["shear_small_force_0.03n"]["ci"]
    assert lo < hi


def test_independent_rerun_zero_diffs():
    assert T.full_study()["independent_rerun"]["n_diffs"] == 0
