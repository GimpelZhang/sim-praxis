#!/usr/bin/env python3
"""RSI-S2-R2b 阶段 0 仪器自检（hermetic，0 付费，禁网）。"""
from __future__ import annotations


def test_namespace_2928_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2B_ROOT", str(tmp_path / "rsi_s2r2b"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2R2B, QuotaLedger, RSI_S2R2B_HARD_CAP,
        RSI_S2R2B_SESSION_CAP, RSI_S2R2B_TASK_CAPS)
    led = QuotaLedger.rsi_s2r2b()
    assert LEDGER_RSI_S2R2B == 2928
    assert led.ns.phase == 2928
    assert sum(RSI_S2R2B_TASK_CAPS.values()) == led.ns.hard_cap == RSI_S2R2B_HARD_CAP == 26
    assert dict(RSI_S2R2B_TASK_CAPS) == {0: 2, 1: 15, 2: 3, 3: 6}
    assert RSI_S2R2B_SESSION_CAP == 26
    from orchestrator.common.runtime_paths import assert_rsi_s2r2b_roots_isolated
    assert_rsi_s2r2b_roots_isolated()

def test_namespace_2928_roots_and_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "rsi_s2r2b"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2B_ROOT", str(root))
    from orchestrator.common.runtime_paths import (
        rsi_s2r2b_closeout_dir, rsi_s2r2b_instruments_dir, rsi_s2r2b_ledger_path,
        rsi_s2r2b_prereg_dir, rsi_s2r2b_review_dir, rsi_s2r2b_root, rsi_s2r2b_runs_dir,
        rsi_s2r2b_visuals_dir, rsi_s2r2b_watchdog_dir)
    assert rsi_s2r2b_root() == root
    for fn in (rsi_s2r2b_closeout_dir, rsi_s2r2b_instruments_dir, rsi_s2r2b_prereg_dir,
               rsi_s2r2b_review_dir, rsi_s2r2b_runs_dir, rsi_s2r2b_visuals_dir,
               rsi_s2r2b_watchdog_dir):
        d = fn()
        assert d.is_dir()
        assert (d.stat().st_mode & 0o777) == 0o700
    assert rsi_s2r2b_ledger_path().parent == root / "quota"
