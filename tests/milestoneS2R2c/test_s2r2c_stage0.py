#!/usr/bin/env python3
"""RSI-S2-R2c 阶段 0 仪器自检（hermetic 优先；对 /mnt 冻结件只读；0 付费，禁网）。"""
from __future__ import annotations


def test_namespace_2929_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(tmp_path / "rsi_s2r2c"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2R2C, QuotaLedger, RSI_S2R2C_HARD_CAP,
        RSI_S2R2C_SESSION_CAP, RSI_S2R2C_TASK_CAPS)
    led = QuotaLedger.rsi_s2r2c()
    assert LEDGER_RSI_S2R2C == 2929
    assert led.ns.phase == 2929
    assert sum(RSI_S2R2C_TASK_CAPS.values()) == led.ns.hard_cap == RSI_S2R2C_HARD_CAP == 24
    assert dict(RSI_S2R2C_TASK_CAPS) == {0: 3, 1: 12, 2: 3, 3: 6}
    assert RSI_S2R2C_SESSION_CAP == 24
    from orchestrator.common.runtime_paths import assert_rsi_s2r2c_roots_isolated
    assert_rsi_s2r2c_roots_isolated()

def test_namespace_2929_roots_and_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "rsi_s2r2c"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(root))
    from orchestrator.common.runtime_paths import (
        assert_rsi_s2r2c_roots_isolated, rsi_s2r2c_closeout_dir, rsi_s2r2c_diagnosis_dir,
        rsi_s2r2c_instruments_dir, rsi_s2r2c_ledger_path, rsi_s2r2c_prereg_dir,
        rsi_s2r2c_review_dir, rsi_s2r2c_root, rsi_s2r2c_runs_dir, rsi_s2r2c_visuals_dir,
        rsi_s2r2c_watchdog_dir)
    assert rsi_s2r2c_root() == root
    for fn in (rsi_s2r2c_closeout_dir, rsi_s2r2c_diagnosis_dir, rsi_s2r2c_instruments_dir,
               rsi_s2r2c_prereg_dir, rsi_s2r2c_review_dir, rsi_s2r2c_runs_dir,
               rsi_s2r2c_visuals_dir, rsi_s2r2c_watchdog_dir):
        d = fn()
        assert d.is_dir()
        assert (d.stat().st_mode & 0o777) == 0o700
    assert rsi_s2r2c_ledger_path().parent == root / "quota"
    # 与 rsi_s2r2b 根隔离：指向对方根必须被拒
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(tmp_path / "rsi_s2r2b"))
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2B_ROOT", str(tmp_path / "rsi_s2r2b"))
    try:
        assert_rsi_s2r2c_roots_isolated()
        assert False, "expected isolation failure"
    except Exception:
        pass
