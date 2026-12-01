"""S2g AC-01：账套 2916（rsi_s2g，流体独立预注册）登记完整性——漏一处必红。"""
from __future__ import annotations

import pytest

from orchestrator.common import runtime_paths as rp
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_S2G, RSI_S2G_HARD_CAP,
                                               RSI_S2G_NAMESPACE, RSI_S2G_TASK_CAPS,
                                               QuotaLedger)


def test_ledger_phase_and_caps():
    assert LEDGER_RSI_S2G == 2916
    assert RSI_S2G_HARD_CAP == 24
    assert RSI_S2G_NAMESPACE.hard_cap == 24
    assert RSI_S2G_NAMESPACE.normal_budget == 24
    # design 2026-12-01：零 LLM 物理段网关帽 0；网关只给审查/补审（16+8=24）
    assert dict(RSI_S2G_TASK_CAPS) == {1: 0, 2: 16, 3: 8}
    assert sum(dict(RSI_S2G_TASK_CAPS).values()) == RSI_S2G_HARD_CAP


def test_three_sealed_sets_include_2916():
    assert RSI_S2G_NAMESPACE.in_sealed_set() is True
    assert RSI_S2G_NAMESPACE.uses_batch_occupancy() is True
    assert RSI_S2G_NAMESPACE.in_sealed_set_for_read() is True


def test_classmethod_and_isolation_dispatch():
    led = QuotaLedger.rsi_s2g()
    assert led is not None and led.ns.phase == 2916
    rp.assert_rsi_s2g_roots_isolated()


def test_ledger_path_in_own_root_and_isolated():
    root = rp.rsi_s2g_root().resolve(strict=False)
    p = rp.rsi_s2g_ledger_path()
    assert p.resolve(strict=False).is_relative_to(root)
    assert p.parent == rp.rsi_s2g_quota_dir()
    assert root != rp.rsi_s2f_root().resolve(strict=False)
    assert root != rp.rsi_s2e_root().resolve(strict=False)
    # S2g LOCK 根与 S2f LOCK 根互异（旧件只读）
    assert rp.rsi_s2g_rules_prereg_dir().resolve(strict=False) != \
        rp.rsi_s2f_rules_prereg_dir().resolve(strict=False)


def test_all_s2g_subdirs_registered():
    for name in ("quota", "quota/approvals", "quota/gateway_state",
                 "prereg", "prereg/rules", "prereg/campaign", "evidence",
                 "sessions", "studies", "briefs", "review", "closeout"):
        assert name in rp._RSI_S2G_SUBDIRS, f"子目录 {name} 未登记"
    for fn in (rp.rsi_s2g_rules_prereg_dir, rp.rsi_s2g_campaign_prereg_dir,
               rp.rsi_s2g_evidence_root, rp.rsi_s2g_sessions_dir,
               rp.rsi_s2g_studies_dir, rp.rsi_s2g_review_dir,
               rp.rsi_s2g_closeout_dir, rp.rsi_s2g_gateway_state_path):
        assert callable(fn)


def test_unknown_subdir_rejected():
    with pytest.raises(ValueError):
        rp._s2g_dir("../escape")


def test_phase_exports():
    assert ql.RSI_S2G_HARD_CAP == 24
    assert ql.LEDGER_RSI_S2G == 2916
