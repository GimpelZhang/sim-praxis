"""S2e AC-02：账套 2914（rsi_track / RSI-S2e）登记完整性——「新账套必漏一处」必红回归。

覆盖全部登记点：LEDGER 常量/硬帽/task caps、NAMESPACE、classmethod、隔离 dispatch、
三 sealed 判定集、runtime_paths 族根（与 s2d 及历史族互异）与子目录白名单。
"""
from __future__ import annotations

from orchestrator.common import runtime_paths as rp
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (LEDGER_RSI_S2E, RSI_S2E_HARD_CAP,
                                               RSI_S2E_NAMESPACE, RSI_S2E_TASK_CAPS,
                                               QuotaLedger)


def test_ledger_phase_and_caps():
    assert LEDGER_RSI_S2E == 2914
    assert RSI_S2E_HARD_CAP == 40
    assert RSI_S2E_NAMESPACE.hard_cap == 40
    assert RSI_S2E_NAMESPACE.normal_budget == 40
    assert RSI_S2E_NAMESPACE.phase == LEDGER_RSI_S2E


def test_task_caps_sum_is_hard_cap():
    caps = dict(RSI_S2E_TASK_CAPS)
    # task 1(校准+正负控 8)+2(交付件双审 16)+3(修复 8)+4(余 8)=40 == 硬帽
    assert sum(caps.values()) == RSI_S2E_HARD_CAP == 40
    assert set(caps) == {1, 2, 3, 4}


def test_all_three_sealed_sets_include_2914():
    """S2b 事故形状：漏入任一 sealed 判定即落到旧族路径。"""
    assert RSI_S2E_NAMESPACE.in_sealed_set() is True
    assert RSI_S2E_NAMESPACE.uses_batch_occupancy() is True
    assert RSI_S2E_NAMESPACE.in_sealed_set_for_read() is True


def test_classmethod_returns_track_namespace():
    led = QuotaLedger.rsi_track()
    assert led is not None
    assert led.ns.phase == LEDGER_RSI_S2E == 2914


def test_isolation_dispatch_present():
    # 构造器走 assert_rsi_s2e_roots_isolated（写前 fail-fast）——能构造即隔离过
    QuotaLedger.rsi_track()


def test_ledger_path_in_expected_root():
    root = rp.rsi_s2e_root().resolve(strict=False)
    p = rp.rsi_s2e_ledger_path()
    assert p.resolve(strict=False).is_relative_to(root)
    assert p.name == "ledger.jsonl"
    assert p.parent == rp.rsi_s2e_quota_dir()
    assert rp.rsi_s2e_root().resolve(strict=False) != rp.rsi_s2d_root().resolve(strict=False)


def test_all_s2e_subdirs_registered_and_resolvable():
    for name in ("quota", "quota/approvals", "quota/gateway_state",
                 "prereg", "prereg/rules", "prereg/campaign", "evidence",
                 "sessions", "closeout", "briefs", "review",
                 "feasibility", "first_batch"):
        assert name in rp._RSI_S2E_SUBDIRS, f"子目录 {name} 未登记"
    for fn in (rp.rsi_s2e_rules_prereg_dir, rp.rsi_s2e_campaign_prereg_dir,
               rp.rsi_s2e_evidence_root, rp.rsi_s2e_sessions_dir,
               rp.rsi_s2e_closeout_dir, rp.rsi_s2e_briefs_dir,
               rp.rsi_s2e_review_dir, rp.rsi_s2e_feasibility_dir,
               rp.rsi_s2e_first_batch_dir, rp.rsi_s2e_gateway_state_path):
        assert callable(fn)


def test_unknown_subdir_rejected():
    import pytest
    with pytest.raises(ValueError):
        rp._s2e_dir("../escape")


def test_phase_constant_exported_on_module():
    assert ql.RSI_S2E_HARD_CAP == 40
    assert ql.LEDGER_RSI_S2E == 2914
