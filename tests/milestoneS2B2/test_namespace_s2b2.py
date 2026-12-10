"""账套 2922 与根隔离（S2-B2 AC-04）。"""
from __future__ import annotations

import pytest

from orchestrator.common import runtime_paths as RP
from orchestrator.gateway import quota_ledger as QL


def test_namespace_and_caps():
    assert QL.LEDGER_RSI_S2B2 == 2922
    assert QL.RSI_S2B2_HARD_CAP == 150
    assert QL.RSI_S2B2_NORMAL_BUDGET == 150
    assert sum(QL.RSI_S2B2_TASK_CAPS.values()) == 150
    assert dict(QL.RSI_S2B2_TASK_CAPS) == {
        1: 2, 2: 30, 3: 4, 4: 2, 5: 60, 6: 12, 7: 40}
    # 注册进封存追加入口（否则 _append 会 raise 未知期号）。
    assert QL.RSI_S2B2_NAMESPACE.in_sealed_set() is True


def test_classmethod_constructs_isolated_root(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B2_ROOT", str(tmp_path / "rsi_s2b2"))
    led = QL.QuotaLedger.rsi_s2b2()
    assert led is not None
    RP.assert_rsi_s2b2_roots_isolated()
    root = RP.rsi_s2b2_root()
    assert root == tmp_path / "rsi_s2b2"
    assert RP.rsi_s2b2_quota_dir().is_dir()
    assert RP.rsi_s2b2_sessions_dir().is_dir()
    assert RP.rsi_s2b2_answers_dir().is_dir()
    assert RP.rsi_s2b2_ledger_path().name == "ledger.jsonl"


def test_root_must_not_nest_history(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B2_ROOT",
                       str(RP.DEFAULT_DATA_ROOT) + "/rsi_s2b1/nested")
    with pytest.raises(RP.PhaseRootAliasedError):
        QL.QuotaLedger.rsi_s2b2()


def test_unknown_subdir_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2B2_ROOT", str(tmp_path / "root"))
    with pytest.raises(ValueError):
        RP._s2b2_dir("not_a_subdir")
