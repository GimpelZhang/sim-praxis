"""R2 AC-01：账套 2917（rsi_r2）登记完整性——漏一处必红。"""
from __future__ import annotations

import pytest

from orchestrator.common import runtime_paths as rp
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_R2, RSI_R2_HARD_CAP,
                                               RSI_R2_NAMESPACE, RSI_R2_TASK_CAPS,
                                               QuotaLedger)


def test_ledger_phase_and_caps():
    assert LEDGER_RSI_R2 == 2917
    assert RSI_R2_HARD_CAP == 72
    assert RSI_R2_NAMESPACE.hard_cap == 72
    assert RSI_R2_NAMESPACE.normal_budget == 72
    # 2026-12-02 用户裁决：从 proposer/confirm 划拨 10 次到基线复审（硬帽 72 不变）
    assert dict(RSI_R2_TASK_CAPS) == {1: 34, 2: 0, 3: 38}
    assert sum(dict(RSI_R2_TASK_CAPS).values()) == RSI_R2_HARD_CAP


def test_three_sealed_sets_include_2917():
    assert RSI_R2_NAMESPACE.in_sealed_set() is True
    assert RSI_R2_NAMESPACE.uses_batch_occupancy() is True
    assert RSI_R2_NAMESPACE.in_sealed_set_for_read() is True


def test_classmethod_and_isolation_dispatch():
    led = QuotaLedger.rsi_r2()
    assert led is not None and led.ns.phase == 2917
    rp.assert_rsi_r2_roots_isolated()


def test_ledger_path_in_own_root_and_isolated():
    root = rp.rsi_r2_root().resolve(strict=False)
    p = rp.rsi_r2_ledger_path()
    assert p.resolve(strict=False).is_relative_to(root)
    assert p.parent == rp.rsi_r2_quota_dir()
    for other in (rp.rsi_s2e_root(), rp.rsi_s2f_root(), rp.rsi_s2g_root()):
        assert root != other.resolve(strict=False)
    assert rp.rsi_r2_baseline_prereg_dir().resolve(strict=False) != \
        rp.rsi_s2g_rules_prereg_dir().resolve(strict=False)


def test_all_r2_subdirs_registered():
    for name in ("quota", "quota/approvals", "quota/gateway_state",
                 "prereg", "prereg/baseline", "prereg/campaign",
                 "evidence", "evidence/baseline", "evidence/confirm",
                 "evidence/candidate", "evidence/select", "evidence/calibration",
                 "sessions", "briefs", "review", "closeout"):
        assert name in rp._RSI_R2_SUBDIRS, f"子目录 {name} 未登记"
    for fn in (rp.rsi_r2_baseline_prereg_dir, rp.rsi_r2_campaign_prereg_dir,
               rp.rsi_r2_evidence_root, rp.rsi_r2_baseline_evidence_dir,
               rp.rsi_r2_confirm_evidence_dir, rp.rsi_r2_candidate_evidence_dir,
               rp.rsi_r2_select_evidence_dir, rp.rsi_r2_sessions_dir,
               rp.rsi_r2_briefs_dir, rp.rsi_r2_review_dir,
               rp.rsi_r2_closeout_dir, rp.rsi_r2_gateway_state_path):
        assert callable(fn)


def test_unknown_subdir_rejected():
    with pytest.raises(ValueError):
        rp._r2_dir("../escape")


def test_phase_exports():
    assert ql.RSI_R2_HARD_CAP == 72
    assert ql.LEDGER_RSI_R2 == 2917
