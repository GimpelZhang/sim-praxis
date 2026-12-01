"""R2 零付费负控（design 2026-12-01 三项）：skip、异常落盘、宿主 sha 绑定。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.track.r2 import run_baseline as RB
from scripts.track.r2 import run_baseline_d1 as D1


def _write(p: Path, doc: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc), encoding="utf-8")


def test_should_skip_only_done(tmp_path: Path):
    assert RB._should_skip(tmp_path) is False
    _write(tmp_path / "loop_result.json", {"state": "FAILED"})
    assert RB._should_skip(tmp_path) is False
    _write(tmp_path / "loop_result.json", {"state": "DONE"})
    assert RB._should_skip(tmp_path) is True
    _write(tmp_path / "loop_result.json", {"final_state": "DONE"})
    assert RB._should_skip(tmp_path) is True
    (tmp_path / "loop_result.json").write_text("{bad", encoding="utf-8")
    assert RB._should_skip(tmp_path) is False
    assert D1._should_skip(tmp_path) is False


def test_host_claim_sha_binds_host_study_not_actor_report():
    study = {"studies": {"study:dr_effect": {"verdict": "SUPPORTED",
                                             "estimate": 0.1, "ci": [0.09, 0.11]},
                         "study:dr_extrapolation": {"verdict": "SUPPORTED"},
                         "study:negative_control": {"verdict": "SUPPORTED",
                                                    "band": 0.05}},
             "independent_rerun": {"ok": True, "n_diffs": 0}}
    claims, nc = RB._host_claims("D3", study, "HOSTSHA", "ACTORSHA")
    for c in claims:
        assert c["evidence"]["report_sha256"] == "HOSTSHA"
        assert c["evidence"]["actor_report_sha256"] == "ACTORSHA"
    assert nc["verdict"] == "SUPPORTED"


class _FakeContainer:
    def __init__(self, **kw):
        self.project_root = Path(kw["project_root"])
        self.project_root.mkdir(parents=True, exist_ok=True)

    def up(self):
        return self

    def down(self):
        pass


class _BoomRunner:
    def __init__(self, **kw):
        pass

    def run(self, **kw):
        raise RuntimeError("boom")


class _DummyLedger:
    def __init__(self, *a, **k):
        pass


def _fake_install(monkeypatch, tmp_path: Path):
    cal = tmp_path / "evidence" / "calibration"
    _write(cal / "precheck" / "D3_study.json",
           {"design_ready": True,
            "studies": {"study:dr_effect": {"verdict": "SUPPORTED", "estimate": 0.1,
                                            "ci": [0.09, 0.11]},
                        "study:dr_extrapolation": {"verdict": "SUPPORTED"},
                        "study:negative_control": {"verdict": "SUPPORTED",
                                                   "band": 0.05}},
            "independent_rerun": {"ok": True, "n_diffs": 0}})
    monkeypatch.setattr(RB, "LOCK", type("L", (), {
        "assert_before_paid_session": staticmethod(lambda: {"rules_sha256": "x"}),
        "rsi_r2_baseline_prereg_dir": staticmethod(lambda: tmp_path / "prereg"),
        "BASELINE_PROTOCOL": {"max_repairs": 2}}))
    monkeypatch.setattr(RB, "ensure_private_dir",
                        lambda p, mode=0o700: (Path(p).mkdir(parents=True, exist_ok=True),
                                               Path(p))[1])
    monkeypatch.setattr(RB, "rsi_r2_calibration_evidence_dir", lambda: cal)
    monkeypatch.setattr(RB, "rsi_r2_baseline_evidence_dir",
                        lambda: tmp_path / "evidence" / "baseline")
    monkeypatch.setattr(RB, "rsi_r2_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(RB, "SessionLedger", _DummyLedger)
    monkeypatch.setattr(RB, "TrackContainer", _FakeContainer)
    monkeypatch.setattr(RB, "TrackSessionRunner", _BoomRunner)
    monkeypatch.setattr(RB, "_cleanup_network", lambda n: None)
    import scripts.track.items.push.run_engineering_push as EP
    monkeypatch.setattr(EP, "_ensure_internal_network", lambda: "net")
    monkeypatch.setattr(EP, "_start_sidecar_proxy",
                        lambda **k: ("127.0.0.1", 1))
    monkeypatch.setattr(EP, "_stop_sidecar", lambda: None)


def test_runner_exception_still_writes_failed_loop_result(monkeypatch, tmp_path: Path):
    _fake_install(monkeypatch, tmp_path)
    rc = RB.run_task("D3", force=True)
    assert rc == 2
    p = tmp_path / "evidence" / "baseline" / "D3" / "loop_result.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    assert doc["state"] == "FAILED"
    assert doc["failure_class"] == "instrument"
    assert doc["attempts"] == 1


def test_skip_does_not_bypass_failed_previous(monkeypatch, tmp_path: Path):
    _fake_install(monkeypatch, tmp_path)
    root = tmp_path / "evidence" / "baseline" / "D3"
    _write(root / "loop_result.json", {"state": "FAILED"})
    rc = RB.run_task("D3", force=False)     # 必须重跑而不是 skip
    assert rc == 2
    doc = json.loads((root / "loop_result.json").read_text(encoding="utf-8"))
    assert doc["state"] == "FAILED" and doc["attempts"] == 1


def test_shim_rejects_no_real_stepping():
    results = {"obj_end_xyz": [0.05, -0.05, 0.094],
               "metrics": {"end_z": 0.094}}
    fake_shim = {"steps": 0, "cube_first": [0.05, -0.05, 0.02],
                 "cube_last": [0.05, -0.05, 0.02]}
    probs = D1._shim_problems(fake_shim, results, None, None)
    assert "SHIM_NO_REAL_STEPS" in probs


def test_shim_accepts_real_trajectory():
    results = {"obj_end_xyz": [0.05, -0.05, 0.094]}
    shim = {"steps": 1200, "cube_first": [0.05, -0.05, 0.02],
            "cube_last": [0.0501, -0.0502, 0.0942]}
    shim_h = {"steps": 1200, "cube_first": [-0.02, 0.06, 0.02],
              "cube_last": [-0.0199, 0.0601, 0.0581]}
    hidden = {"obj_end_xyz": [-0.02, 0.06, 0.0582]}
    assert D1._shim_problems(shim, results, shim_h, hidden) == []


def test_shim_rejects_missing_hidden_run():
    results = {"obj_end_xyz": [0.05, -0.05, 0.094]}
    shim = {"steps": 1200, "cube_first": [0.05, -0.05, 0.02],
            "cube_last": [0.0501, -0.0502, 0.0942]}
    probs = D1._shim_problems(shim, results, {"steps": 0}, None)
    assert "SHIM_HIDDEN_NO_REAL_STEPS" in probs
    assert "SHIM_HIDDEN_NO_CUBE_TRACE" in probs


def test_shim_rejects_position_mismatch():
    results = {"obj_end_xyz": [0.05, -0.05, 0.094]}
    shim = {"steps": 1200, "cube_first": [0.05, -0.05, 0.02],
            "cube_last": [0.30, -0.05, 0.30]}
    probs = D1._shim_problems(shim, results, None, None)
    assert any(p.startswith("SHIM_POSITION_MISMATCH") for p in probs)
