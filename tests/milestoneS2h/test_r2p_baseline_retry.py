"""R2' 基线：供应商停滞重试/归因分支（fake runner，零付费）。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from orchestrator.common import runtime_paths as rp
from scripts.track.r2p import run_baseline as RB

ITEM = {"id": "D'1", "name": "twin_hetero_load", "variant": "T1",
        "study_file": "twin_hetero_load_study.json",
        "subquestions": ["SQ1", "SQ2", "SQ3"]}


class _DummyC:
    def up(self):
        return self

    def down(self):
        return None


class _FakeRunner:
    calls = 0            # 跨实例共享（重开起每次尝试新建 runner/容器）

    def __init__(self, *a, **k):
        pass

    def run(self, *, touchpoint, session_dir, request):
        type(self).calls += 1
        Path(session_dir).mkdir(parents=True, exist_ok=True)
        if type(self).calls == 1:
            return {"ok": False, "rc": 124, "response": {}, "usage": {}}
        resp = {"ok": True,
                "subquestions": [{"id": s, "answered": True,
                                  "answer_ref": f"report.md#{s.lower()}",
                                  "boundary_reason": "b"} for s in ITEM["subquestions"]],
                "boundaries": "未测项：x"}
        (Path(session_dir) / "response.json").write_text(json.dumps(resp))
        (Path(session_dir) / "report.md").write_text("# r\n")
        return {"ok": True, "rc": 0, "response": resp, "usage": {"input_tokens": 1,
                                                               "output_tokens": 1}}


@pytest.fixture()
def tmp_roots(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2H_ROOT", str(tmp_path / "s2h"))
    pre = rp.rsi_s2h_calibration_evidence_dir() / "precheck"
    pre.mkdir(parents=True, exist_ok=True)
    src = Path("/mnt/artifacts/simpraxis/rsi_s2h/evidence/calibration/precheck/"
               "twin_hetero_load_study.json")
    shutil.copy2(src, pre / ITEM["study_file"])
    monkeypatch.setattr(RB, "TrackContainer", lambda *a, **k: _DummyC())
    monkeypatch.setattr(RB, "TrackSessionRunner", _FakeRunner)
    monkeypatch.setattr(RB, "SessionLedger", lambda *a, **k: object())
    monkeypatch.setattr(RB, "_ensure_internal_network", lambda: "net")
    monkeypatch.setattr(RB, "_start_sidecar_proxy",
                        lambda **k: ("127.0.0.1", 1))
    monkeypatch.setattr(RB, "_stop_sidecar", lambda: None)
    monkeypatch.setattr(RB, "sidecar_egress",
                        lambda: {"chain_host_proxy": True,
                                 "upstream": "unix:/relay/relay.sock"})
    monkeypatch.setattr(RB, "probe_sidecar_egress",
                        lambda host, **k: {"ok": True, "http": "200",
                                           "chain_host_proxy": True,
                                           "upstream": "unix:/relay/relay.sock"})
    return tmp_path


def _frozen_measurements() -> dict:
    """用冻结 study 的 measurements 注入 rerun 缓存：单测不依赖活体计时研究（防
    负载下的顺序敏感瞬态失败；判据/容差测在 test_rerun_status_*）。"""
    path = rp.rsi_s2h_calibration_evidence_dir() / "precheck" / ITEM["study_file"]
    return json.loads(path.read_text(encoding="utf-8"))["measurements"]


def test_stall_retry_and_supplier_attribution(tmp_roots):
    out = RB.run_one(ITEM, repairs_allowed=2,
                     rerun_cache={ITEM["variant"]: _frozen_measurements()})
    assert out["state"] == "DONE", out
    root = rp.rsi_s2h_baseline_evidence_dir() / ITEM["id"]
    loop = json.loads((root / "loop_result.json").read_text())
    assert loop["supplier_stalls"] == 1
    assert loop["first_attempt_stalled"] is True
    assert loop["first_attempt_accepted"] is False
    assert loop["sessions"] == 2
    assert loop["state"] == "DONE"
    # 出口证据已接线（评审 C2：loop/attempt 都记 egress）
    assert loop["egress"]["chain_host_proxy"] is True
    assert loop["attempts"][0]["egress"]["upstream"] == "unix:/relay/relay.sock"


class _AlwaysStall:
    def __init__(self, *a, **k):
        pass

    def run(self, *, touchpoint, session_dir, request):
        Path(session_dir).mkdir(parents=True, exist_ok=True)
        return {"ok": False, "rc": 124, "response": {}, "usage": {}}


def test_three_stalls_blocked_supplier(tmp_roots, monkeypatch):
    monkeypatch.setattr(RB, "TrackSessionRunner", _AlwaysStall)
    out = RB.run_one(ITEM, repairs_allowed=2,
                     rerun_cache={ITEM["variant"]: _frozen_measurements()})
    assert out["state"] == "BLOCKED_SUPPLIER", out


def test_rerun_status_missing_and_zero_and_ci_tolerance():
    import copy
    study = {"variant": "T2",
             "measurements": {"recovery_overhead_ratio":
                              {"ratio": 1.5, "lower": 1.4, "upper": 1.6}}}
    # 正常：落在 CI 推导容差内，来源标注 study_ci_x2
    ok_body = {"recovery_overhead_ratio": {"ratio": 1.52},
               "other_instances_state_matches_clean": True}
    st = RB._rerun_status(ok_body, study)
    assert st["ok"] is True and st["details"][0]["tolerance_source"] == "study_ci_x2"
    # 缺值 → 显式 missing + fail
    st2 = RB._rerun_status({}, study)
    assert st2["ok"] is False and st2["missing"], st2
    # 零基线 → missing(zero_baseline) + fail
    zero_study = copy.deepcopy(study)
    zero_study["measurements"]["recovery_overhead_ratio"]["ratio"] = 0.0
    st3 = RB._rerun_status(ok_body, zero_study)
    assert st3["ok"] is False and any(m.get("reason") == "zero_baseline"
                                      for m in st3["missing"])
    # 无 CI → 回落 25% 且标注来源（T2；T1 自 rev11 起比较 ratio）
    t2 = {"variant": "T2",
          "measurements": {"recovery_overhead_ratio": {"ratio": 1.5}}}
    st4 = RB._rerun_status({"recovery_overhead_ratio": {"ratio": 1.6}}, t2)
    assert st4["details"][0]["tolerance_source"] == "fallback_25pct"


def test_stable_rerun_median_suppresses_single_outlier():
    """B1：median-of-3 压噪声，容差公式不动（单次离群会被判 diff）。"""
    study = {"variant": "T2",
             "measurements": {"recovery_overhead_ratio": {
                 "ratio": 1.75, "lower": 1.6875, "upper": 1.8125}}}
    seq = iter([{"recovery_overhead_ratio": {"ratio": 1.75}},
                {"recovery_overhead_ratio": {"ratio": 1.70}},
                {"recovery_overhead_ratio": {"ratio": 1.95}}])
    _, st = RB._stable_rerun("T2", study, runs=3,
                             study_fn=lambda _v: next(seq))
    assert st["ok"] is True and st["n_diffs"] == 0
    assert st["estimator"]["median"] == 1.75
    single = RB._rerun_status({"recovery_overhead_ratio": {"ratio": 1.95}},
                              study)
    assert single["ok"] is False and single["n_diffs"] == 1


def test_instrument_halt_before_actor_sessions(tmp_roots, monkeypatch):
    """A：host claim 未审计 → 先停，不建侧车/不烧 actor 会话。"""
    study = json.loads((rp.rsi_s2h_calibration_evidence_dir() / "precheck"
                        / ITEM["study_file"]).read_text(encoding="utf-8"))
    bad = {"ok": False, "n_diffs": 1, "missing": [], "details": []}
    monkeypatch.setattr(RB, "_stable_rerun",
                        lambda v, s, **k: (study["measurements"], bad))

    def _boom(**k):
        raise AssertionError("sidecar must not start on instrument halt")

    monkeypatch.setattr(RB, "_start_sidecar_proxy", _boom)
    out = RB.run_one(ITEM, repairs_allowed=2, rerun_cache={})
    assert out["state"] == "BLOCKED_INSTRUMENT_HOST_RERUN"
    assert out["sessions"] == 0
    loop = json.loads((rp.rsi_s2h_baseline_evidence_dir() / ITEM["id"]
                       / "loop_result.json").read_text(encoding="utf-8"))
    assert loop["attempts"] == [] and loop["host_rerun"]["n_diffs"] == 1


def test_noise_gate_refusals(tmp_path, monkeypatch):
    """预检闸：缺失/未过/锁过期/d_set 变更都拒绝启动基线。"""
    monkeypatch.setattr(RB, "rsi_s2h_baseline_evidence_dir", lambda: tmp_path)
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_path",
                        lambda: tmp_path / "d_set.json")
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_dir", lambda: tmp_path)
    (tmp_path / "rules_bundle.json").write_text(json.dumps(
        {"tolerance_overrides": {}}))
    monkeypatch.setattr(RB, "_sha", lambda _p: "dsha")
    lock = {"rules_sha256": "abc"}
    gate = tmp_path / "noise_gate.json"
    with pytest.raises(SystemExit):
        RB._require_noise_gate(lock)
    gate.write_text(json.dumps({"ok": False, "min_margin": 2.0,
                                "tasks": [{"id": "D'1", "margin": 1.0}]}))
    with pytest.raises(SystemExit):
        RB._require_noise_gate(lock)
    gate.write_text(json.dumps({"ok": True, "rules_sha256": "zzz",
                                "d_set_sha256": "dsha"}))
    with pytest.raises(SystemExit):
        RB._require_noise_gate(lock)
    monkeypatch.setattr(RB, "_sha", lambda _p: "dsha")
    gate.write_text(json.dumps({"ok": True, "rules_sha256": "abc",
                                "d_set_sha256": "dsha",
                                "schema": "simpraxis.rsi_s2h.noise_gate.v2",
                                "runs": 10, "min_runs": 10, "alpha": 0.05,
                                "min_margin": 2.0,
                                "generated_at_utc": "2026-12-03T00:00:00Z"}))
    assert RB._require_noise_gate(lock)["ok"] is True


def test_t5_tolerance_uses_relative_error_not_absolute_ci():
    """T5 的容差不得取 actual_ci（绝对吞吐）——否则复跑检查恒过（仪器缺陷）。"""
    study = {"variant": "T5",
             "measurements": {"relative_error": 0.45,
                              "actual_ci": {"lower": 32000.0, "upper": 33500.0}}}
    st = RB._rerun_status({"relative_error": 0.60}, study)
    assert st["details"][0]["tolerance_source"] == "fallback_25pct"
    assert st["details"][0]["tolerance"] == RB._TOL_FALLBACK
    assert st["ok"] is False and st["n_diffs"] == 1


def test_t1_compare_key_is_ratio_not_absolute_median():
    """rev11：T1 比 ratio（主张指标）；绝对 median 漂移不得触发 diff。"""
    study = {"variant": "T1",
             "measurements": {
                 "heterogeneous": {"median": 26000.0},
                 "throughput_ratio_het_over_hom": {
                     "ratio": 0.78, "lower": 0.72, "upper": 0.84}}}
    ok = {"heterogeneous": {"median": 21000.0},   # 绝对量大幅漂移
          "throughput_ratio_het_over_hom": {"ratio": 0.79}}
    assert RB._rerun_status(ok, study)["ok"] is True
    bad = {"heterogeneous": {"median": 26000.0},
           "throughput_ratio_het_over_hom": {"ratio": 0.95}}
    assert RB._rerun_status(bad, study)["ok"] is False


def test_t5_noise_floor_tolerance_source(monkeypatch):
    """D'5 预授权：2×噪声底作为容差来源（值来自闸件）。"""
    study = {"variant": "T5",
             "measurements": {"relative_error": 0.45,
                              "actual_ci": {"lower": 32000.0, "upper": 33500.0}}}
    monkeypatch.setattr(RB, "_TOLERANCE_OVERRIDES",
                        {"T5": {"source": "noise_floor_2x", "tolerance": 0.10}})
    near = RB._rerun_status({"relative_error": 0.49}, study)
    assert near["details"][0]["tolerance_source"] == "noise_floor_2x"
    assert near["details"][0]["tolerance"] == pytest.approx(0.10)
    assert near["ok"] is True
    far = RB._rerun_status({"relative_error": 0.60}, study)
    assert far["ok"] is False and far["n_diffs"] == 1


