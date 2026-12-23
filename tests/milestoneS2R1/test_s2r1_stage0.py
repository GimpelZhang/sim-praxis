#!/usr/bin/env python3
"""RSI-S2-R1 阶段 0 仪器自检（hermetic，0 付费，禁网）。"""
from __future__ import annotations


def test_namespace_2926_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R1_ROOT", str(tmp_path / "rsi_s2r1"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2R1, QuotaLedger, RSI_S2R1_HARD_CAP,
        RSI_S2R1_SESSION_CAP, RSI_S2R1_TASK_CAPS)
    led = QuotaLedger.rsi_s2r1()
    assert LEDGER_RSI_S2R1 == 2926
    assert led.ns.phase == 2926
    assert sum(RSI_S2R1_TASK_CAPS.values()) == led.ns.hard_cap == RSI_S2R1_HARD_CAP == 60
    assert RSI_S2R1_SESSION_CAP == 36
    from orchestrator.common.runtime_paths import assert_rsi_s2r1_roots_isolated
    assert_rsi_s2r1_roots_isolated()

def test_namespace_2926_roots_and_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "rsi_s2r1"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R1_ROOT", str(root))
    from orchestrator.common.runtime_paths import (
        rsi_s2r1_closeout_dir, rsi_s2r1_instruments_dir, rsi_s2r1_ledger_path,
        rsi_s2r1_prereg_dir, rsi_s2r1_review_dir, rsi_s2r1_root, rsi_s2r1_runs_dir,
        rsi_s2r1_visuals_dir, rsi_s2r1_watchdog_dir)
    assert rsi_s2r1_root() == root
    for fn in (rsi_s2r1_closeout_dir, rsi_s2r1_instruments_dir, rsi_s2r1_prereg_dir,
               rsi_s2r1_review_dir, rsi_s2r1_runs_dir, rsi_s2r1_visuals_dir,
               rsi_s2r1_watchdog_dir):
        d = fn()
        assert d.is_dir()
        assert (d.stat().st_mode & 0o777) == 0o700
    lp = rsi_s2r1_ledger_path()
    assert lp.parent == root / "quota"
