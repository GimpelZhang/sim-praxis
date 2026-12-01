"""R2-BASELINE-LOCK：封存、双签、锚点与篡改检测（临时根）。"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts.track.r2 import lock_baseline as L


@pytest.fixture()
def r2root(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "rsi_r2"
    monkeypatch.setenv("SIMPRAXIS_RSI_R2_ROOT", str(root))
    return root


def _precheck(task_id: str, kind: str, roles: list[str]) -> dict:
    evidence = ({"official_level": "A5", "hidden_discriminating": True,
                 "rerun_n_diffs": 0, "fingerprint_ok": True}
                if kind == "engineering" else
                {"design_ready": True, "negative_control_non_degenerate": True,
                 "roles_present": roles,
                 "independent_rerun": {"ok": True, "n_diffs": 0}})
    return {"schema": "simpraxis.rsi_r2.precheck.v1", "task_id": task_id,
            "kind": kind, "verdict": "PASS", "evidence": evidence,
            "instance_sha256": "0" * 64,
            "reference_derivation": {"kb_source": "kb", "modifications": "new",
                                     "new_verification_target": "new claim"}}


def _write_prechecks(r2root: Path) -> Path:
    d = r2root / "evidence" / "calibration" / "precheck"
    d.mkdir(parents=True, exist_ok=True)
    (d / "D1.json").write_text(json.dumps(_precheck("D1", "engineering", [])),
                               encoding="utf-8")
    (d / "D2.json").write_text(json.dumps({"schema": "simpraxis.rsi_r2.precheck.v1",
                                           "task_id": "D2", "kind": "engineering",
                                           "verdict": "FAIL", "evidence": {},
                                           "reference_derivation": {"kb_source": "x",
                                                                    "modifications": "x",
                                                                    "new_verification_target": "x"}}),
                               encoding="utf-8")
    (d / "D3.json").write_text(json.dumps(_precheck("D3", "question",
                                                    ["dr_effect", "dr_extrapolation"])),
                               encoding="utf-8")
    (d / "D4.json").write_text(json.dumps(_precheck("D4", "question",
                                                    ["weather_attenuation",
                                                     "detection_degradation"])),
                               encoding="utf-8")
    (d / "D5.json").write_text(json.dumps(_precheck("D5", "question",
                                                    ["scaling_performance",
                                                     "state_consistency"])),
                               encoding="utf-8")
    (d / "D7.json").write_text(json.dumps(_precheck("D7", "question",
                                                    ["deformation_validity",
                                                     "overhang_effect",
                                                     "realtime_performance"])),
                               encoding="utf-8")
    return d


def _h_items() -> list[dict]:
    return [{"id": f"H{i}", "kind": "question", "params": {"seed": 100 + i},
             "expected": {"metric": i}} for i in range(5)]


def test_seal_d_picks_first_five_in_order(r2root: Path):
    d = _write_prechecks(r2root)
    dset = L.seal_d_set(prechecks_dir=d)
    assert dset["ok"] is True
    assert dset["d_ids"] == ["D1", "D3", "D4", "D5", "D7"]


def test_build_requires_both_seals(r2root: Path):
    with pytest.raises(SystemExit):
        L.build(rev=1)
    d = _write_prechecks(r2root)
    L.seal_d_set(prechecks_dir=d)
    with pytest.raises(SystemExit):
        L.build(rev=1)
    L.seal_h_set(items=_h_items())
    out = L.build(rev=1)
    assert out["d_ids"] == ["D1", "D3", "D4", "D5", "D7"]


def test_double_sign_and_verify(r2root: Path):
    d = _write_prechecks(r2root)
    L.seal_d_set(prechecks_dir=d)
    L.seal_h_set(items=_h_items())
    L.build(rev=1)
    assert L.verify()["problems"][0].startswith("SIGNERS<")
    L.sign(signer="executor", role="executor")
    rep = L.verify()
    assert "NO_INDEPENDENT_REVIEWER_SIGN" in rep["problems"]
    L.sign(signer="reviewer", role="reviewer")
    rep = L.verify()
    assert rep["ok"] is True, rep["problems"]
    L.assert_before_paid_session()


def test_h_set_tamper_detected(r2root: Path):
    d = _write_prechecks(r2root)
    L.seal_d_set(prechecks_dir=d)
    L.seal_h_set(items=_h_items())
    L.build(rev=1)
    L.sign(signer="executor", role="executor")
    L.sign(signer="reviewer", role="reviewer")
    p = r2root / "prereg" / "baseline" / "h_set.json"
    p.write_text(p.read_text(encoding="utf-8").replace('"sealed": true',
                                                       '"sealed": false'),
                 encoding="utf-8")
    assert "H_SET_CHANGED" in L.verify()["problems"]


def test_frozen_anchor_tamper_detected(r2root: Path, monkeypatch, tmp_path: Path):
    d = _write_prechecks(r2root)
    L.seal_d_set(prechecks_dir=d)
    L.seal_h_set(items=_h_items())
    L.build(rev=1)
    L.sign(signer="executor", role="executor")
    L.sign(signer="reviewer", role="reviewer")
    fake = tmp_path / "m.py"
    fake.write_text("x = 1\n", encoding="utf-8")
    import hashlib
    sha = hashlib.sha256(fake.read_bytes()).hexdigest()
    assert L.check_frozen_anchors({"m.py": sha}, root=tmp_path) == []
    fake.write_text("x = 2\n", encoding="utf-8")
    assert L.check_frozen_anchors({"m.py": sha}, root=tmp_path) == ["ANCHOR_MISMATCH:m.py"]
