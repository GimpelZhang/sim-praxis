"""四闸预检与理由码逐码负控（AC-07）。"""
from __future__ import annotations

from scripts.track.s2j import campaigns as C
from scripts.track.s2j import precheck_s2j as P


def test_every_reason_code_has_a_minimal_negative_probe():
    probes = P.reason_code_probes()
    assert set(probes) == set(C.REASON_CODES)
    for code, rec in probes.items():
        assert rec["approved"] is False, code
        assert code in rec["codes"], code


def test_reason_code_gate_passes():
    gate = P._gate_reason_codes()
    assert gate["ok"] is True
    assert gate["missing"] == []


def test_answerability_gate_for_all_campaigns():
    gate = P._gate_answerability()
    assert gate["ok"] is True
    for cid, rec in gate["campaigns"].items():
        assert rec["shape_problems"] == [], cid
        assert rec["stage_problems"] == [], cid
        assert rec["k1_audit"] is True, cid


def test_acceptance_dryrun_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2J_ROOT", str(tmp_path / "s2j"))
    gate = P._gate_acceptance()
    assert gate["ok"] is True
    assert all(v["positive"] == "DONE" for v in gate["campaigns"].values())
