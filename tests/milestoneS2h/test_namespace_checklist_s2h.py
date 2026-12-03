"""S2h AC-01：账套 2918（rsi_s2h）登记完整性——漏一处必红。"""
from __future__ import annotations

import pytest

from orchestrator.common import runtime_paths as rp
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_S2H, RSI_S2H_HARD_CAP,
                                               RSI_S2H_NAMESPACE, RSI_S2H_TASK_CAPS,
                                               QuotaLedger)


def test_ledger_phase_and_caps():
    assert LEDGER_RSI_S2H == 2918
    assert RSI_S2H_HARD_CAP == 92
    assert RSI_S2H_NAMESPACE.hard_cap == 92
    assert RSI_S2H_NAMESPACE.normal_budget == 92
    # 计划 §5 原分配 0+8+8+10+2+24+8+32=92；2026-12-03 design 裁 task6 24→44
    # （两级口径：战役硬帽 92 不变；任务级帽是硬帽内分配机制，调整走完整 LOCK 变更链，
    # 带用量论证）。分配帽之和可超硬帽——全局 preflight 仍以 92 为界。
    assert dict(RSI_S2H_TASK_CAPS) == {1: 0, 2: 8, 3: 8, 4: 10,
                                       5: 2, 6: 44, 7: 8, 8: 32}
    assert RSI_S2H_NAMESPACE.hard_cap == 92
    assert all(v <= RSI_S2H_HARD_CAP for v in RSI_S2H_TASK_CAPS.values())


def test_three_sealed_sets_include_2918():
    assert RSI_S2H_NAMESPACE.in_sealed_set() is True
    assert RSI_S2H_NAMESPACE.uses_batch_occupancy() is True
    assert RSI_S2H_NAMESPACE.in_sealed_set_for_read() is True


def test_classmethod_and_isolation_dispatch():
    led = QuotaLedger.rsi_s2h()
    assert led is not None and led.ns.phase == 2918
    rp.assert_rsi_s2h_roots_isolated()


def test_ledger_path_in_own_root_and_isolated():
    root = rp.rsi_s2h_root().resolve(strict=False)
    p = rp.rsi_s2h_ledger_path()
    assert p.resolve(strict=False).is_relative_to(root)
    assert p.parent == rp.rsi_s2h_quota_dir()
    for other in (rp.rsi_r2_root(), rp.rsi_s2e_root(),
                  rp.rsi_s2f_root(), rp.rsi_s2g_root()):
        assert root != other.resolve(strict=False)
    assert rp.rsi_s2h_baseline_prereg_dir().resolve(strict=False) != \
        rp.rsi_r2_baseline_prereg_dir().resolve(strict=False)


def test_all_s2h_subdirs_registered():
    for name in ("quota", "quota/approvals", "quota/gateway_state",
                 "prereg", "prereg/baseline", "prereg/campaign",
                 "evidence", "evidence/baseline", "evidence/confirm",
                 "evidence/candidate", "evidence/select", "evidence/calibration",
                 "evidence/track_hard", "sessions", "studies",
                 "briefs", "review", "closeout"):
        assert name in rp._RSI_S2H_SUBDIRS, f"子目录 {name} 未登记"
    for fn in (rp.rsi_s2h_baseline_prereg_dir, rp.rsi_s2h_campaign_prereg_dir,
               rp.rsi_s2h_evidence_root, rp.rsi_s2h_baseline_evidence_dir,
               rp.rsi_s2h_confirm_evidence_dir, rp.rsi_s2h_candidate_evidence_dir,
               rp.rsi_s2h_select_evidence_dir, rp.rsi_s2h_calibration_evidence_dir,
               rp.rsi_s2h_track_hard_dir, rp.rsi_s2h_sessions_dir,
               rp.rsi_s2h_studies_dir, rp.rsi_s2h_briefs_dir,
               rp.rsi_s2h_review_dir, rp.rsi_s2h_closeout_dir,
               rp.rsi_s2h_gateway_state_path):
        assert callable(fn)


def test_unknown_subdir_rejected():
    with pytest.raises(ValueError):
        rp._s2h_dir("../escape")


def test_phase_exports():
    assert ql.RSI_S2H_HARD_CAP == 92
    assert ql.LEDGER_RSI_S2H == 2918