def test_noise_gate_floor_cap(tmp_path, monkeypatch):
    """闸件携带的 T5 噪声底：<50% 采信，≥50% 拒绝（无锚定资格）。"""
    monkeypatch.setattr(RB, "rsi_s2h_baseline_evidence_dir", lambda: tmp_path)
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_path",
                        lambda: tmp_path / "d_set.json")
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_dir", lambda: tmp_path)
    monkeypatch.setattr(RB, "_sha", lambda _p: "dsha")
    gate = tmp_path / "noise_gate.json"
    base = {"ok": True, "rules_sha256": "abc", "d_set_sha256": "dsha",
            "schema": "simpraxis.rsi_s2h.noise_gate.v2",
            "runs": 10, "min_runs": 10, "alpha": 0.05, "min_margin": 2.0,
            "generated_at_utc": "2026-12-03T00:00:00Z",
            "tasks": [{"variant": "T5", "decision": "pass_noise_floor"}]}
    ov = {"T5": {"source": "noise_floor_2x", "tolerance": 0.08}}
    (tmp_path / "rules_bundle.json").write_text(json.dumps(
        {"tolerance_overrides": ov}))
    gate.write_text(json.dumps({**base, "tolerance_overrides": ov}))
    monkeypatch.setattr(RB, "_TOLERANCE_OVERRIDES", {})
    RB._require_noise_gate({"rules_sha256": "abc"})
    assert RB._TOLERANCE_OVERRIDES["T5"]["tolerance"] == pytest.approx(0.08)
    gate.write_text(json.dumps({**base, "tolerance_overrides": {
        "T5": {"source": "noise_floor_2x", "tolerance": 1.2}}}))
    with pytest.raises(SystemExit):
        RB._require_noise_gate({"rules_sha256": "abc"})


