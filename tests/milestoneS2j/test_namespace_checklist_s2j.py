"""S2j AC-01：账套 2920（rsi_s2j）登记完整性——漏一处必红。

镜像 tests/milestoneS2i/test_namespace_checklist_s2i.py 的七项口径。
"""
from __future__ import annotations

import pytest

from orchestrator.common import runtime_paths as rp
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_S2J, RSI_S2J_HARD_CAP,
                                               RSI_S2J_NAMESPACE, RSI_S2J_TASK_CAPS,
                                               QuotaLedger)


def test_ledger_phase_and_caps():
    assert LEDGER_RSI_S2J == 2920
    assert RSI_S2J_HARD_CAP == 100
    assert RSI_S2J_NAMESPACE.hard_cap == 100
    assert RSI_S2J_NAMESPACE.normal_budget == 100
    # 计划 §5：阶段 0 4 + 阶段 1 2 + 阶段 2 2 + 基线 40 + 判定 0 + 5b propose 12
    # + 5b confirm 40 = 100（与硬帽相等；未用预留即封存）。
    assert dict(RSI_S2J_TASK_CAPS) == {1: 4, 2: 2, 3: 2, 4: 40, 5: 0, 6: 12, 7: 40}
    assert sum(RSI_S2J_TASK_CAPS.values()) == 100
    assert all(v <= RSI_S2J_HARD_CAP for v in RSI_S2J_TASK_CAPS.values())


def test_three_sealed_sets_include_2920():
    assert RSI_S2J_NAMESPACE.in_sealed_set() is True
    assert RSI_S2J_NAMESPACE.uses_batch_occupancy() is True
    assert RSI_S2J_NAMESPACE.in_sealed_set_for_read() is True


def test_classmethod_and_isolation_dispatch():
    led = QuotaLedger.rsi_s2j()
    assert led is not None and led.ns.phase == 2920
    rp.assert_rsi_s2j_roots_isolated()


def test_ledger_path_in_own_root_and_isolated():
    root = rp.rsi_s2j_root().resolve(strict=False)
    p = rp.rsi_s2j_ledger_path()
    assert p.resolve(strict=False).is_relative_to(root)
    assert p.parent == rp.rsi_s2j_quota_dir()
    for other in (rp.rsi_s2h_root(), rp.rsi_s2i_root(), rp.rsi_r2_root(),
                  rp.rsi_s2e_root(), rp.rsi_s2f_root(), rp.rsi_s2g_root()):
        assert root != other.resolve(strict=False)
    assert rp.rsi_s2j_baseline_prereg_dir().resolve(strict=False) != \
        rp.rsi_s2i_baseline_prereg_dir().resolve(strict=False)


def test_all_s2j_subdirs_registered():
    for name in ("quota", "quota/approvals", "quota/gateway_state",
                 "prereg", "prereg/baseline", "prereg/campaign",
                 "evidence", "evidence/baseline", "evidence/confirm",
                 "evidence/candidate", "evidence/select", "evidence/calibration",
                 "evidence/stage", "evidence/campaigns", "evidence/platform",
                 "sessions", "studies", "briefs", "review", "closeout", "campaigns"):
        assert name in rp._RSI_S2J_SUBDIRS, f"子目录 {name} 未登记"
    for fn in (rp.rsi_s2j_baseline_prereg_dir, rp.rsi_s2j_campaign_prereg_dir,
               rp.rsi_s2j_evidence_root, rp.rsi_s2j_baseline_evidence_dir,
               rp.rsi_s2j_confirm_evidence_dir, rp.rsi_s2j_candidate_evidence_dir,
               rp.rsi_s2j_select_evidence_dir, rp.rsi_s2j_calibration_evidence_dir,
               rp.rsi_s2j_stage_evidence_dir, rp.rsi_s2j_campaigns_evidence_dir,
               rp.rsi_s2j_platform_evidence_dir,
               rp.rsi_s2j_sessions_dir, rp.rsi_s2j_studies_dir,
               rp.rsi_s2j_briefs_dir, rp.rsi_s2j_review_dir,
               rp.rsi_s2j_closeout_dir, rp.rsi_s2j_gateway_state_path):
        assert callable(fn)


def test_unknown_subdir_rejected():
    with pytest.raises(ValueError):
        rp._s2j_dir("../escape")


def test_phase_exports():
    assert ql.RSI_S2J_HARD_CAP == 100
    assert ql.LEDGER_RSI_S2J == 2920
