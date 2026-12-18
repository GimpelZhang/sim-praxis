#!/usr/bin/env python3
"""RSI-S2-R2b 阶段 0 仪器自检（hermetic，0 付费，禁网）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def test_namespace_2928_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2B_ROOT", str(tmp_path / "rsi_s2r2b"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2R2B, QuotaLedger, RSI_S2R2B_HARD_CAP,
        RSI_S2R2B_SESSION_CAP, RSI_S2R2B_TASK_CAPS)
    led = QuotaLedger.rsi_s2r2b()
    assert LEDGER_RSI_S2R2B == 2928
    assert led.ns.phase == 2928
    assert sum(RSI_S2R2B_TASK_CAPS.values()) == led.ns.hard_cap == RSI_S2R2B_HARD_CAP == 26
    assert dict(RSI_S2R2B_TASK_CAPS) == {0: 2, 1: 15, 2: 3, 3: 6}
    assert RSI_S2R2B_SESSION_CAP == 26
    from orchestrator.common.runtime_paths import assert_rsi_s2r2b_roots_isolated
    assert_rsi_s2r2b_roots_isolated()


def test_namespace_2928_roots_and_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "rsi_s2r2b"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2B_ROOT", str(root))
    from orchestrator.common.runtime_paths import (
        rsi_s2r2b_closeout_dir, rsi_s2r2b_instruments_dir, rsi_s2r2b_ledger_path,
        rsi_s2r2b_prereg_dir, rsi_s2r2b_review_dir, rsi_s2r2b_root, rsi_s2r2b_runs_dir,
        rsi_s2r2b_visuals_dir, rsi_s2r2b_watchdog_dir)
    assert rsi_s2r2b_root() == root
    for fn in (rsi_s2r2b_closeout_dir, rsi_s2r2b_instruments_dir, rsi_s2r2b_prereg_dir,
               rsi_s2r2b_review_dir, rsi_s2r2b_runs_dir, rsi_s2r2b_visuals_dir,
               rsi_s2r2b_watchdog_dir):
        d = fn()
        assert d.is_dir()
        assert (d.stat().st_mode & 0o777) == 0o700
    assert rsi_s2r2b_ledger_path().parent == root / "quota"


def test_watch_run_wrapper_exists():
    p = REPO / "scripts/track/s2r2b/watch_run.sh"
    assert p.is_file()
    t = p.read_text(encoding="utf-8")
    assert "rsi_s2r2b_watchdog_dir" in t
    assert "rsi_s2r2b_ledger_path" in t


def test_prereg_tables_and_coverage(tmp_path):
    from scripts.track.s2r2b import prereg as PR
    from scripts.track.s2r2b import spec as S
    out = tmp_path / "instruments"
    manifest = PR.build_instruments(out)
    assert set(manifest["files"]) == {
        "numeric_compare_table.json", "acceptance_criteria.json",
        "failure_analysis.json", "repair_proposals.json", "iteration_protocol.json",
        "q34_baseline_reading.json", "smoke_criteria.json", "blind_review_checklist.json",
        "visual_spec.json", "citation_coverage_review.json"}
    assert {"paper/2611.31098.txt", "paper/2611.31098.pdf"} <= set(manifest.get("sources", {}))
    fa = json.loads((out / "failure_analysis.json").read_text(encoding="utf-8"))
    fids = [c["id"] for c in fa["failure_classes"]]
    assert fids == ["FC-01", "FC-02", "FC-03", "FC-04", "FC-05"]
    rp = json.loads((out / "repair_proposals.json").read_text(encoding="utf-8"))
    assert set(rp["coverage_check"]) == set(fids)
    assert all(rp["coverage_check"][f] for f in fids)  # 每失败类 >=1 修复提案
    assert all(p.get("expected_effect") and p.get("test_method") for p in rp["proposals"])
    itp = json.loads((out / "iteration_protocol.json").read_text(encoding="utf-8"))
    for k in ("max_rounds", "per_round_procedure", "stop_conditions", "improvement_curve_fields"):
        assert k in itp
    for k in ("met", "plateau", "budget", "hard_stops"):
        assert k in itp["stop_conditions"]
    acc = json.loads((out / "acceptance_criteria.json").read_text(encoding="utf-8"))
    assert len(acc["checks"]) == S.CHECKS_TOTAL == 25
    assert [c["id"] for c in acc["checks"]] == S.ALL_CHECK_IDS
    groups = {c["group"] for c in acc["checks"]}
    assert groups == {"E1", "E2", "E3", "E4", "E5"}
    for g, v in S.E_ITEMS.items():
        got = {c["id"].split(".", 1)[1] for c in acc["checks"] if c["group"] == g}
        assert got == set(v["checks"]), (g, got ^ set(v["checks"]))
    table = json.loads((out / "numeric_compare_table.json").read_text(encoding="utf-8"))
    assert table["paper_table_rows_count"] == 66
    assert table["in_scope_count"] if "in_scope_count" in table else True
    assert len(table["in_scope_thresholds"]) == 12
    base = json.loads((out / "q34_baseline_reading.json").read_text(encoding="utf-8"))
    assert base["consistent_with_expected"] is True
    assert base["observed_from_q34_closure"]["passed_checks"] == 22
    assert base["observed_from_q34_closure"]["failed_check_ids"] == sorted(
        S.Q34_BASELINE_READING["failed_check_ids"])
    vr = acc["verdict_rules"]
    assert S.Q34B_ESTABLISHED_QUALIFIER in vr["Q34B_ESTABLISHED"]
    assert "Q34B_PARTIAL" in vr and "SL-01 不影响点 1" in vr["Q34B_PARTIAL"]
    cov = json.loads((out / "citation_coverage_review.json").read_text(encoding="utf-8"))
    assert {c["id"] for c in cov["scope_line_candidates"]} == {"SL-01"}
    sl = cov["scope_line_candidates"][0]
    assert sl["status"] == "signed"
    import hashlib
    assert hashlib.sha256(sl["user_signoff"]["quote"].encode("utf-8")).hexdigest() == sl["user_signoff"]["quote_sha256"]
    blind = json.loads((out / "blind_review_checklist.json").read_text(encoding="utf-8"))
    assert len(blind["items"]) == 12
    assert S.BUDGET["disk_hard_stop_bytes"] == 20 * 1024 ** 3
    assert S.BUDGET["gateway_hard_cap"] == 26 and S.BUDGET["session_cap"] == 26
    assert sum(S.BUDGET["gateway_task_caps"].values()) == 26


def test_lock_build_verify_and_signs(tmp_path, monkeypatch):
    from scripts.track.s2r2b import lock_s2r2b as LK
    from scripts.track.s2r2b import prereg as PR
    root = tmp_path / "rsi_s2r2b"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2B_ROOT", str(root))
    inst = root / "instruments"
    PR.build_instruments(inst)
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2B-PREREG.json",
                         engine_head="deadbeef")
    lp = root / "prereg" / "S2R2B-PREREG-LOCK.json"
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    problems = LK.verify_lock(lp, check_engine=False)
    assert any("双通道签名不足" in p for p in problems)
    for ch in ("A", "B"):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE",
                       head="deadbeef", summary="ok")
    assert LK.verify_lock(lp, check_engine=False) == []
    bad = json.loads(lp.read_text(encoding="utf-8"))
    bad["rules"]["budget"]["usd_reckoning_line"] = 999999
    lp.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert any("lock_sha256" in p or "rules_sha256" in p for p in LK.verify_lock(lp, check_engine=False))