def test_noise_gate_zero_deviation_and_zero_baseline(tmp_path, monkeypatch):
    """零偏差=完美稳定（通过，不得记 None 假拒）；零基值=显式 error。"""
    from scripts.track.r2p import noise_gate as NG

    dset = {"items": [{"id": "D'1", "variant": "T1",
                       "study_file": "s1.json"}]}
    good = {"variant": "T1", "measurements": {
        "throughput_ratio_het_over_hom": {"ratio": 0.78, "lower": 0.72,
                                          "upper": 0.84}}}
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_path",
                        lambda: tmp_path / "d_set.json")
    monkeypatch.setattr(RB, "_sha", lambda _p: "dsha")
    def _fake_load(p):
        s = str(p)
        if s.endswith("d_set.json"):
            return dset
        if s.endswith("lock.json"):
            return {"rules_sha256": "abc"}
        return good

    monkeypatch.setattr(RB, "_load", _fake_load)
    rep = NG.measure(runs=10, study_fn=lambda _v: good["measurements"])
    assert rep["tasks"][0]["margin"] >= NG.MIN_MARGIN
    assert rep["ok"] is True
    zero = {"variant": "T1", "measurements": {
        "throughput_ratio_het_over_hom": {"ratio": 0.0, "lower": -0.1,
                                          "upper": 0.1}}}
    def _fake_load_zero(p):
        s = str(p)
        if s.endswith("d_set.json"):
            return dset
        if s.endswith("lock.json"):
            return {"rules_sha256": "abc"}
        return zero

    monkeypatch.setattr(RB, "_load", _fake_load_zero)
    rep2 = NG.measure(runs=10, study_fn=lambda _v: zero["measurements"])
    assert rep2["tasks"][0].get("error") == "ZERO_BASELINE"
    assert rep2["ok"] is False


