"""S2f 阶段 3 仪器（2026-12-01 重设计）：软体垂坠实证的判词与最小真实冒烟。

旧配置（平铺布 + 载荷/重力）因接触饱和不可区分（I-25）；新配置为「刚性球托着软壳」
的垂坠，下沉由刚度×重力决定，两水平可区分。本测试覆盖：
1. 判词逻辑在合成 block 上的方向正确（含 NC 与灵敏度锚点）；
2. 不可区分 / 非有限时不得误判 DESIGN_READY；
3. 一次真实快速冒烟（300 步）确认壳可建、可步进、下沉为正。
"""
from __future__ import annotations

from orchestrator.track import soft_body_study as S


def _row(seed: int, *, sag: float, finite: bool = True) -> dict:
    return {"g": 0.0, "seed": seed, "jitter_m": S.jitter_for(seed),
            "sag_max_m": sag, "mean_z_m": -0.001, "finite": finite,
            "n_vertices": 144, "median_step_s": 2e-4, "steps_per_s": 5000.0}


def _blocks(*, sag_low: float = 0.022, sag_high: float = 0.050,
            sag_sub: float = 0.0222, sag_sens: float = 0.030,
            finite: bool = True) -> dict:
    nb = S.NB
    return {
        "low": [_row(s, sag=sag_low + 2e-4 * s, finite=finite) for s in range(nb)],
        "high": [_row(s, sag=sag_high + 2e-4 * s, finite=finite) for s in range(nb)],
        "subthreshold": [_row(s, sag=sag_sub + 5e-4 * s, finite=finite)
                         for s in range(nb)],
        "sensitivity": [_row(s, sag=sag_sens + 3e-4 * s, finite=finite)
                        for s in range(nb)],
    }


def test_design_ready_on_design_shaped_data():
    out = S.judge({"blocks": _blocks(), "peak_mem_bytes": 1024})
    s = out["studies"]
    assert s["study:deformation_validity"]["verdict"] == "SUPPORTED"
    assert s["study:levels_distinguishable"]["verdict"] == "SUPPORTED"
    assert s["study:negative_control"]["verdict"] == "SUPPORTED"
    assert s["study:negative_control"]["non_degenerate"] is True
    assert s["study:sensitivity_calibration"]["verdict"] == "SUPPORTED"
    assert s["study:realtime_performance"]["verdict"] == "MEASURED"
    assert out["design_ready"] is True


def test_levels_indistinguishable_is_not_ready():
    out = S.judge({"blocks": _blocks(sag_low=0.030, sag_high=0.0300001,
                                     sag_sub=0.030, sag_sens=0.030001),
                   "peak_mem_bytes": 0})
    assert out["studies"]["study:levels_distinguishable"]["verdict"] != "SUPPORTED"
    assert out["design_ready"] is False


def test_negative_control_detects_subthreshold_change():
    out = S.judge({"blocks": _blocks(sag_low=0.022, sag_sub=0.032),
                   "peak_mem_bytes": 0})
    assert out["studies"]["study:negative_control"]["verdict"] == "REFUTED"
    assert out["design_ready"] is False


def test_sensitivity_anchor_must_be_detectable():
    out = S.judge({"blocks": _blocks(sag_low=0.022, sag_sens=0.024),
                   "peak_mem_bytes": 0})
    assert out["studies"]["study:sensitivity_calibration"]["verdict"] != "SUPPORTED"
    assert out["design_ready"] is False


def test_non_finite_or_tiny_deformation_is_not_ready():
    out = S.judge({"blocks": _blocks(finite=False), "peak_mem_bytes": 0})
    assert out["design_ready"] is False
    out2 = S.judge({"blocks": _blocks(sag_low=0.005, sag_high=0.020,
                                      sag_sub=0.005, sag_sens=0.012),
                    "peak_mem_bytes": 0})
    assert out2["studies"]["study:deformation_validity"]["verdict"] != "SUPPORTED"
    assert out2["design_ready"] is False


def test_real_shell_smoke():
    """真实 MjSpec 壳：可建、可步进、下沉为正、有限（300 步快速冒烟）。"""
    row = S.run_once(g=S.G_LOW, seed=0, steps=300)
    assert row["finite"] is True
    assert row["n_vertices"] == S.COUNT * S.COUNT
    assert row["sag_max_m"] > 0.0
    assert row["steps_per_s"] > 0
