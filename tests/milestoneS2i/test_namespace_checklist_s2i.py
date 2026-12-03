"""S2i AC-03：账套 2919（rsi_s2i）登记完整性——漏一处必红。

镜像 tests/milestoneS2h/test_namespace_checklist_s2h.py 的七项口径。
"""
from __future__ import annotations

import pytest

from orchestrator.common import runtime_paths as rp
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_S2I, RSI_S2I_HARD_CAP,
                                               RSI_S2I_NAMESPACE, RSI_S2I_TASK_CAPS,
                                               QuotaLedger)


def test_ledger_phase_and_caps():
    assert LEDGER_RSI_S2I == 2919
    assert RSI_S2I_HARD_CAP == 100
    assert RSI_S2I_NAMESPACE.hard_cap == 100
    assert RSI_S2I_NAMESPACE.normal_budget == 100
    # 计划 §5 基线段 2/4/2/40/0/12/40=100；按 S2h 教训一次给余量（分配帽之和可
    # 超额认购 116，总花费由全局硬帽 100 经 preflight 强制；战役中不上调硬帽）。
    assert dict(RSI_S2I_TASK_CAPS) == {1: 4, 2: 8, 3: 4, 4: 48, 5: 0, 6: 12, 7: 40}
    assert sum(RSI_S2I_TASK_CAPS.values()) == 116  # 超额认购 16，全局硬帽仍 100
    assert all(v <= RSI_S2I_HARD_CAP for v in RSI_S2I_TASK_CAPS.values())


def test_three_sealed_sets_include_2919():
    assert RSI_S2I_NAMESPACE.in_sealed_set() is True
    assert RSI_S2I_NAMESPACE.uses_batch_occupancy() is True
    assert RSI_S2I_NAMESPACE.in_sealed_set_for_read() is True


def test_classmethod_and_isolation_dispatch():
    led = QuotaLedger.rsi_s2i()
    assert led is not None and led.ns.phase == 2919
    rp.assert_rsi_s2i_roots_isolated()


def test_ledger_path_in_own_root_and_isolated():
    root = rp.rsi_s2i_root().resolve(strict=False)
    p = rp.rsi_s2i_ledger_path()
    assert p.resolve(strict=False).is_relative_to(root)
    assert p.parent == rp.rsi_s2i_quota_dir()
    for other in (rp.rsi_s2h_root(), rp.rsi_r2_root(), rp.rsi_s2e_root(),
                  rp.rsi_s2f_root(), rp.rsi_s2g_root()):
        assert root != other.resolve(strict=False)
    assert rp.rsi_s2i_baseline_prereg_dir().resolve(strict=False) != \
        rp.rsi_s2h_baseline_prereg_dir().resolve(strict=False)


def test_all_s2i_subdirs_registered():
    for name in ("quota", "quota/approvals", "quota/gateway_state",
                 "prereg", "prereg/baseline", "prereg/campaign",
                 "evidence", "evidence/baseline", "evidence/confirm",
                 "evidence/candidate", "evidence/select", "evidence/calibration",
                 "evidence/cost_metering", "evidence/dprime",
                 "sessions", "studies", "briefs", "review", "closeout"):
        assert name in rp._RSI_S2I_SUBDIRS, f"子目录 {name} 未登记"
    for fn in (rp.rsi_s2i_baseline_prereg_dir, rp.rsi_s2i_campaign_prereg_dir,
               rp.rsi_s2i_evidence_root, rp.rsi_s2i_baseline_evidence_dir,
               rp.rsi_s2i_confirm_evidence_dir, rp.rsi_s2i_candidate_evidence_dir,
               rp.rsi_s2i_select_evidence_dir, rp.rsi_s2i_calibration_evidence_dir,
               rp.rsi_s2i_cost_metering_dir, rp.rsi_s2i_dprime_dir,
               rp.rsi_s2i_sessions_dir, rp.rsi_s2i_studies_dir,
               rp.rsi_s2i_briefs_dir, rp.rsi_s2i_review_dir,
               rp.rsi_s2i_closeout_dir, rp.rsi_s2i_gateway_state_path):
        assert callable(fn)


def test_unknown_subdir_rejected():
    with pytest.raises(ValueError):
        rp._s2i_dir("../escape")


def test_phase_exports():
    assert ql.RSI_S2I_HARD_CAP == 100
    assert ql.LEDGER_RSI_S2I == 2919