def test_normal_loop_records_host_rerun(tmp_roots):
    study = json.loads((rp.rsi_s2h_calibration_evidence_dir() / "precheck"
                        / ITEM["study_file"]).read_text(encoding="utf-8"))
    RB.run_one(ITEM, repairs_allowed=0,
               rerun_cache={ITEM["variant"]: study["measurements"]})
    loop = json.loads((rp.rsi_s2h_baseline_evidence_dir() / ITEM["id"]
                       / "loop_result.json").read_text(encoding="utf-8"))
    assert loop["host_rerun"]["ok"] is True
    # rev17：评审 pack 带完整宿主 measurements（逐块原始数据）
    ev = json.loads((rp.rsi_s2h_baseline_evidence_dir() / ITEM["id"]
                     / "review_evidence.json").read_text(encoding="utf-8"))
    assert "host_study" in ev and ev["host_study"] == study["measurements"]


def _run_gate_decision(tmp_path, monkeypatch, samples):
    """合成样本驱动闸 v2 判定（recalibrate / pass / pass_noise_floor / improve）。"""
    from scripts.track.r2p import noise_gate as NG

    dset = {"items": [{"id": "D'1", "variant": "T1", "study_file": "s1.json"}]}
    study = {"variant": "T1", "measurements": {
        "throughput_ratio_het_over_hom": {"ratio": 1.0, "lower": 0.95, "upper": 1.05}}}
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_path",
                        lambda: tmp_path / "d_set.json")
    monkeypatch.setattr(RB, "_sha", lambda _p: "dsha")
    # rev16：隔离真实登记噪声底（否则会读活 prereg 的 noise_floors.json）
    monkeypatch.setattr(NG, "_registered_floors", lambda: {})

    def _load(p):
        s = str(p)
        if s.endswith("d_set.json"):
            return dset
        if s.endswith("lock.json"):
            return {"rules_sha256": "abc"}
        return study

    monkeypatch.setattr(RB, "_load", _load)
    seq = iter(samples)
    return NG.measure(runs=len(samples), study_fn=lambda _v: {
        "throughput_ratio_het_over_hom": {"ratio": next(seq)}})


def test_gate_decision_bias_driven_recalibrates(tmp_path, monkeypatch):
    rep = _run_gate_decision(tmp_path, monkeypatch,
                             [1.24, 1.25, 1.26, 1.25, 1.24, 1.25, 1.26, 1.25,
                              1.24, 1.25])
    assert rep["tasks"][0]["decision"] == "recalibrate"
    assert rep["ok"] is False


def test_gate_decision_stable_passes(tmp_path, monkeypatch):
    rep = _run_gate_decision(tmp_path, monkeypatch,
                             [1.00, 1.01, 0.995, 1.005, 1.0, 0.999, 1.002,
                              0.998, 1.001, 1.0])
    assert rep["tasks"][0]["decision"] == "pass"
    assert rep["ok"] is True


def test_gate_decision_noise_floor_override(tmp_path, monkeypatch):
    # 离群宽度 > 容差 → fp>α；噪声底<50% 且 2×噪声底≥maxdev → pass_noise_floor
    rep = _run_gate_decision(tmp_path, monkeypatch,
                             [0.85, 1.15] * 5)
    assert rep["tasks"][0]["decision"] == "pass_noise_floor"
    assert rep["tolerance_overrides"]["T1"]["source"] == "noise_floor_2x"
    assert rep["ok"] is True


def test_gate_decision_unanchorable_improve_precision(tmp_path, monkeypatch):
    rep = _run_gate_decision(tmp_path, monkeypatch, [0.5, 1.5] * 5)
    assert rep["tasks"][0]["decision"] == "improve_precision"
    assert rep["ok"] is False


def test_gate_rejects_alpha_drift_and_override_without_decision(tmp_path, monkeypatch):
    monkeypatch.setattr(RB, "rsi_s2h_baseline_evidence_dir", lambda: tmp_path)
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_path",
                        lambda: tmp_path / "d_set.json")
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_dir", lambda: tmp_path)
    (tmp_path / "rules_bundle.json").write_text(json.dumps(
        {"tolerance_overrides": {}}))
    monkeypatch.setattr(RB, "_sha", lambda _p: "dsha")
    base = {"ok": True, "rules_sha256": "abc", "d_set_sha256": "dsha",
            "schema": "simpraxis.rsi_s2h.noise_gate.v2",
            "runs": 10, "min_runs": 10, "alpha": 0.05, "min_margin": 2.0,
            "generated_at_utc": "2026-12-03T00:00:00Z", "tasks": []}
    gate = tmp_path / "noise_gate.json"
    gate.write_text(json.dumps({**base, "alpha": 0.10}))
    with pytest.raises(SystemExit):
        RB._require_noise_gate({"rules_sha256": "abc"})
    gate.write_text(json.dumps({**base, "tolerance_overrides": {
        "T5": {"source": "noise_floor_2x", "tolerance": 0.08}}}))
    with pytest.raises(SystemExit):
        RB._require_noise_gate({"rules_sha256": "abc"})


