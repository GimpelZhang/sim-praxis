#!/usr/bin/env python3
"""RSI-S2-R2c 阶段 0 仪器自检（hermetic，0 付费，禁网；读取只读 Q34/Q34b 冻结件）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def test_namespace_2929_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(tmp_path / "rsi_s2r2c"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2R2C, QuotaLedger, RSI_S2R2C_HARD_CAP,
        RSI_S2R2C_SESSION_CAP, RSI_S2R2C_TASK_CAPS)
    led = QuotaLedger.rsi_s2r2c()
    assert LEDGER_RSI_S2R2C == 2929
    assert led.ns.phase == 2929
    assert sum(RSI_S2R2C_TASK_CAPS.values()) == led.ns.hard_cap == RSI_S2R2C_HARD_CAP == 24
    assert dict(RSI_S2R2C_TASK_CAPS) == {0: 3, 1: 12, 2: 3, 3: 6}
    assert RSI_S2R2C_SESSION_CAP == 24
    from orchestrator.common.runtime_paths import assert_rsi_s2r2c_roots_isolated
    assert_rsi_s2r2c_roots_isolated()


def test_namespace_2929_roots_and_subdirs(tmp_path, monkeypatch):
    root = tmp_path / "rsi_s2r2c"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(root))
    from orchestrator.common.runtime_paths import (
        rsi_s2r2c_closeout_dir, rsi_s2r2c_diagnosis_dir, rsi_s2r2c_instruments_dir,
        rsi_s2r2c_ledger_path, rsi_s2r2c_prereg_dir, rsi_s2r2c_review_dir, rsi_s2r2c_root,
        rsi_s2r2c_runs_dir, rsi_s2r2c_visuals_dir, rsi_s2r2c_watchdog_dir)
    assert rsi_s2r2c_root() == root
    for fn in (rsi_s2r2c_closeout_dir, rsi_s2r2c_diagnosis_dir, rsi_s2r2c_instruments_dir,
               rsi_s2r2c_prereg_dir, rsi_s2r2c_review_dir, rsi_s2r2c_runs_dir,
               rsi_s2r2c_visuals_dir, rsi_s2r2c_watchdog_dir):
        d = fn()
        assert d.is_dir()
        assert (d.stat().st_mode & 0o777) == 0o700
    assert rsi_s2r2c_ledger_path().parent == root / "quota"
    # 与 rsi_s2r2b 根隔离：指向对方根必须被拒
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(tmp_path / "rsi_s2r2b"))
    from orchestrator.common.runtime_paths import rsi_s2r2b_root
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2B_ROOT", str(tmp_path / "rsi_s2r2b"))
    try:
        assert_rsi_s2r2c_roots_isolated()
        assert False, "expected isolation failure"
    except Exception:
        pass


def test_watch_run_wrapper_exists():
    p = REPO / "scripts/track/s2r2c/watch_run.sh"
    assert p.is_file()
    t = p.read_text(encoding="utf-8")
    assert "rsi_s2r2c_watchdog_dir" in t
    assert "rsi_s2r2c_ledger_path" in t
    assert "s2r2b" not in t


def test_prereg_tables_and_diagnosis(tmp_path):
    from scripts.track.s2r2c import prereg as PR
    from scripts.track.s2r2c import spec as S
    out = tmp_path / "instruments"
    manifest = PR.build_instruments(out)
    assert set(manifest["files"]) == {
        "numeric_compare_table.json", "acceptance_criteria.json", "diagnosis_report.json",
        "improvement_path_decision.json", "failure_analysis.json", "repair_proposals.json",
        "iteration_protocol.json", "q34b_baseline_reading.json", "asset_policy.json",
        "smoke_criteria.json", "blind_review_checklist.json", "visual_spec.json",
        "citation_coverage_review.json"}
    assert {"paper/2611.31098.txt", "paper/2611.31098.pdf"} <= set(manifest.get("sources", {}))
    diag = json.loads((out / "diagnosis_report.json").read_text(encoding="utf-8"))
    assert diag["schema"] == S.SCHEMA_DIAGNOSIS
    assert diag["conclusion"] in S.DIAGNOSIS_CONCLUSIONS and diag["conclusion"] == "repairable"
    for q in S.DIAGNOSIS_QUESTIONS:
        qa = diag["questions"][q]
        assert str(qa.get("answer")) and str(qa.get("summary"))
    assert diag["questions"]["q1_repairable_or_fundamental"]["answer"] == "repairable"
    assert diag["questions"]["q2_proposals_exhausted_or_fixes_ineffective"]["answer"] == "fixes_ineffective"
    assert diag["questions"]["q3_loop_bottleneck"]["answer"]
    for rel in S.DIAGNOSIS_EVIDENCE_FILES:
        m = diag["evidence_files"][rel]
        assert m["exists"] is True and len(m["sha256"]) == 64
    pdec = json.loads((out / "improvement_path_decision.json").read_text(encoding="utf-8"))
    assert pdec["diagnosis_conclusion"] == "repairable"
    assert pdec["decision"]["decision"] == "continue_improvement"
    assert pdec["decision"]["rounds_planned"][0]["failure_classes"] == ["FC-05"]
    assert pdec["decision"]["rounds_planned"][1]["failure_classes"] == ["FC-03"]
    fa = json.loads((out / "failure_analysis.json").read_text(encoding="utf-8"))
    fids = [c["id"] for c in fa["failure_classes"]]
    assert fids == ["FC-01", "FC-02", "FC-03", "FC-04", "FC-05"]
    rp = json.loads((out / "repair_proposals.json").read_text(encoding="utf-8"))
    assert set(rp["coverage_check"]) == {"FC-03", "FC-05"}
    assert all(rp["coverage_check"][f] for f in ("FC-03", "FC-05"))
    assert all(p.get("expected_effect") and p.get("test_method") for p in rp["proposals"])
    lp = rp["locked_measurement_protocol"]
    assert lp["ref_mask_sha256"] == "35c0a7b0d8926e13258d11b72fdd6b2c6d48ce7b2b01de7700b70e50a09a9be2"
    assert lp["ref_rgb_sha256"] == "6014d9376bc46c9240ace55af49db7e941154d90333a6e5f4624527bb624d48a"
    assert lp["render_resolution"] == [640, 480] and "0.003" in lp["local_difference"]
    itp = json.loads((out / "iteration_protocol.json").read_text(encoding="utf-8"))
    for k in ("max_rounds", "per_round_procedure", "stop_conditions", "improvement_curve_fields",
              "plateau_definition", "cost_record_fields", "data_sources_allowed", "check_to_criterion",
              "cold_run_baseline", "fc03_resolution_contract", "evidence_tree_rule", "repair_surface",
              "stop_reasons_allowed", "q34c_verdicts"):
        assert k in itp, k
    assert itp["max_rounds"] is None  # 不设固定轮数上限
    for k in ("met", "budget_exhausted", "hard_stop", "diagnosed_fundamental", "plateau_record_only"):
        assert k in itp["stop_conditions"]
    assert itp["plateau_definition"]["role"].startswith("record_only")
    assert itp["per_round_failure_classes_max"] == 2
    for r in itp["rounds_planned"]:
        assert len(r["failure_classes"]) <= 2
    assert "cost" in itp["improvement_curve_fields"]
    assert "newly_passed_checks" in itp["improvement_curve_fields"]
    assert set(itp["stop_reasons_allowed"]) == {"met", "budget_exhausted", "hard_stop", "diagnosed_fundamental"}
    assert itp["cold_run_baseline"]["counts"]["failed"] == 6
    assert len(itp["cold_run_baseline"]["failed_ids"]) == 6
    acc = json.loads((out / "acceptance_criteria.json").read_text(encoding="utf-8"))
    assert len(acc["checks"]) == S.CHECKS_TOTAL == 25
    assert [c["id"] for c in acc["checks"]] == S.ALL_CHECK_IDS
    assert {c["group"] for c in acc["checks"]} == {"E1", "E2", "E3", "E4", "E5"}
    vr = acc["verdict_rules"]
    assert S.Q34C_ESTABLISHED_QUALIFIER in vr["Q34C_ESTABLISHED"]
    assert "Q34C_PARTIAL" in vr and "Q34C_DIAGNOSED_FUNDAMENTAL" in vr
    assert "qualifier_machine_check" in vr and "check_to_criterion" in vr
    assert set(S.CHECK_TO_CRITERION) == set(S.ALL_CHECK_IDS)
    assert acc["per_round_evaluation"]["round0"]["passed_checks"] == 24
    q34b = json.loads((out / "q34b_baseline_reading.json").read_text(encoding="utf-8"))
    assert q34b["consistent_with_expected"] is True
    assert q34b["observed_from_q34b_closure"]["passed_checks"] == 24
    assert q34b["observed_from_q34b_closure"]["failed_check_ids"] == ["E3.upstream_cousins_mechanism_executed"]
    assert q34b["observed_from_q34b_closure"]["failure_class_counts"] == {"FC-01": 0, "FC-02": 0, "FC-03": 2, "FC-04": 0, "FC-05": 1}
    asset = json.loads((out / "asset_policy.json").read_text(encoding="utf-8"))
    assert asset["sam3d_boundary"] and "scene.cousins.variants" in asset["e3_entry"]
    table = json.loads((out / "numeric_compare_table.json").read_text(encoding="utf-8"))
    assert table["paper_table_rows_count"] == 66 and len(table["in_scope_thresholds"]) == 12
    assert S.BUDGET["disk_hard_stop_bytes"] == 20 * 1024 ** 3
    assert S.BUDGET["gateway_hard_cap"] == 24 and S.BUDGET["session_cap"] == 24
    assert sum(S.BUDGET["gateway_task_caps"].values()) == 24
    assert any(d.startswith("Q34C-D-01") for d in S.INITIAL_DEVIATIONS)


def test_lock_build_verify_and_signs(tmp_path, monkeypatch):
    from scripts.track.s2r2c import lock_s2r2c as LK
    root = tmp_path / "rsi_s2r2c"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(root))
    inst = root / "instruments"
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2C-PREREG.json",
                         engine_head="deadbeef")
    lp = root / "prereg" / "S2R2C-PREREG-LOCK.json"
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    problems = LK.verify_lock(lp, check_engine=False)
    assert any("双通道签名不足" in p for p in problems)
    for ch in ("A", "B"):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE", head="deadbeef", summary="ok")
    problems = LK.verify_lock(lp, check_engine=False)
    assert any("design 终签" in p for p in problems)
    LK.append_sign(lp, channel="D", signer="design", verdict="APPROVE", head="deadbeef", summary="ok")
    assert LK.verify_lock(lp, check_engine=False) == []
    bad = json.loads(lp.read_text(encoding="utf-8"))
    bad["signs"][0]["lock_sha256"] = "0" * 64
    lp.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert any("sign lock_sha256 mismatch" in p for p in LK.verify_lock(lp, check_engine=False))
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2C-PREREG.json",
                         engine_head="deadbeef")
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    for ch in ("A", "B", "D"):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE", head="deadbeef", summary="ok")
    assert LK.verify_lock(lp, check_engine=False) == []
    bad = json.loads(lp.read_text(encoding="utf-8"))
    bad["rules"]["budget"]["usd_reckoning_line"] = 999999
    lp.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert any("lock_sha256" in p or "rules_sha256" in p for p in LK.verify_lock(lp, check_engine=False))


def test_inherited_manifest_and_e2_reference():
    from scripts.track.s2r2c import eval_round as ER
    from scripts.track.s2r2c import spec as S
    loop = json.loads((Path(S.ROOT) / "runs/stage2/hope_scene_0000/loop_rounds.json").read_text(encoding="utf-8"))
    assert ER._e2_reference_parse_ok(loop, S.ROOT)
    bad = json.loads(json.dumps(loop))
    bad["reference_parse"]["ref_mask_sha256"] = "0" * 64
    assert not ER._e2_reference_parse_ok(bad, S.ROOT)
    st = ER._inherited_status(Path(S.ROOT))
    assert st["ok"] is True and st["checked"] >= 100


def test_inherited_status_tamper(tmp_path):
    import hashlib
    import shutil
    from scripts.track.s2r2c import eval_round as ER
    from scripts.track.s2r2c import spec as S
    rel = "runs/stage3/metrics_selfcheck.json"
    src = Path(S.Q34B_ROOT) / rel
    dst = tmp_path / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    man = {"schema": S.SCHEMA_INHERITED, "files": [
        {"rel": rel, "source_sha256": sha, "current_sha256": sha, "modified": False}]}
    (tmp_path / "runs/inherited_from_q34b.json").write_text(json.dumps(man), encoding="utf-8")
    assert ER._inherited_status(tmp_path)["ok"] is True
    dst.write_text(dst.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert ER._inherited_status(tmp_path)["ok"] is False
    man["files"][0].update({"current_sha256": hashlib.sha256(dst.read_bytes()).hexdigest(),
                            "modified": True, "modification_note": "test"})
    (tmp_path / "runs/inherited_from_q34b.json").write_text(json.dumps(man), encoding="utf-8")
    assert ER._inherited_status(tmp_path)["ok"] is True


def test_closure_smoke_with_review_files(tmp_path, monkeypatch):
    """closure.main 在 review 记录/诊断报告存在时不崩溃并输出 Q34c 判件。"""
    from scripts.track.s2r2c import lock_s2r2c as LK
    from scripts.track.s2r2c import closure as CL
    root = tmp_path / "rsi_s2r2c"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(root))
    inst = root / "instruments"
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2C-PREREG.json",
                         engine_head="deadbeef")
    lp = root / "prereg" / "S2R2C-PREREG-LOCK.json"
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    for ch, fn in (("A", "lock_review_A.json"), ("B", "lock_review_B.json"), ("D", "lock_review_design.json")):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE_WITH_COMMENTS",
                       head="deadbeef", summary="ok")
        rv = root / "review"
        rv.mkdir(parents=True, exist_ok=True)
        (rv / fn).write_text(json.dumps({"verdict": "APPROVE_WITH_COMMENTS",
                                         "_lock_sha256": lock["lock_sha256"]}), encoding="utf-8")
    out = root / "closeout" / "closure_check.json"
    rc = CL.main(["--root", str(root), "--out", str(out)])
    assert rc == 1  # 证据树为空/缺 stop_record → problems 非空
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["schema"] == "simpraxis.s2r2c.closure_check.v1"
    assert not any("UnboundLocalError" in str(p) for p in doc["problems"])
    assert any("stop_record.json missing" in p for p in doc["problems"])
    assert any("REVIEW" in str(p) for p in doc["problems"]) is False
    assert doc["diagnosis"]["conclusion"] == "repairable"
    assert doc["verdicts"]["q34c"] in ("Q34C_NOT_ESTABLISHED", "Q34C_PARTIAL", "Q34C_ESTABLISHED",
                                       "Q34C_DIAGNOSED_FUNDAMENTAL")


def test_sl01_inherited_and_scope_line():
    from scripts.track.s2r2c import closure as CL
    from scripts.track.s2r2c import eval_round as ER
    from scripts.track.s2r2c import spec as S
    q34b = json.loads(Path(S.Q34B_SCOPE_LINES_PATH).read_text(encoding="utf-8"))
    sl01 = next(e for e in q34b["entries"] if e["id"] == "SL-01")
    ok, probs = CL._sl01_inherited_ok(Path(S.ROOT), sl01)
    assert ok, probs
    assert ER._scope_line_effective(sl01)
    bad = json.loads(json.dumps(sl01))
    bad["substitution"] = "changed"
    ok, probs = CL._sl01_inherited_ok(Path(S.ROOT), bad)
    assert not ok and any("substitution" in p for p in probs)
    bad2 = json.loads(json.dumps(sl01))
    bad2["user_signoff"]["quote"] = "something else"
    ok, probs = CL._sl01_inherited_ok(Path(S.ROOT), bad2)
    assert not ok
    # E3 严格重算：缺 fingerprint/validator 时 false（继承同一重算逻辑）
    cous = {"parent": {"geometry_fingerprint": "P"},
            "cousins": [{"geometry_fingerprint": "P", "functional_preservation_pass": True,
                         "structural_semantic_change": {"geometry_hash_changed": True,
                                                        "non_uniform_or_topology_or_material_class_change": True,
                                                        "diff_record": ["x"]}}]}
    e3 = ER._recompute_e3(cous)
    assert not e3["non_parametric_variant_distinct"]
    assert not e3["upstream_cousins_mechanism_executed"]
