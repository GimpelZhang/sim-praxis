"""S2g 仪器：T2-5 流体参考正控的判词逻辑（不触 GPU、不联网）。

覆盖：
1. 参考正控判据在**合成数据**上按设计给出 SUPPORTED / 未就绪；
2. 两路对照（无流体、亚阈扰动）与**灵敏度锚点**各自的判词方向正确；
3. 性能角色是描述性 **MEASURED**（不以 >0 冒充实时/高效）；
4. 两水平不可区分、坐标非有限、前沿不推进时不得误判 DESIGN_READY；
5. 样本量 NB=8、抖动逐 seed 不同、判据常量与注释口径一致。
"""
from __future__ import annotations

from orchestrator.track import fluid_study as F


def _row(seed: int, *, dx: float, front: float, finite: bool = True,
         rtf: float = 0.35) -> dict:
    return {"seed": seed, "paddle_dx_m": dx, "paddle_dz_m": -0.005,
            "front_advance_m": front, "finite": finite,
            "realtime_ratio": rtf, "steps_per_s": 800.0, "n_particles": 1000,
            "wall_s": 1.9, "gpu": "synthetic", "genesis": "1.3.3",
            "torch": "synthetic", "jitter_m": F.jitter_for(seed)}


def _blocks(*, dx_low: float = 0.049, dx_high: float = 0.070,
            dx_sub: float = 0.050, dx_sens: float = 0.060, dx_nc: float = 0.0,
            front_low: float = 0.048, front_high: float = 0.178,
            finite: bool = True) -> dict:
    nb = F.NB
    out = {
        "low": [_row(s, dx=dx_low + 1e-4 * s, front=front_low, finite=finite)
                for s in range(nb)],
        "high": [_row(s, dx=dx_high + 1e-4 * s, front=front_high, finite=finite)
                 for s in range(nb)],
        "subthreshold": [_row(s, dx=dx_sub + 2e-4 * s, front=front_low, finite=finite)
                         for s in range(nb)],
        "sensitivity": [_row(s, dx=dx_sens + 1e-4 * s, front=front_low, finite=finite)
                        for s in range(nb)],
        "nc": [_row(s, dx=dx_nc, front=0.0, finite=finite) for s in range(nb)],
    }
    return out


def _study(**kw) -> dict:
    """study 文档：CPU block + GPU block（跨后端门用；默认两者一致）。"""
    blocks = _blocks(**kw)
    return {"blocks": blocks,
            "gpu_blocks": _blocks(**kw)}


def test_design_ready_on_design_shaped_data():
    out = F.judge(_study())
    s = out["studies"]
    assert s["study:fluid_dynamics"]["verdict"] == "SUPPORTED"
    assert s["study:rigid_fluid_coupling"]["verdict"] == "SUPPORTED"
    assert s["study:coupling_load_contrast"]["verdict"] == "SUPPORTED"
    assert s["study:negative_control"]["no_fluid"]["verdict"] == "SUPPORTED"
    nc = s["study:negative_control"]["subthreshold_load_perturbation"]
    assert nc["verdict"] == "SUPPORTED" and nc["non_degenerate"] is True
    assert s["study:sensitivity_calibration"]["verdict"] == "SUPPORTED"
    # 性能：描述性 MEASURED，不是 SUPPORTED（不得冒充实时/高效）
    assert s["study:performance"]["verdict"] == "MEASURED"
    assert out["design_ready"] is True
    assert out["gap_if_not_ready"] is None


def test_performance_is_descriptive_not_a_claim():
    out = F.judge(_study())
    perf = out["studies"]["study:performance"]
    assert perf["verdict"] == "MEASURED"
    # 数值口径由 gpu/cpu 两个子块如实给出（GPU 为主、CPU 为复现性参照）
    assert perf["gpu"]["median_realtime_ratio"] == 0.35
    assert perf["cpu"]["median_realtime_ratio"] == 0.35
    assert "timing_scope" in perf


def test_load_levels_indistinguishable_is_not_ready():
    out = F.judge(_study(dx_low=0.050, dx_high=0.050000001,
                           dx_sub=0.050, dx_sens=0.050001))
    assert out["studies"]["study:coupling_load_contrast"]["verdict"] != "SUPPORTED"
    assert out["design_ready"] is False
    assert out["gap_if_not_ready"]


def test_no_fluid_control_must_be_zero_and_covers_only_dx():
    out = F.judge(_study(dx_nc=0.005))
    nc = out["studies"]["study:negative_control"]["no_fluid"]
    assert nc["verdict"] == "REFUTED"
    assert nc["coverage"]["metric"] == "paddle_dx_m"
    assert nc["coverage"]["not_covered"] == ["front_advance_m"]
    assert out["design_ready"] is False