def test_recalibrate_apply_variant_guards():
    """重标定写回与语义守卫（T1–T5；评审 A-1/A-3）。"""
    from scripts.track.r2p import recalibrate_study as RS

    ci = {"lower": 0.98, "upper": 1.01, "level": "0.95", "n_blocks": 10}
    m = {"ratio_median": 0.855, "ratio_ci": {"lower": 0.8, "upper": 0.9}}
    RS._apply_variant(m, "T4", 0.99, ci)
    assert m["ratio_median"] == 0.99 and m["ci_contains_1"] is True
    assert m["verdict"] == "INCONCLUSIVE"
    with pytest.raises(SystemExit):   # CI 不含 1 → 翻转任务真值
        RS._apply_variant({"ratio_median": 1.0}, "T4", 1.03,
                          {"lower": 1.02, "upper": 1.05, "level": "0.95",
                           "n_blocks": 10})

    m1 = {"throughput_ratio_het_over_hom": {"ratio": 0.78}}
    RS._apply_variant(m1, "T1", 0.80, ci)
    assert m1["throughput_ratio_het_over_hom"]["ratio"] == 0.80
    with pytest.raises(SystemExit):   # T1 语义=负载损失(<1)
        RS._apply_variant({}, "T1", 1.10, ci)
    m2 = {"recovery_overhead_ratio": {"ratio": 1.75}}
    RS._apply_variant(m2, "T2", 1.70, ci)
    with pytest.raises(SystemExit):   # T2 语义=恢复开销(>1)
        RS._apply_variant({}, "T2", 0.90, ci)
    m3 = {"degradation_ratio_loaded_over_clean": {"ratio": 0.62}}
    RS._apply_variant(m3, "T3", 0.60, ci)
    with pytest.raises(SystemExit):   # T3 语义=退化(<1)
        RS._apply_variant({}, "T3", 1.20, ci)

    m5 = {"within_band": False, "predicted_band": [10.0, 20.0], "actual": 30.0}
    RS._apply_variant(m5, "T5", 0.5, ci)
    assert m5["relative_error"] == 0.5 and m5["within_band"] is False
    with pytest.raises(SystemExit):   # false→true 翻转
        RS._apply_variant({"within_band": False, "predicted_band": [10.0, 20.0],
                           "actual": 15.0}, "T5", 0.5, ci)
    with pytest.raises(SystemExit):   # true→false 同样翻转
        RS._apply_variant({"within_band": True, "predicted_band": [10.0, 20.0],
                           "actual": 30.0}, "T5", 0.5, ci)


def test_gate_sign_test_catches_small_one_sided_bias(tmp_path, monkeypatch):
    """全同侧即使幅度小（disp 抬高会掩盖）也判 recalibrate（通道 B 符号检验）。"""
    rep = _run_gate_decision(tmp_path, monkeypatch,
                             [1.005, 1.006, 1.004, 1.005, 1.006, 1.005,
                              1.004, 1.006, 1.005, 1.005])
    rec = rep["tasks"][0]
    assert rec["same_side"] is True and rec["sign_p"] <= 0.01
    assert rec["decision"] == "recalibrate"


def test_gate_fp_primary_margin_descriptive(tmp_path, monkeypatch):
    """裁 X：fp≤α 即 pass，margin<2 仅描述（不参与 pass/fail）。"""
    samples = [0.91, 0.93, 0.95] + [1.0] * 7
    rep = _run_gate_decision(tmp_path, monkeypatch, samples)
    rec = rep["tasks"][0]
    assert rec["fp_rate_triples"] <= 0.05
    assert rec["margin"] < 2.0
    assert rec["decision"] == "pass" and rep["ok"] is True


def _study_for(variant, **over):
    base = {
        "T1": {"variant": "T1", "measurements": {
            "heterogeneous": {"median": 26000.0},
            "throughput_ratio_het_over_hom": {"ratio": 0.78, "lower": 0.72,
                                              "upper": 0.84, "level": "0.95",
                                              "n_blocks": 10},
            "negative_control": "x"}},
        "T4": {"variant": "T4", "measurements": {
            "ratio_median": 0.99,
            "ratio_ci": {"lower": 0.98, "upper": 1.01, "level": "0.95",
                         "n_blocks": 10},
            "ci_contains_1": True, "verdict": "INCONCLUSIVE"}},
        "T5": {"variant": "T5", "measurements": {
            "relative_error": 0.45, "within_band": False,
            "actual_ci": {"lower": 1.0, "upper": 2.0, "level": "0.95",
                          "n_blocks": 10}}},
    }[variant]
    base["measurements"].update(over)
    return base


