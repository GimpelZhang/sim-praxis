#!/usr/bin/env python3
"""RSI-S2-R2 阶段 0 仪器自检（hermetic，0 付费，禁网）。"""
from __future__ import annotations


def test_namespace_2927_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2_ROOT", str(tmp_path / "rsi_s2r2"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2R2, QuotaLedger, RSI_S2R2_HARD_CAP,
        RSI_S2R2_SESSION_CAP, RSI_S2R2_TASK_CAPS)
    led = QuotaLedger.rsi_s2r2()
    assert LEDGER_RSI_S2R2 == 2927
    assert led.ns.phase == 2927
    assert sum(RSI_S2R2_TASK_CAPS.values()) == led.ns.hard_cap == RSI_S2R2_HARD_CAP == 60
    assert RSI_S2R2_SESSION_CAP == 30
    from orchestrator.common.runtime_paths import assert_rsi_s2r2_roots_isolated
    assert_rsi_s2r2_roots_isolated()

def test_namespace_2927_roots_and_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "rsi_s2r2"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2_ROOT", str(root))
    from orchestrator.common.runtime_paths import (
        rsi_s2r2_closeout_dir, rsi_s2r2_instruments_dir, rsi_s2r2_ledger_path,
        rsi_s2r2_prereg_dir, rsi_s2r2_review_dir, rsi_s2r2_root, rsi_s2r2_runs_dir,
        rsi_s2r2_visuals_dir, rsi_s2r2_watchdog_dir)
    assert rsi_s2r2_root() == root
    for fn in (rsi_s2r2_closeout_dir, rsi_s2r2_instruments_dir, rsi_s2r2_prereg_dir,
               rsi_s2r2_review_dir, rsi_s2r2_runs_dir, rsi_s2r2_visuals_dir,
               rsi_s2r2_watchdog_dir):
        d = fn()
        assert d.is_dir()
        assert (d.stat().st_mode & 0o777) == 0o700
    assert rsi_s2r2_ledger_path().parent == root / "quota"
