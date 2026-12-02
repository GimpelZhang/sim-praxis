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
    # 无 CI → 回落 25% 且标注来源
    t1 = {"variant": "T1", "measurements": {"heterogeneous": {"median": 100.0}}}
    st4 = RB._rerun_status({"heterogeneous": {"median": 110.0}}, t1)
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
                                "d_set_sha256": "dsha"}))
    assert RB._require_noise_gate(lock)["ok"] is True