def test_judge_answer_expected_nc_mapping():
    """期望 NC：T1 期望 SUPPORTED、T4/T5 期望 REFUTED；偏离即拒。"""
    good = {"subquestions": [{"id": s, "answered": True,
                              "answer_ref": f"r#{s}"} for s in ("SQ1", "SQ2", "SQ3")],
            "boundaries": "INCONCLUSIVE：边界"}
    item4 = {"id": "D'4", "name": "x", "variant": "T4",
             "subquestions": ["SQ1", "SQ2", "SQ3"]}
    s4 = _study_for("T4")
    # 直接用 study 自产 claims（_host_claim 需要 study_path；这里构造等价 claim）
    claim = {"id": "coldstart_bias", "role": "coldstart_bias", "verdict": "SUPPORTED",
             "verdict_source": "host", "research_ok": True, "metric": "m",
             "evidence": {"report_sha256": "x", "study_key": "k", "summary": {},
                          "independent_rerun": {"ok": True, "n_diffs": 0}}}
    v, _ = RB._judge_answer(item4, s4, [claim], good)
    assert v.accepted is True                     # NC=REFUTED 且是期望值
    s4_bad = _study_for("T4", ci_contains_1=False)
    v2, _ = RB._judge_answer(item4, s4_bad, [claim], good)
    assert not v2.accepted and "NEGATIVE_CONTROL_REFUTED" in v2.reasons


def test_acceptance_dryrun_gate_refusals(tmp_path, monkeypatch):
    monkeypatch.setattr(RB, "rsi_s2h_baseline_evidence_dir", lambda: tmp_path)
    monkeypatch.setattr(RB, "rsi_s2h_baseline_prereg_path",
                        lambda: tmp_path / "d_set.json")
    monkeypatch.setattr(RB, "_sha", lambda _p: "dsha")
    lock = {"rules_sha256": "abc"}
    p = tmp_path / "acceptance_dryrun.json"
    with pytest.raises(SystemExit):
        RB._require_acceptance_dryrun(lock)
    p.write_text(json.dumps({"ok": False, "tasks": [{"id": "D'1",
                                                    "accept_ok": False}]}))
    with pytest.raises(SystemExit):
        RB._require_acceptance_dryrun(lock)
    p.write_text(json.dumps({"ok": True, "rules_sha256": "zzz",
                             "d_set_sha256": "dsha"}))
    with pytest.raises(SystemExit):
        RB._require_acceptance_dryrun(lock)
    p.write_text(json.dumps({"ok": True, "rules_sha256": "abc",
                             "d_set_sha256": "dsha"}))
    assert RB._require_acceptance_dryrun(lock)["ok"] is True


def test_judge_answer_static_nc_mismatch_t1_t3(monkeypatch):
    """T1/T3 静态 NC：monkeypatch _nc 为 REFUTED 时 mismatch 分支必须拒。"""
    good = {"subquestions": [{"id": s, "answered": True,
                              "answer_ref": f"r#{s}"} for s in ("SQ1", "SQ2", "SQ3")],
            "boundaries": "INCONCLUSIVE：边界"}
    claim = {"id": "role", "role": "role", "verdict": "SUPPORTED",
             "verdict_source": "host", "research_ok": True, "metric": "m",
             "evidence": {"report_sha256": "x", "study_key": "k", "summary": {},
                          "independent_rerun": {"ok": True, "n_diffs": 0}}}
    monkeypatch.setattr(RB, "_nc", lambda _s: {
        "verdict": "REFUTED",
        "ci": {"lower": 0.0, "upper": 1.0, "level": "0.95", "n_blocks": 10},
        "detail": "x"})
    for variant, role in (("T1", "load_imbalance_effect"),
                          ("T3", "contention_degradation")):
        item = {"id": f"r-{variant}", "variant": variant,
                "subquestions": ["SQ1", "SQ2", "SQ3"]}
        c = dict(claim, role=role, id=role)
        v, _ = RB._judge_answer(item, _study_for(variant if variant != "T3" else "T1"),
                                [c], good)
        assert not v.accepted and "NEGATIVE_CONTROL_REFUTED" in v.reasons


def test_answerability_gate_flags_missing_fields():
    """可答性交叉核对：SQ 依赖字段缺失即 fail（design 裁）。"""
    from scripts.track.r2p import acceptance_dryrun as AD

    item = {"id": "D'1"}
    good = {"measurements": {"protocol": {"tier": 8},
                             "throughput_ratio_het_over_hom": {"ratio": 0.78},
                             "completion_rate_ci": [0.75, 0.75],
                             "tail_latency": {"max": 1.0}}}
    assert AD._answerability(item, good)["ok"] is True
    bad = {"measurements": {"protocol": {}}}
    r = AD._answerability(item, bad)
    assert r["ok"] is False
    assert "tail_latency" in r["missing"]


def test_host_claim_verdict_from_truth(tmp_path):
    """rev16（评审 B1/B2）：claim 判词由宿主真值派生，并与负控一致性互证。"""
    t4 = _study_for("T4")
    p4 = tmp_path / "t4.json"
    p4.write_text(json.dumps(t4), encoding="utf-8")
    c4 = RB._host_claim({"id": "D'4", "name": "x", "variant": "T4"}, p4,
                        {"ok": True, "n_diffs": 0})
    assert c4["verdict"] == "INCONCLUSIVE"
    assert c4["verdict_consistency"]["nc_verdict"] == "REFUTED"
    assert c4["verdict_consistency"]["consistent"] is True

    t5 = _study_for("T5", predicted=49545.6, actual=34843.7)
    p5 = tmp_path / "t5.json"
    p5.write_text(json.dumps(t5), encoding="utf-8")
    c5 = RB._host_claim({"id": "D'5", "name": "x", "variant": "T5"}, p5,
                        {"ok": True, "n_diffs": 0})
    assert c5["verdict"] == "REFUTED"
    assert c5["verdict_consistency"]["consistent"] is True

    t5_ok = _study_for("T5", within_band=True, predicted=49545.6, actual=34843.7)
    p5b = tmp_path / "t5b.json"
    p5b.write_text(json.dumps(t5_ok), encoding="utf-8")
    c5b = RB._host_claim({"id": "D'5", "name": "x", "variant": "T5"}, p5b,
                         {"ok": True, "n_diffs": 0})
    assert c5b["verdict"] == "SUPPORTED"


