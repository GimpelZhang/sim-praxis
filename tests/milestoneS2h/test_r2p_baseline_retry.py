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
    return tmp_path


def test_stall_retry_and_supplier_attribution(tmp_roots):
    out = RB.run_one(ITEM, repairs_allowed=2, rerun_cache={})
    assert out["state"] == "DONE", out
    root = rp.rsi_s2h_baseline_evidence_dir() / ITEM["id"]
    loop = json.loads((root / "loop_result.json").read_text())
    assert loop["supplier_stalls"] == 1
    assert loop["first_attempt_stalled"] is True
    assert loop["first_attempt_accepted"] is False
    assert loop["sessions"] == 2
    assert loop["state"] == "DONE"


class _AlwaysStall:
    def __init__(self, *a, **k):
        pass

    def run(self, *, touchpoint, session_dir, request):
        Path(session_dir).mkdir(parents=True, exist_ok=True)
        return {"ok": False, "rc": 124, "response": {}, "usage": {}}


def test_three_stalls_blocked_supplier(tmp_roots, monkeypatch):
    monkeypatch.setattr(RB, "TrackSessionRunner", _AlwaysStall)
    out = RB.run_one(ITEM, repairs_allowed=2, rerun_cache={})
    assert out["state"] == "BLOCKED_SUPPLIER", out
