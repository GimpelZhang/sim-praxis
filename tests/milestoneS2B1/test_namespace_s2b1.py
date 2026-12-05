"""账套 2921 与根隔离（AC-01）。"""
from __future__ import annotations

import pytest

from orchestrator.common import runtime_paths as RP
from orchestrator.gateway import quota_ledger as QL


def test_namespace_and_caps():
    assert QL.LEDGER_RSI_S2B1 == 2921
    assert QL.RSI_S2B1_HARD_CAP == 152
    assert QL.RSI_S2B1_NORMAL_BUDGET == 152
    assert sum(QL.RSI_S2B1_TASK_CAPS.values()) == 152
    assert dict(QL.RSI_S2B1_TASK_CAPS) == {
        1: 4, 2: 30, 3: 4, 4: 2, 5: 60, 6: 12, 7: 40}


def test_classmethod_constructs_isolated_root(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B1_ROOT", str(tmp_path / "rsi_s2b1"))
    led = QL.QuotaLedger.rsi_s2b1()
    assert led is not None
    RP.assert_rsi_s2b1_roots_isolated()
    root = RP.rsi_s2b1_root()
    assert root == tmp_path / "rsi_s2b1"
    assert RP.rsi_s2b1_quota_dir().is_dir()
    assert RP.rsi_s2b1_sessions_dir().is_dir()
    assert RP.rsi_s2b1_ledger_path().name == "ledger.jsonl"


def test_root_must_not_nest_history(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B1_ROOT",
                       str(RP.DEFAULT_DATA_ROOT) + "/rsi_s2j/nested")
    with pytest.raises(RP.PhaseRootAliasedError):
        QL.QuotaLedger.rsi_s2b1()


def test_unknown_subdir_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B1_ROOT", str(tmp_path / "root"))
    with pytest.raises(ValueError):
        RP._s2b1_dir("not_a_subdir")