def test_boundary_requires_inconclusive_claim_id():
    """rev16（评审 A#2/B1）：INCONCLUSIVE 主张 id 未逐字出现在 boundaries → 拒。"""
    item = {"id": "D'4", "name": "x", "variant": "T4",
            "subquestions": ["SQ1", "SQ2", "SQ3"]}
    s4 = _study_for("T4")
    claim = {"id": "coldstart_bias", "role": "coldstart_bias", "verdict": "INCONCLUSIVE",
             "verdict_source": "host", "research_ok": True, "metric": "m",
             "evidence": {"report_sha256": "x", "study_key": "k", "summary": {},
                          "independent_rerun": {"ok": True, "n_diffs": 0}}}
    subs = [{"id": s, "answered": True, "answer_ref": f"r#{s}"} for s in ("SQ1", "SQ2", "SQ3")]
    v_ok, _ = RB._judge_answer(item, s4, [claim],
                               {"subquestions": subs,
                                "boundaries": "INCONCLUSIVE（coldstart_bias）：边界"})
    assert v_ok.accepted is True
    v_bad, _ = RB._judge_answer(item, s4, [claim],
                                {"subquestions": subs,
                                 "boundaries": "INCONCLUSIVE：边界"})
    assert not v_bad.accepted and "BOUNDARY_MISSING" in v_bad.reasons


def test_gate_pass_noise_floor_requires_effective_fp(tmp_path, monkeypatch):
    """rev16（design 裁）：噪声底路径判定量=有效容差下 fp≤α；max_dev 仅描述。

    构造：2×disp > CI 容差（进入噪声底路径），但 4 个远端样本让三元组 FP=34%>α
    → 必须 improve_precision（旧代码只看 eff_tol>tol 会误授 pass_noise_floor）。
    """
    samples = [1.04, 1.04, 1.04, 0.96, 0.96, 0.96, 1.20, 1.20, 0.80, 0.80]
    rep = _run_gate_decision(tmp_path, monkeypatch, samples)
    rec = rep["tasks"][0]
    assert rec["tolerance_effective_max"] > rec["tolerance_ci"]
    assert rec["fp_rate_triples_effective"] > 0.05
    assert rec["decision"] == "improve_precision" and rep["ok"] is False


def test_t2_protocol_hardened_reps():
    """rev16（design 裁 B）：T2 内部 blocks 10→20（D'3 提精度先例），其余不变。"""
    from orchestrator.track import r2p_twin_study as S

    assert S.reps_for("T2") == 20
    assert S.reps_for("T1") == 20     # rev16：T1 blocks 10→20（design 裁）
    assert S.reps_for("T3") == S.REPS == 10
    assert S.environment("T2")["reps"] == 20
    assert S.environment("T1")["reps"] == 20
    assert S.environment()["reps"] == 10


