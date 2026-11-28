"""S2d AC：账套 2913（rsi_s2d）登记完整性——「新账套必漏一处」必红回归。

覆盖全部登记点：LEDGER 常量/硬帽/NAMESPACE、classmethod、隔离函数、三 sealed 集合、
runtime_paths 族根（与 s2c 及历史族互异）。
"""
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_S2D, RSI_S2D_HARD_CAP,
                                               RSI_S2D_NAMESPACE, QuotaLedger)
from orchestrator.common import runtime_paths as rp


def test_ledger_phase_and_caps():
    assert LEDGER_RSI_S2D == 2913
    assert RSI_S2D_HARD_CAP == 112  # rev6 提帽 96 → rev9 供应商 400 重试 112
    assert RSI_S2D_NAMESPACE.phase == LEDGER_RSI_S2D


def test_classmethod_returns_s2d():
    led = QuotaLedger.rsi_s2d()
    assert led is not None
    assert RSI_S2D_NAMESPACE.phase == LEDGER_RSI_S2D == 2913


def test_three_sealed_sets_include_2913():
    assert RSI_S2D_NAMESPACE.in_sealed_set()
    assert RSI_S2D_NAMESPACE.uses_batch_occupancy()
    assert RSI_S2D_NAMESPACE.in_sealed_set_for_read()


def test_runtime_paths_family_and_isolation():
    # 族函数存在且隔离（与 s2c 及历史族互异互斥）
    rp.assert_rsi_s2d_roots_isolated()
    assert rp.rsi_s2d_root() != rp.rsi_s2c_root()
    assert rp.rsi_s2d_ledger_path().parent == rp.rsi_s2d_quota_dir()
    for fn in (rp.rsi_s2d_evidence_root, rp.rsi_s2d_sessions_dir, rp.rsi_s2d_closeout_dir,
               rp.rsi_s2d_review_dir, rp.rsi_s2d_rules_prereg_dir, rp.rsi_s2d_campaign_prereg_dir):
        assert callable(fn)


def test_isolation_dispatch_present():
    # 隔离 dispatch 对 2913 分支存在（实例化时触发 assert）
    QuotaLedger.rsi_s2d()  # 若未 dispatch/隔离会抛
