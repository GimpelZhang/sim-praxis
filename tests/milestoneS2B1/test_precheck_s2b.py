"""阶段 2 四闸预检（AC-09）。"""
from __future__ import annotations

from scripts.track.s2b import precheck_s2b as PC
from scripts.track.s2b import dset as DS


def test_state_and_acceptance_gates_green():
    assert PC.gate_state_criteria()["ok"] is True
    dry = PC.gate_acceptance_dryrun()
    assert dry["ok"] is True
    assert dry["positive_control"] is True
    assert all(v is False for v in dry["negative_controls"].values())


def test_answerability_with_five_tasks():
    tasks = []
    for i, slug in enumerate(list(DS.CANDIDATE_POOL)[:5]):
        tasks.append(DS._task_spec(slug, DS.CANDIDATE_POOL[slug],
                                   dual_trial=False, hidden_seed=1000 + i))
    gate = PC.gate_answerability({"tasks": tasks})
    assert gate["ok"] is True
    assert gate["n_tasks"] == 5


def test_answerability_flags_missing_fields():
    gate = PC.gate_answerability({"tasks": [{"task_id": "x"}]})
    assert gate["ok"] is False
    assert any("TASKS_LT_5" == p for p in gate["problems"])
    assert any("MISSING_OBJECTIVE" in p for p in gate["problems"])


def test_precheck_requires_calibration(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B1_ROOT", str(tmp_path / "root"))
    res = PC.precheck(d_set_path=tmp_path / "missing.json")
    assert res["ok"] is False
    assert "calibration_first" in res["problems"]