def test_subthreshold_perturbation_detects_false_load_dependence():
    # 亚阈扰动（+5% 高度）却让位移偏了 2 cm → 该对照失败
    out = F.judge(_study(dx_low=0.049, dx_sub=0.069))
    nc = out["studies"]["study:negative_control"]["subthreshold_load_perturbation"]
    assert nc["verdict"] == "REFUTED"
    assert out["design_ready"] is False


def test_sensitivity_anchor_must_be_detectable():
    # +50% 高度与低载位移差仅 2 mm（<5 mm 界）→ 灵敏度锚点失败，等效带空虚
    out = F.judge(_study(dx_low=0.049, dx_sens=0.051))
    assert out["studies"]["study:sensitivity_calibration"]["verdict"] != "SUPPORTED"
    assert out["design_ready"] is False


def test_non_finite_coordinates_block_design_ready():
    out = F.judge(_study(finite=False))
    assert out["design_ready"] is False
    assert out["studies"]["study:fluid_dynamics"]["all_finite"] is False


def test_front_advance_must_exceed_frozen_threshold():
    out = F.judge(_study(front_low=0.01, front_high=0.01))
    assert out["studies"]["study:fluid_dynamics"]["verdict"] != "SUPPORTED"
    assert out["design_ready"] is False


def test_threshold_constant_matches_note_and_lock_calibration():
    # 注释口径（参考跑低载 0.048 / 高载 0.178）与常量必须自洽：
    # 0.03 严格小于参考跑低载前沿推进，且严格大于 0
    assert float(F.FRONT_MIN_M) == 0.03
    assert float(F.FRONT_MIN_M) < 0.048
    assert F.FRONT_MIN_M > 0


def test_sample_size_and_jitter_plan():
    assert F.NB >= 8
    jitters = [F.jitter_for(s) for s in range(F.NB)]
    assert len(set(jitters)) == F.NB          # 逐 seed 不同
    assert max(jitters) <= F.JITTER_M and min(jitters) >= -F.JITTER_M
    assert F.jitter_for(0) == -F.JITTER_M


def test_cross_backend_gate_passes_on_identical_backends():
    out = F.judge(_study())
    cross = out["studies"]["study:cross_backend"]
    assert cross["ok"] is True and cross["verdicts_equal"] is True
    assert cross["max_abs_dx_diff_m"] == 0.0
    assert float(cross["tolerances"]["dx_m"]) == 0.002
    assert float(cross["tolerances"]["front_m"]) == 0.006


def test_cross_backend_gate_rejects_metric_drift():
    blocks = _blocks()
    gpu = _blocks(dx_low=0.049 + 0.005)      # GPU 偏移 5 mm > 2 mm 容差
    out = F.judge({"blocks": blocks, "gpu_blocks": gpu})
    cross = out["studies"]["study:cross_backend"]
    assert cross["metrics_ok"] is False
    assert cross["ok"] is False
    assert out["design_ready"] is False


def test_cross_backend_gate_rejects_verdict_flip():
    blocks = _blocks()
    gpu = _blocks(dx_low=0.009, dx_high=0.010, dx_sub=0.009, dx_sens=0.015)
    out = F.judge({"blocks": blocks, "gpu_blocks": gpu})
    cross = out["studies"]["study:cross_backend"]
    # GPU 侧耦合判词翻转（dx 低载 < δ_couple）
    assert cross["verdicts_cpu"]["couple"] != cross["verdicts_gpu"]["couple"]
    assert cross["ok"] is False and out["design_ready"] is False


def test_cross_backend_reports_derived_deltas_and_margins():
    out = F.judge(_study())
    cross = out["studies"]["study:cross_backend"]
    for name in ("paired_contrast_m", "subthreshold_m", "sensitivity_m"):
        row = cross["derived_effects"][name]
        assert row["gpu_minus_cpu"] == 0.0
    m = cross["delta_margins"]
    for key in ("front", "couple", "contrast", "nc_subthreshold", "sensitivity"):
        assert "margin_m" in m[key] and "near_threshold" in m[key]
    # 设计数据离 δ 有余量（不贴近阈值）
    assert m["front"]["near_threshold"] is False
    assert cross["near_tolerance"] == {"dx": False, "front": False}


def test_performance_reports_both_backends_with_ranges():
    out = F.judge(_study())
    perf = out["studies"]["study:performance"]
    assert perf["verdict"] == "MEASURED"
    assert perf["gpu"]["n_runs"] == 2 * F.NB
    assert perf["cpu"]["n_runs"] == 2 * F.NB
    assert "realtime_ratio_range" in perf["gpu"]
    assert perf["timing_scope"]


def test_scenario_declares_no_task8_inheritance_and_scope():
    out = F.judge(_study())
    note = out["scenario"]["note"]
    assert "Task8" in note and "8 轮帽" in note
    assert "最小实证" in out["scenario"]["scope_note"]
    assert out["engine"].startswith("genesis-world==")
    assert out["schema"] == F.SCHEMA
