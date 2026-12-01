"""R2 宿主 study 的判词逻辑（合成数据；不跑仿真）。"""
from __future__ import annotations

from orchestrator.track import r2_digital_twin_study as TW
from orchestrator.track import r2_ice_dr_study as ICE
from orchestrator.track import r2_soft_overhang_study as SOFT


def _soft_blocks(n=8, narrow=0.045, wide=0.035, sub=0.0453, sens=0.068):
    def rows(v, off_slope=0.0):
        return [{"seed": i, "sag_max_m": v + 1e-6 * i + off_slope * i,
                 "finite": True,
                 "n_vertices": 144,
                 "median_step_s": 0.001, "steps_per_s": 1000.0,
                 "jitter_m": 0.0} for i in range(n)]
    return {"narrow": rows(narrow), "wide": rows(wide),
            "subthreshold": rows(sub, 1e-7), "sensitivity": rows(sens, -1e-7)}


def test_soft_overhang_ready_and_verdicts():
    out = SOFT.judge({"blocks": _soft_blocks(), "peak_mem_bytes": 1})
    assert out["studies"]["study:deformation_validity"]["verdict"] == "SUPPORTED"
    assert out["studies"]["study:overhang_effect"]["verdict"] == "SUPPORTED"
    assert out["studies"]["study:negative_control"]["verdict"] == "SUPPORTED"
    assert out["studies"]["study:sensitivity_calibration"]["verdict"] == "SUPPORTED"
    assert out["design_ready"] is True
    assert out["studies"]["study:negative_control"]["non_degenerate"] is True


def test_soft_overhang_nc_degenerate_refused():
    # 亚阈扰动大到超过 5 mm 等效带 → NC 不成立 → design_not_ready
    out = SOFT.judge({"blocks": _soft_blocks(sub=0.053), "peak_mem_bytes": 1})
    assert out["studies"]["study:negative_control"]["verdict"] != "SUPPORTED"
    assert out["design_ready"] is False


def _ice_cond(mu, d, n=8):
    sd = 0.001
    return {"mu": mu, "n": n, "dist_mean_m": d,
            "dist_ci95_m": [d - sd, d + sd], "dist_sd_m": sd,
            "rows": [{"mu": mu, "seed": i, "dist_m": d} for i in range(n)]}


def test_ice_dr_ready_and_extrapolation():
    k = 0.05097
    dr = [_ice_cond(mu, k / mu) for mu in ICE._dr_samples()]
    study = {"conditions": {
        "nominal": _ice_cond(0.8, k / 0.8), "ice": _ice_cond(0.05, k / 0.05),
        "oil": _ice_cond(0.2, k / 0.2), "nc_sub": _ice_cond(ICE.NC_SUB_MU, k / ICE.NC_SUB_MU),
        "sensitivity": _ice_cond(ICE.SENS_MU, k / ICE.SENS_MU)}, "dr_samples": dr}
    out = ICE.judge(study)
    assert out["studies"]["study:dr_effect"]["verdict"] == "SUPPORTED"
    assert out["studies"]["study:dr_extrapolation"]["verdict"] == "SUPPORTED"
    assert out["studies"]["study:negative_control"]["verdict"] == "SUPPORTED"
    assert out["design_ready"] is True


def test_ice_dr_extrapolation_fails_when_law_wrong():
    k = 0.05097
    dr = [_ice_cond(mu, k / mu) for mu in ICE._dr_samples()]
    study = {"conditions": {
        "nominal": _ice_cond(0.8, k / 0.8), "ice": _ice_cond(0.05, k / 0.05),
        "oil": _ice_cond(0.2, 3 * k / 0.2),
        "nc_sub": _ice_cond(ICE.NC_SUB_MU, k / ICE.NC_SUB_MU),
        "sensitivity": _ice_cond(ICE.SENS_MU, k / ICE.SENS_MU)}, "dr_samples": dr}
    out = ICE.judge(study)
    assert out["studies"]["study:dr_extrapolation"]["verdict"] == "REFUTED"
    assert out["design_ready"] is False


def _tw_rows(n=8, speedup=(1.0, 20.0, 60.0)):
    return [{"instances": c, "reps": 5, "steps_per_s_median": s,
             "steps_per_s_min": s * 0.9, "steps_per_s_max": s * 1.1,
             "range": s * 0.2, "speedup_vs_1": s / speedup[0],
             "efficiency": (s / speedup[0]) / c,
             "trials": [{"per_instance": [{"qpos": [0.0], "hash": "h"}] * c}] * 5}
            for c, s in zip(TW.COUNTS, speedup)]


def test_twin_ready_with_repeats_and_nc():
    study = {"rows": _tw_rows(),
             "consistency": [{"instances": c, "checked": [0], "n_diffs": 0}
                             for c in TW.COUNTS],
             "sync_protocol_nc": {"band": TW.BAND, "sub_delta": TW.SUB_DELTA,
                                  "sens_delta": TW.SENS_DELTA,
                                  "sub_accepted": True, "sens_rejected": True,
                                  "non_degenerate": True, "verdict": "SUPPORTED"}}
    out = TW.judge(study)
    assert out["design_ready"] is True
    assert out["studies"]["study:scaling_performance"]["verdict"] == "SUPPORTED"
    assert out["studies"]["study:state_consistency"]["n_diffs"] == 0


def test_twin_refuses_when_no_speedup():
    rows = _tw_rows(speedup=(1.0, 1.0, 1.0))
    study = {"rows": rows,
             "consistency": [{"instances": c, "checked": [0], "n_diffs": 0}
                             for c in TW.COUNTS],
             "sync_protocol_nc": {"sub_accepted": True, "sens_rejected": True,
                                  "non_degenerate": True, "verdict": "SUPPORTED"}}
    out = TW.judge(study)
    assert out["design_ready"] is False


def test_perturb_check_band():
    ref = [0.2] * 7 + [0.0] * 7
    nc = TW._perturb_check(ref)
    assert nc["sub_accepted"] is True and nc["sens_rejected"] is True
    assert nc["non_degenerate"] is True


def test_closure_check_empty_env_reports_lock_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_R2_ROOT", str(tmp_path / "rsi_r2"))
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
    from scripts.verification import check_r2_closure as C
    rep = C.check()
    assert "LOCK:LOCK_MISSING" in rep["problems"]
    assert rep["baseline"]["n_valid"] == 0
