#!/usr/bin/env python3
"""RSI-S2-R2 阶段 0 仪器自检（hermetic，0 付费，禁网）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def test_namespace_2927_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2_ROOT", str(tmp_path / "rsi_s2r2"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2R2, QuotaLedger, RSI_S2R2_HARD_CAP,
        RSI_S2R2_SESSION_CAP, RSI_S2R2_TASK_CAPS)
    led = QuotaLedger.rsi_s2r2()
    assert LEDGER_RSI_S2R2 == 2927
    assert led.ns.phase == 2927
    assert sum(RSI_S2R2_TASK_CAPS.values()) == led.ns.hard_cap == RSI_S2R2_HARD_CAP == 60
    assert RSI_S2R2_SESSION_CAP == 30
    from orchestrator.common.runtime_paths import assert_rsi_s2r2_roots_isolated
    assert_rsi_s2r2_roots_isolated()


def test_namespace_2927_roots_and_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "rsi_s2r2"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2_ROOT", str(root))
    from orchestrator.common.runtime_paths import (
        rsi_s2r2_closeout_dir, rsi_s2r2_instruments_dir, rsi_s2r2_ledger_path,
        rsi_s2r2_prereg_dir, rsi_s2r2_review_dir, rsi_s2r2_root, rsi_s2r2_runs_dir,
        rsi_s2r2_visuals_dir, rsi_s2r2_watchdog_dir)
    assert rsi_s2r2_root() == root
    for fn in (rsi_s2r2_closeout_dir, rsi_s2r2_instruments_dir, rsi_s2r2_prereg_dir,
               rsi_s2r2_review_dir, rsi_s2r2_runs_dir, rsi_s2r2_visuals_dir,
               rsi_s2r2_watchdog_dir):
        d = fn()
        assert d.is_dir()
        assert (d.stat().st_mode & 0o777) == 0o700
    assert rsi_s2r2_ledger_path().parent == root / "quota"


def test_watch_run_wrapper_exists():
    p = REPO / "scripts/track/s2r2/watch_run.sh"
    assert p.is_file()
    t = p.read_text(encoding="utf-8")
    assert "rsi_s2r2_watchdog_dir" in t
    assert "rsi_s2r2_ledger_path" in t


def test_prereg_tables_and_coverage(tmp_path):
    from scripts.track.s2r2 import prereg as PR
    from scripts.track.s2r2 import spec as S
    out = tmp_path / "instruments"
    (out / "paper").mkdir(parents=True, exist_ok=True)
    for rel in ("paper/2611.31098.txt", "paper/2611.31098.pdf"):
        src = Path("/mnt/artifacts/simpraxis/rsi_s2r2/instruments") / rel
        (out / rel).write_bytes(src.read_bytes() if src.is_file() else b"placeholder")
    manifest = PR.build_instruments(out)
    assert set(manifest["files"]) == {
        "numeric_compare_table.json", "acceptance_criteria.json",
        "smoke_criteria.json", "blind_review_checklist.json",
        "visual_spec.json", "citation_coverage_review.json"}
    assert {"paper/2611.31098.txt", "paper/2611.31098.pdf"} <= set(manifest.get("sources", {}))
    table = json.loads((out / "numeric_compare_table.json").read_text(encoding="utf-8"))
    assert table["paper_table_rows_count"] == 6 * 11 == 66
    assert {r["scope_status"] for r in table["paper_table_rows"]} == {"external_anchor_not_evaluable"}
    assert not any(r["evaluable"] for r in table["paper_table_rows"])
    ids = [t["id"] for t in table["in_scope_thresholds"]]
    assert len(ids) == len(set(ids)) == 12
    assert set(table["appendix_d_metrics"]) == set(S.APPENDIX_D_METRICS)
    assert table["acceptance_baseline"]["sha256"]
    acc = json.loads((out / "acceptance_criteria.json").read_text(encoding="utf-8"))
    groups = {c["group"] for c in acc["checks"]}
    assert groups == {"E1", "E2", "E3", "E4", "E5"}
    for g, v in S.E_ITEMS.items():
        got = {c["id"].split(".", 1)[1] for c in acc["checks"] if c["group"] == g}
        assert got == set(v["checks"]), (g, got ^ set(v["checks"]))
    cov = json.loads((out / "citation_coverage_review.json").read_text(encoding="utf-8"))
    crit = {m["criterion"] for m in cov["mapping"]}
    assert {"1-A", "1-B", "1-C", "1-D", "8-impl", "8-measure-twin", "8-measure-physcal"} <= crit
    assert {c["id"] for c in cov["scope_line_candidates"]} == {"SL-01"}
    blind = json.loads((out / "blind_review_checklist.json").read_text(encoding="utf-8"))
    assert len(blind["items"]) == 12
    assert blind["protocol"]["severity_definition"]["HIGH"]
    assert "packet_neutral_path_rule" in blind["protocol"]
    # 判词与 scope line 机判语义：签收 scope line => 最高 PARTIAL；未签收缺口 => NOT_ESTABLISHED
    vr = acc["verdict_rules"]
    for label in ("POINT1_ESTABLISHED", "POINT1_PARTIAL", "POINT1_NOT_ESTABLISHED",
                  "POINT1_INSTRUMENT_DEFECT", "POINT1_INVALID_CONTAMINATED",
                  "POINT8_ESTABLISHED", "POINT8_PARTIAL", "POINT8_NOT_ESTABLISHED",
                  "POINT8_INSTRUMENT_DEFECT", "POINT8_INVALID_CONTAMINATED"):
        assert label in vr
    assert "生效" in vr["POINT1_PARTIAL"] and "blind_review_pass" in vr["POINT1_ESTABLISHED"]
    assert "blind_review_pass" in vr["POINT8_PARTIAL"]
    assert acc["scope_lines_schema"]["effective_definition"].find("quote_sha256") >= 0
    # 钉死场景与 N5
    assert S.PINNED_SCENE_COUNTS == {"Fruits": 1, "HOPE-Video": 2, "ARKitScenes": 2}
    assert len(S.PINNED_SCENE_IDS) == 5
    n5 = [t for t in table["in_scope_thresholds"] if t["id"] == "N5-recon-coverage"][0]
    assert "scenes_total>=5" in n5["threshold"]
    assert S.BUDGET["disk_hard_stop_bytes"] == 20 * 1024 ** 3


def test_lock_build_verify_and_signs(tmp_path, monkeypatch):
    from scripts.track.s2r2 import lock_s2r2 as LK
    from scripts.track.s2r2 import prereg as PR
    root = tmp_path / "rsi_s2r2"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2_ROOT", str(root))
    inst = root / "instruments"
    PR.build_instruments(inst)
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2-PREREG.json",
                         engine_head="deadbeef")
    lp = root / "prereg" / "S2R2-PREREG-LOCK.json"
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
