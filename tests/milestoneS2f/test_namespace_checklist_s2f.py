"""S2f AC-01：账套 2915（rsi_s2f）登记完整性——漏一处必红。"""
from __future__ import annotations

import pytest

from orchestrator.common import runtime_paths as rp
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_S2F, RSI_S2F_HARD_CAP,
                                               RSI_S2F_NAMESPACE, RSI_S2F_TASK_CAPS,
                                               QuotaLedger)


def test_ledger_phase_and_caps():
    assert LEDGER_RSI_S2F == 2915
    assert RSI_S2F_HARD_CAP == 48
    assert RSI_S2F_NAMESPACE.hard_cap == 48
    assert RSI_S2F_NAMESPACE.normal_budget == 48
    # rev3：task4 4→6 为一次性仪器修复补审（全局硬帽仍 48，per-task 之和可超硬帽）
    # rev4 追加 task6（T1-2 fresh actor，帽 8）；全局硬帽仍 48 不变
    assert sum(dict(RSI_S2F_TASK_CAPS).values()) == 58
    assert RSI_S2F_HARD_CAP == 48
    assert set(RSI_S2F_TASK_CAPS) == {1, 2, 3, 4, 5, 6}


def test_task_caps_match_plan_segments():
    caps = dict(RSI_S2F_TASK_CAPS)
    # 触觉 8 / 软体 4 / RoboCasa 8 / 孪生 4 / R2 预留 24（Plan §6）
    assert caps == {1: 8, 2: 4, 3: 8, 4: 6, 5: 24, 6: 8}


def test_three_sealed_sets_include_2915():
    assert RSI_S2F_NAMESPACE.in_sealed_set() is True
    assert RSI_S2F_NAMESPACE.uses_batch_occupancy() is True
    assert RSI_S2F_NAMESPACE.in_sealed_set_for_read() is True


def test_classmethod_and_isolation_dispatch():
    led = QuotaLedger.rsi_s2f()
    assert led is not None and led.ns.phase == 2915
    rp.assert_rsi_s2f_roots_isolated()


def test_ledger_path_in_own_root_and_isolated():
    root = rp.rsi_s2f_root().resolve(strict=False)
    p = rp.rsi_s2f_ledger_path()
    assert p.resolve(strict=False).is_relative_to(root)
    assert p.parent == rp.rsi_s2f_quota_dir()
    assert root != rp.rsi_s2e_root().resolve(strict=False)
    # S2f LOCK 根与 S2e LOCK 根互异（旧件只读）
    assert rp.rsi_s2f_rules_prereg_dir().resolve(strict=False) != \
        rp.rsi_s2e_rules_prereg_dir().resolve(strict=False)


def test_all_s2f_subdirs_registered():
    for name in ("quota", "quota/approvals", "quota/gateway_state",
                 "prereg", "prereg/rules", "prereg/campaign", "evidence",
                 "sessions", "studies", "briefs", "review", "closeout"):
        assert name in rp._RSI_S2F_SUBDIRS, f"子目录 {name} 未登记"
    for fn in (rp.rsi_s2f_rules_prereg_dir, rp.rsi_s2f_campaign_prereg_dir,
               rp.rsi_s2f_evidence_root, rp.rsi_s2f_sessions_dir,
               rp.rsi_s2f_studies_dir, rp.rsi_s2f_review_dir,
               rp.rsi_s2f_closeout_dir, rp.rsi_s2f_gateway_state_path):
        assert callable(fn)


def test_unknown_subdir_rejected():
    with pytest.raises(ValueError):
        rp._s2f_dir("../escape")


def test_phase_exports():
    assert ql.RSI_S2F_HARD_CAP == 48
    assert ql.LEDGER_RSI_S2F == 2915
