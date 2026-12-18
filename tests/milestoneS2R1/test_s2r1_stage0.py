#!/usr/bin/env python3
"""RSI-S2-R1 阶段 0 仪器自检（hermetic，0 付费，禁网）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def test_namespace_2926_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R1_ROOT", str(tmp_path / "rsi_s2r1"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2R1, QuotaLedger, RSI_S2R1_HARD_CAP,
        RSI_S2R1_SESSION_CAP, RSI_S2R1_TASK_CAPS)
    led = QuotaLedger.rsi_s2r1()
    assert LEDGER_RSI_S2R1 == 2926
    assert led.ns.phase == 2926
    assert sum(RSI_S2R1_TASK_CAPS.values()) == led.ns.hard_cap == RSI_S2R1_HARD_CAP == 60
    assert RSI_S2R1_SESSION_CAP == 36
    from orchestrator.common.runtime_paths import assert_rsi_s2r1_roots_isolated
    assert_rsi_s2r1_roots_isolated()


def test_namespace_2926_roots_and_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "rsi_s2r1"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R1_ROOT", str(root))
    from orchestrator.common.runtime_paths import (
        rsi_s2r1_closeout_dir, rsi_s2r1_instruments_dir, rsi_s2r1_ledger_path,
        rsi_s2r1_prereg_dir, rsi_s2r1_review_dir, rsi_s2r1_root, rsi_s2r1_runs_dir,
        rsi_s2r1_visuals_dir, rsi_s2r1_watchdog_dir)
    assert rsi_s2r1_root() == root
    for fn in (rsi_s2r1_closeout_dir, rsi_s2r1_instruments_dir, rsi_s2r1_prereg_dir,
               rsi_s2r1_review_dir, rsi_s2r1_runs_dir, rsi_s2r1_visuals_dir,
               rsi_s2r1_watchdog_dir):
        d = fn()
        assert d.is_dir()
        assert (d.stat().st_mode & 0o777) == 0o700
    lp = rsi_s2r1_ledger_path()
    assert lp.parent == root / "quota"


def test_watch_run_wrapper_exists():
    p = REPO / "scripts/track/s2r1/watch_run.sh"
    assert p.is_file()
    assert "rsi_s2r1_watchdog_dir" in p.read_text(encoding="utf-8")


def test_prereg_table_and_thresholds(tmp_path):
    from scripts.track.s2r1 import prereg as PR
    from scripts.track.s2r1 import spec as S
    out = tmp_path / "instruments"
    manifest = PR.build_instruments(out)
    assert set(manifest["files"]) == {
        "numeric_compare_table.json", "smoke_criteria.json",
        "blind_review_checklist.json", "visual_spec.json"}
    table = json.loads((out / "numeric_compare_table.json").read_text(encoding="utf-8"))
    # 论文表格逐项摘录计数：25+16+66+24+20 = 151
    assert len(table["paper_table_rows"]) == 25 + 16 + 66 + 24 + 20
    assert {r["scope_status"] for r in table["paper_table_rows"]} == {
        "out_of_scope_real_robot", "external_anchor_not_evaluable"}
    assert not any(r["evaluable"] for r in table["paper_table_rows"])
    ids = [t["id"] for t in table["in_scope_thresholds"]]
    assert len(ids) == len(set(ids)) == 10
    assert set(S.E1_ITEMS) == {
        "A1-1", "A1-2", "A1-3", "A1-4", "A1-5", "A3-1", "A3-2", "A3-3"}
    assert S.DEGRADATION_ORDER == ["A3-3", "A3-2", "A3-1"]


def test_lock_build_verify_and_signs(tmp_path, monkeypatch):
    from scripts.track.s2r1 import lock_s2r1 as LK
    from scripts.track.s2r1 import prereg as PR
    root = tmp_path / "rsi_s2r1"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R1_ROOT", str(root))
    inst = root / "instruments"
    PR.build_instruments(inst)
    # 覆盖 plan_sha 读取：we use tmp plan? build_lock reads S.PLAN_PATH (exists in env)
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R1-PREREG.json",
                         engine_head="deadbeef")
    lp = root / "prereg" / "S2R1-PREREG-LOCK.json"
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    problems = LK.verify_lock(lp, check_engine=False)
    assert any("双通道签名不足" in p for p in problems)
    for ch in ("A", "B"):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE",
                       head="deadbeef", summary="ok")
    assert LK.verify_lock(lp, check_engine=False) == []
    # 篡改规则 -> rules_sha 不匹配
    bad = json.loads(lp.read_text(encoding="utf-8"))
    bad["rules"]["budget"]["usd_reckoning_line"] = 999999
    lp.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert any("lock_sha256" in p or "rules_sha256" in p for p in LK.verify_lock(lp, check_engine=False))


def test_verdict_precedence_and_axes():
    from scripts.track.s2r1.closure import verdict_from
    e1_all = {k: "complete" for k in ["A1-1", "A1-2", "A1-3", "A1-4", "A1-5", "A3-1", "A3-2", "A3-3"]}
    e2_all = {f"N{i}": {"pass": True} for i in range(1, 11)}
    e2_9 = dict(e2_all); e2_9["N9"] = {"pass": False}
    e2_5 = {f"N{i}": {"pass": i <= 5} for i in range(1, 11)}
    assert verdict_from(e1_all, e2_all) == "REPRODUCED"
    assert verdict_from(e1_all, e2_all, has_registered_deviations=True) == "REPRODUCED_WITH_DEVIATIONS"
    assert verdict_from(e1_all, e2_9, deviations_cover_fail=True) == "REPRODUCED_WITH_DEVIATIONS"
    assert verdict_from(e1_all, e2_9, deviations_cover_fail=True, has_registered_deviations=True) == "REPRODUCED_WITH_DEVIATIONS"
    # E1 部分完成但核心模块 N8/N9/N10 全 fail -> NOT_REPRODUCED
    e1_part = dict(e1_all); e1_part["A1-1"] = "partial"
    e2_core_fail = {f"N{i}": {"pass": i < 8} for i in range(1, 11)}
    assert verdict_from(e1_part, e2_core_fail) == "NOT_REPRODUCED"
    # E1 全完成但 E2 未达多数 -> PARTIAL（非 NOT，核心有过的）
    e2_core_pass = {f"N{i}": {"pass": i in (8, 9)} for i in range(1, 11)}
    assert verdict_from(e1_all, e2_core_pass) == "PARTIAL_REPRODUCTION"
    assert verdict_from(e1_all, e2_all, instrument_defect=True) == "INSTRUMENT_DEFECT"
    assert verdict_from(e1_all, e2_all, contaminated=True) == "INVALID_CONTAMINATED"