def test_analyze_headroom_cost_unknown_axis(tmp_path, monkeypatch):
    """rev16（评审 B M4）：成本轴 UNKNOWN 时轴级判词显式，顶层判词仅首过率轴。"""
    import scripts.track.r2p.analyze_headroom as AH

    pre = tmp_path / "prereg"
    ev = tmp_path / "ev"
    pre.mkdir()
    ev.mkdir()
    items = [{"id": f"D'{i}"} for i in range(1, 6)]
    (pre / "d_set.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    (pre / "h_set.json").write_text(json.dumps(
        {"sealed": True, "items": [{"id": f"H'{i}"} for i in range(1, 6)]}),
        encoding="utf-8")
    for it in items:
        root = ev / it["id"]
        root.mkdir()
        (root / "loop_result.json").write_text(json.dumps(
            {"state": "DONE", "first_attempt_accepted": True, "sessions": 1,
             "repairs": 0, "tokens": 0, "repair_failure_classes": [],
             "acceptance": {"level": "A5"}}), encoding="utf-8")
        (root / "review.json").write_text(json.dumps(
            {"merged": {"verdict": "PASS"}}), encoding="utf-8")
    monkeypatch.setattr(AH, "rsi_s2h_baseline_prereg_dir", lambda: pre)
    monkeypatch.setattr(AH, "rsi_s2h_baseline_evidence_dir", lambda: ev)
    monkeypatch.setattr(AH, "rsi_s2h_closeout_dir", lambda: tmp_path / "out")
    out = tmp_path / "headroom.json"
    assert AH.main(["--out", str(out)]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["verdict"] == "SATURATED_NO_HEADROOM"
    assert doc["cost_axis"] == "UNKNOWN" and doc["cost_median"] is None
    assert doc["axis_verdicts"] == {"first_pass_rate": "SATURATED", "cost": "UNKNOWN"}
    assert doc["qualifiers"]


def test_review_pack_top_level_env_and_repro():
    """rev16（评审 A#1/B M3）：build_pack 顶层 environment/repro_commands 必须非空。"""
    from scripts.track.r2p import review_baseline as RV

    ev = {"environment": {"python": "3.10.12", "cpu": 32},
          "repro_commands": ["python -m orchestrator.track.r2p_twin_study --variant T1"],
          "role_evidence": [{"role": "load_imbalance_effect",
                             "verdict": "SUPPORTED", "evidence": {}}]}
    task = {"task_id": "D'1", "title": "twin_hetero_load"}
    summary = {"deliverable": "答案报告", "acc_level": "A5"}
    packs = RV._build_packs(task, summary, ev)
    for ch, pack in packs.items():
        assert pack["environment"] == ev["environment"], ch
        assert pack["repro_commands"] == ev["repro_commands"], ch
        assert "environment" not in pack["public_summary"]


def test_actor_request_strips_verdict_consistency():
    """rev16（评审 B2）：verdict_consistency 为宿主侧审计字段，不得下发 actor。"""
    claim = {"id": "coldstart_bias", "role": "coldstart_bias", "verdict": "INCONCLUSIVE",
             "verdict_consistency": {"nc_verdict": "REFUTED", "consistent": True},
             "verdict_source": "host", "metric": "m"}
    req = RB._actor_request(ITEM, [claim])
    assert req["claims"][0]["verdict"] == "INCONCLUSIVE"
    assert "verdict_consistency" not in req["claims"][0]


def test_claim_verdict_derived_for_effect_variants():
    """rev17：T1/T2/T3 claim 判词由 CI 与假设侧派生（含 1 → INCONCLUSIVE）。"""
    def ci(lo, hi):
        return {"lower": lo, "upper": hi, "level": "0.95", "n_blocks": 10}
    assert RB._claim_verdict("T1", {"throughput_ratio_het_over_hom": ci(0.70, 0.78)}) == "SUPPORTED"
    assert RB._claim_verdict("T1", {"throughput_ratio_het_over_hom": ci(0.95, 1.05)}) == "INCONCLUSIVE"
    assert RB._claim_verdict("T1", {"throughput_ratio_het_over_hom": ci(1.02, 1.10)}) == "REFUTED"
    assert RB._claim_verdict("T2", {"recovery_overhead_ratio": ci(1.90, 1.95)}) == "SUPPORTED"
    assert RB._claim_verdict("T2", {"recovery_overhead_ratio": ci(0.95, 1.02)}) == "INCONCLUSIVE"
    assert RB._claim_verdict("T2", {"recovery_overhead_ratio": ci(0.80, 0.95)}) == "REFUTED"
    # 现行 D'3 参照（0.9734, CI 含 1）必须判 INCONCLUSIVE
    assert RB._claim_verdict("T3", {"degradation_ratio_loaded_over_clean":
                                    ci(0.916229, 1.004408)}) == "INCONCLUSIVE"


def test_nc_uses_control_arm_ci(tmp_path):
    """rev17：T3 负控 CI 来自 clean_ci（对照臂独立 CI），不复用处理 CI；分层一致性成立。"""
    study = {"variant": "T3", "measurements": {
        "degradation_ratio_loaded_over_clean": {"ratio": 0.97, "lower": 0.92,
                                                "upper": 1.00, "level": "0.95",
                                                "n_blocks": 10},
        "clean_ci": {"lower": 43085.0, "upper": 43742.0, "level": "0.95",
                     "n_blocks": 10}}}
    nc = RB._nc(study)
    assert nc["ci"]["lower"] == 43085.0 and nc["ci"]["upper"] == 43742.0
    assert nc["verdict"] == "SUPPORTED"   # 由对照臂非退化 CI 派生（rev17 R2）
    deg = {"variant": "T3", "measurements": {
        "degradation_ratio_loaded_over_clean": study["measurements"]["degradation_ratio_loaded_over_clean"],
        "clean_ci": {"lower": 500.0, "upper": 500.0, "level": "0.95", "n_blocks": 10}}}
    assert RB._nc(deg)["verdict"] == "REFUTED"   # 退化对照臂 → 运行控制失败
    p = tmp_path / "t3.json"
    p.write_text(json.dumps(study), encoding="utf-8")
    c = RB._host_claim({"id": "D'3", "name": "x", "variant": "T3"}, p,
                       {"ok": True, "n_diffs": 0})
    assert c["verdict"] == "INCONCLUSIVE"
    assert c["verdict_consistency"]["consistent"] is True
    # R3：REFUTED claim 与 SUPPORTED 运行控制同样相容
    ref = {"variant": "T3", "measurements": dict(study["measurements"])}
    ref["measurements"]["degradation_ratio_loaded_over_clean"] = {
        "ratio": 1.2, "lower": 1.1, "upper": 1.3, "level": "0.95", "n_blocks": 10}
    p2 = tmp_path / "t3r.json"
    p2.write_text(json.dumps(ref), encoding="utf-8")
    c2 = RB._host_claim({"id": "D'3", "name": "x", "variant": "T3"}, p2,
                        {"ok": True, "n_diffs": 0})
    assert c2["verdict"] == "REFUTED"
    assert c2["verdict_consistency"]["consistent"] is True
