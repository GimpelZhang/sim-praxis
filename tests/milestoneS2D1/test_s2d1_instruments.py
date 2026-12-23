#!/usr/bin/env python3
"""RSI-S2D1 阶段 0 仪器自检（hermetic，0 付费，禁网）。"""
from __future__ import annotations


def test_namespace_2925_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2D1_ROOT", str(tmp_path / "rsi_s2d1"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2D1, QuotaLedger, RSI_S2D1_TASK_CAPS)
    led = QuotaLedger.rsi_s2d1()
    assert LEDGER_RSI_S2D1 == 2925
    assert led.ns.phase == 2925
    assert sum(RSI_S2D1_TASK_CAPS.values()) == led.ns.hard_cap == 60
    from orchestrator.common.runtime_paths import assert_rsi_s2d1_roots_isolated
    assert_rsi_s2d1_roots_isolated()
