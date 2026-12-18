#!/usr/bin/env python3
"""RSI-S2-R2c 阶段 0 仪器自检（hermetic 优先；对 /mnt 冻结件只读；0 付费，禁网）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _mk_precheck(root: Path, *, disk: int = 123456789000) -> Path:
    p = root / "prereg/precheck_q34c.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": "simpraxis.s2r2c.precheck.v1", "problems": [], "warnings": [],
                             "ok": True, "checks": {"disk_avail_bytes": disk}}), encoding="utf-8")
    return p


def _write_reviews(root: Path, lock: dict, head: str = "deadbeef") -> None:
    rv = root / "review"
    rv.mkdir(parents=True, exist_ok=True)
    for ch, fn in (("A", "lock_review_A.json"), ("B", "lock_review_B.json"), ("D", "lock_review_design.json")):
        (rv / fn).write_text(json.dumps({
            "verdict": "APPROVE_WITH_COMMENTS", "_lock_sha256": lock["lock_sha256"],
            "_rules_sha256": lock["rules_sha256"], "_head": head, "_channel": ch}), encoding="utf-8")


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
        assert_rsi_s2r2c_roots_isolated, rsi_s2r2c_closeout_dir, rsi_s2r2c_diagnosis_dir,
        rsi_s2r2c_instruments_dir, rsi_s2r2c_ledger_path, rsi_s2r2c_prereg_dir,
        rsi_s2r2c_review_dir, rsi_s2r2c_root, rsi_s2r2c_runs_dir, rsi_s2r2c_visuals_dir,
        rsi_s2r2c_watchdog_dir)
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
    q1 = diag["questions"]["q1_repairable_or_fundamental"]
    assert q1["answer"] == "repairable"
    assert q1.get("verification_status") == "path_hypothesis_pending_stage1_rounds"
    assert diag["questions"]["q2_proposals_exhausted_or_fixes_ineffective"]["answer"] == "fixes_ineffective"
    q3 = diag["questions"]["q3_loop_bottleneck"]["answer"]
    assert isinstance(q3, list) and q3
    assert len(diag["evidence_files"]) == len(S.DIAGNOSIS_EVIDENCE_FILES) == 17
    for rel in S.DIAGNOSIS_EVIDENCE_FILES:
        m = diag["evidence_files"][rel]
        assert m["exists"] is True and len(m["sha256"]) == 64
    # 修订口径：E5 失败项补全在 round history；0.1061 中位措辞真实
    hist = {h["round"]: h for h in diag["round_history_summary"]}
    assert "E5.stage_cost_records_complete" in hist[1]["failed_checks"]
    assert "E5.stage_cost_records_complete" not in hist[0]["failed_checks"]
    assert "0.1061" in q1["summary"]
    pdec = json.loads((out / "improvement_path_decision.json").read_text(encoding="utf-8"))
    assert pdec["diagnosis_conclusion"] == "repairable"
    assert pdec["decision"]["decision"] == "continue_improvement"
    assert pdec["decision"]["rounds_planned"][0]["failure_classes"] == ["FC-05"]
    assert pdec["decision"]["rounds_planned"][1]["failure_classes"] == ["FC-03"]
    fa = json.loads((out / "failure_analysis.json").read_text(encoding="utf-8"))
    assert [c["id"] for c in fa["failure_classes"]] == ["FC-01", "FC-02", "FC-03", "FC-04", "FC-05"]
    rp = json.loads((out / "repair_proposals.json").read_text(encoding="utf-8"))
    assert set(rp["coverage_check"]) == {"FC-03", "FC-05"}
    assert all(rp["coverage_check"][f] for f in ("FC-03", "FC-05"))
    lp = rp["locked_measurement_protocol"]
    assert lp["ref_mask_sha256"] == "35c0a7b0d8926e13258d11b72fdd6b2c6d48ce7b2b01de7700b70e50a09a9be2"
    assert lp["ref_rgb_sha256"] == "6014d9376bc46c9240ace55af49db7e941154d90333a6e5f4624527bb624d48a"
    assert lp["render_resolution"] == [640, 480] and "0.003" in lp["local_difference"]
    itp = json.loads((out / "iteration_protocol.json").read_text(encoding="utf-8"))
    assert itp["max_rounds"] is None
    for k in ("met", "budget_exhausted", "hard_stop", "diagnosed_fundamental", "plateau_record_only"):
        assert k in itp["stop_conditions"]
    assert itp["plateau_definition"]["role"].startswith("record_only")
    # rev2/B-01：plateau_definition 停止原因白名单与顶层一致（无 plateau/budget）
    assert itp["plateau_definition"]["stop_record_stop_reason_allowed"] == list(S.STOP_REASONS)
    assert "plateau" not in itp["plateau_definition"]["stop_record_stop_reason_allowed"]
    assert itp["per_round_failure_classes_max"] == 2
    assert set(itp["stop_reasons_allowed"]) == {"met", "budget_exhausted", "hard_stop", "diagnosed_fundamental"}
    assert itp["cold_run_baseline"]["counts"]["failed"] == 6
    assert len(itp["cold_run_baseline"]["failed_ids"]) == 6
    acc = json.loads((out / "acceptance_criteria.json").read_text(encoding="utf-8"))
    assert len(acc["checks"]) == S.CHECKS_TOTAL == 25
    assert [c["id"] for c in acc["checks"]] == S.ALL_CHECK_IDS
    vr = acc["verdict_rules"]
    assert S.Q34C_ESTABLISHED_QUALIFIER in vr["Q34C_ESTABLISHED"]
    assert "Q34C_PARTIAL" in vr and "Q34C_DIAGNOSED_FUNDAMENTAL" in vr
    assert "instrument_status_mechanism" in vr and "scope_line_policy" in vr
    assert acc["per_round_evaluation"]["round0"]["passed_checks"] == 24
    q34b = json.loads((out / "q34b_baseline_reading.json").read_text(encoding="utf-8"))
    assert q34b["consistent_with_expected"] is True
    assert q34b["observed_from_q34b_closure"]["failed_check_ids"] == ["E3.upstream_cousins_mechanism_executed"]
    assert q34b["observed_from_q34b_closure"]["failure_class_counts"] == {
        "FC-01": 0, "FC-02": 0, "FC-03": 2, "FC-04": 0, "FC-05": 1}
    asset = json.loads((out / "asset_policy.json").read_text(encoding="utf-8"))
    assert asset["sam3d_boundary"] and "scene.cousins.variants" in asset["e3_entry"]
    if (Path(S.ROOT) / "prereg/precheck_q34c.json").is_file():
        assert asset["measured_probe"] and asset["measured_probe"].get("probes")
    table = json.loads((out / "numeric_compare_table.json").read_text(encoding="utf-8"))
    assert table["paper_table_rows_count"] == 66 and len(table["in_scope_thresholds"]) == 12
    assert S.BUDGET["gateway_hard_cap"] == 24 and S.BUDGET["session_cap"] == 24
    assert sum(S.BUDGET["gateway_task_caps"].values()) == 24
    assert any(d.startswith("Q34C-D-01") for d in S.INITIAL_DEVIATIONS)


def test_lock_build_verify_and_signs(tmp_path, monkeypatch):
    from scripts.track.s2r2c import lock_s2r2c as LK
    root = tmp_path / "rsi_s2r2c"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(root))
    _mk_precheck(root)
    inst = root / "instruments"
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2C-PREREG.json",
                         engine_head="deadbeef")
    lp = root / "prereg" / "S2R2C-PREREG-LOCK.json"
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    problems = LK.verify_lock(lp, check_engine=False)
    assert any("双通道签名不足" in p for p in problems)
    assert not any("precheck" in p for p in problems)
    for ch in ("A", "B"):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE", head="deadbeef", summary="ok")
    problems = LK.verify_lock(lp, check_engine=False)
    assert any("design 终签" in p for p in problems)
    LK.append_sign(lp, channel="D", signer="design", verdict="APPROVE", head="deadbeef", summary="ok")
    assert LK.verify_lock(lp, check_engine=False) == []
    # 同通道重签保留历史（B-10）
    LK.append_sign(lp, channel="A", signer="rev-A", verdict="APPROVE_WITH_COMMENTS", head="deadbeef", summary="rev2")
    lock2 = json.loads(lp.read_text(encoding="utf-8"))
    assert lock2.get("sign_history") and lock2["sign_history"][-1]["channel"] == "A"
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


def test_lock_verify_fail_closed_on_missing_frozen(tmp_path, monkeypatch):
    """rev2/A-04：删除/缺失冻结件必须 problem，不得 fail-open。"""
    from scripts.track.s2r2c import lock_s2r2c as LK
    from scripts.track.s2r2c import spec as S
    root = tmp_path / "rsi_s2r2c"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(root))
    _mk_precheck(root)
    lock = LK.build_lock(instruments_root=root / "instruments",
                         prereg_path=root / "prereg" / "S2R2C-PREREG.json", engine_head="deadbeef")
    lp = root / "prereg" / "S2R2C-PREREG-LOCK.json"
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    for ch in ("A", "B", "D"):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE", head="deadbeef", summary="ok")
    assert LK.verify_lock(lp, check_engine=False) == []
    # 把 Q34b closure 路径指向不存在：verify 必须报 sha mismatch or missing
    with monkeypatch.context() as m:
        m.setattr(S, "Q34B_CLOSURE_PATH", str(tmp_path / "nope.json"))
        probs = LK.verify_lock(lp, check_engine=False)
        assert any("Q34b closure_check.json" in p for p in probs)
    # 缺 precheck 文件必须 problem
    _p = root / "prereg/precheck_q34c.json"
    assert _p.is_file()
    _p.unlink()
    probs = LK.verify_lock(lp, check_engine=False)
    assert any("precheck_sha256" in p for p in probs)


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


def test_e3_strict_negative_and_positive(tmp_path):
    """rev2/A-01/A-10/B-04：E3 须模块 -m 精确调用 + validator path/sha/ok + 逐表亲 compare/validate。"""
    import hashlib
    from scripts.track.s2r2c import eval_round as ER

    def w(rel, obj):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj), encoding="utf-8")
        return str(p), hashlib.sha256(p.read_bytes()).hexdigest()

    log, log_sha = w("run.log", {"log": "ok"})
    gen, gen_sha = w("cousin_00.json", {"id": 0})
    cmp_p, cmp_sha = w("cmp.json", {"ok": True})
    val_p, val_sha = w("val.json", {"ok": True})
    good = {
        "parent": {"geometry_fingerprint": "P"},
        "cousins": [{
            "id": "cousin_00", "geometry_fingerprint": "C0",
            "functional_preservation_pass": True,
            "upstream_compare_structure": {"ok": True},
            "upstream_validate_cousin": {"ok": True},
            "structural_semantic_change": {"geometry_hash_changed": True,
                                           "non_uniform_or_topology_or_material_class_change": True,
                                           "diff_record": ["material/room change"]}},
            {"id": "cousin_01", "geometry_fingerprint": "C1",
             "functional_preservation_pass": True,
             "upstream_compare_structure": {"ok": True},
             "upstream_validate_cousin": {"ok": True},
             "structural_semantic_change": {"geometry_hash_changed": True,
                                            "non_uniform_or_topology_or_material_class_change": True,
                                            "diff_record": ["material/room change"]}}],
        "upstream_mechanism": {
            "executed": True,
            "command": "envs/recon/bin/python -m calibrated_scene_reconstruction.scene.cousins.variants sessions/hope_scene_0000 --n 2",
            "log_path": log, "log_sha256": log_sha,
            "generated_files": [{"path": gen, "sha256": gen_sha}],
            "validator_outputs": [
                {"tool": "real2sim_harness.cousin_contract.compare_structure", "ok": True, "path": cmp_p, "sha256": cmp_sha},
                {"tool": "real2sim_harness.cousin_contract.validate_cousin", "ok": True, "path": val_p, "sha256": val_sha},
            ],
        },
    }
    e3 = ER._recompute_e3(good)
    assert e3 == {"upstream_cousins_mechanism_executed": True,
                  "functional_preservation_validated": True,
                  "non_parametric_variant_distinct": True}
    # 负控 1：validator 缺 path/sha（最小 JSON 绕过）
    bad = json.loads(json.dumps(good))
    bad["upstream_mechanism"]["validator_outputs"] = [{"ok": True}]
    assert ER._recompute_e3(bad)["upstream_cousins_mechanism_executed"] is False
    # 负控 2：被禁止的 real2sim_harness 命令
    bad = json.loads(json.dumps(good))
    bad["upstream_mechanism"]["command"] = "real2sim_harness cousins sessions/hope_scene_0000 --prompt x"
    assert ER._recompute_e3(bad)["upstream_cousins_mechanism_executed"] is False
    # 负控 3：子串 token 但非 -m 模块调用
    bad = json.loads(json.dumps(good))
    bad["upstream_mechanism"]["command"] = "echo calibrated_scene_reconstruction.scene.cousins.variants"
    assert ER._recompute_e3(bad)["upstream_cousins_mechanism_executed"] is False
    # 负控 4：validator 文件内容 ok=false
    bad_file, bad_sha = w("badval.json", {"ok": False})
    bad = json.loads(json.dumps(good))
    bad["upstream_mechanism"]["validator_outputs"][0].update({"path": bad_file, "sha256": bad_sha})
    assert ER._recompute_e3(bad)["upstream_cousins_mechanism_executed"] is False
    # 负控 5：functional 自报 bool 但 compare_structure ok=false
    bad = json.loads(json.dumps(good))
    bad["cousins"][0]["upstream_compare_structure"] = {"ok": False}
    assert ER._recompute_e3(bad)["functional_preservation_validated"] is False
    # 负控 6：相同 fingerprint
    bad = json.loads(json.dumps(good))
    bad["cousins"][1]["geometry_fingerprint"] = "C0"
    assert ER._recompute_e3(bad)["non_parametric_variant_distinct"] is False


def test_verdict_matrix():
    """rev2/B-05/B-07：判词正/负控（ESTABLISHED 需 stop=met+限定语；PARTIAL 修复；DIAGNOSED_FUNDAMENTAL；仪器状态优先）。"""
    from scripts.track.s2r2c import closure as CL
    from scripts.track.s2r2c import spec as S
    base = dict(p1_fail=[], p8_fail=[], p1_coverage_map={}, p8_coverage_map={},
                effective_criteria={"8-measure-physcal"}, sl_applies_p1=False, sl_applies_p8=True,
                sl01_ok=True, bp=True, stop_reason="met", diag_concl="repairable",
                instrument_status={"instrument_defect": False, "invalid_contaminated": False})
    v = CL.compute_verdicts(**base)
    assert v["verdicts"]["point1"] == "POINT1_ESTABLISHED"
    assert v["verdicts"]["point8"] == "POINT8_PARTIAL"
    assert v["verdicts"]["q34c"] == "Q34C_ESTABLISHED"
    assert v["verdict_text"] == f"Q34C_ESTABLISHED（{S.Q34C_ESTABLISHED_QUALIFIER}）"
    assert v["qualifier_present"] is True
    # stop != met → NOT_ESTABLISHED（即使 25 checks 全过）
    v = CL.compute_verdicts(**{**base, "stop_reason": "budget_exhausted"})
    assert v["verdicts"]["q34c"] == "Q34C_NOT_ESTABLISHED"
    # SL-01 not ok → NOT_ESTABLISHED
    v = CL.compute_verdicts(**{**base, "sl01_ok": False})
    assert v["verdicts"]["q34c"] == "Q34C_NOT_ESTABLISHED"
    # blind fail → NOT_ESTABLISHED
    v = CL.compute_verdicts(**{**base, "bp": False})
    assert v["verdicts"]["q34c"] == "Q34C_NOT_ESTABLISHED"
    # 点 1 有失败且被生效 scope line 覆盖 → PARTIAL
    v = CL.compute_verdicts(**{**base, "p1_fail": ["E3.upstream_cousins_mechanism_executed"],
                               "p1_coverage_map": {"E3.upstream_cousins_mechanism_executed": True},
                               "effective_criteria": {"1-C", "8-measure-physcal"},
                               "sl_applies_p1": True})
    assert v["verdicts"]["point1"] == "POINT1_PARTIAL"
    assert v["verdicts"]["q34c"] == "Q34C_PARTIAL"
    # 点 1 全过但生效 scope line 适用点 1（B-05 PARTIAL 修复）
    v = CL.compute_verdicts(**{**base, "effective_criteria": {"1-A", "8-measure-physcal"},
                               "sl_applies_p1": True})
    assert v["verdicts"]["point1"] == "POINT1_PARTIAL"
    assert v["verdicts"]["q34c"] == "Q34C_PARTIAL"
    # 覆盖不足 → NOT_ESTABLISHED
    v = CL.compute_verdicts(**{**base, "p1_fail": ["E3.upstream_cousins_mechanism_executed"],
                               "p1_coverage_map": {"E3.upstream_cousins_mechanism_executed": False}})
    assert v["verdicts"]["point1"] == "POINT1_NOT_ESTABLISHED"
    # DIAGNOSED_FUNDAMENTAL
    v = CL.compute_verdicts(**{**base, "stop_reason": "diagnosed_fundamental", "diag_concl": "fundamental"})
    assert v["verdicts"]["q34c"] == "Q34C_DIAGNOSED_FUNDAMENTAL"
    # 仪器状态优先
    v = CL.compute_verdicts(**{**base, "instrument_status": {"instrument_defect": True, "invalid_contaminated": False}})
    assert v["verdicts"]["q34c"] == "INSTRUMENT_DEFECT"
    v = CL.compute_verdicts(**{**base, "instrument_status": {"instrument_defect": False, "invalid_contaminated": True}})
    assert v["verdicts"]["q34c"] == "INVALID_CONTAMINATED"


def test_blind_pass_recompute(tmp_path):
    """rev2/A-05：盲评闸门由 raw A/B 与 merged 逐项重算，不信任自报布尔。"""
    from scripts.track.s2r2c import closure as CL
    from scripts.track.s2r2c import spec as S
    cl = json.loads((Path(S.ROOT) / "instruments/blind_review_checklist.json").read_text(encoding="utf-8"))
    ids = [it["id"] for it in cl["items"]]
    assert len(ids) == 12
    (tmp_path / "instruments").mkdir(parents=True, exist_ok=True)
    (tmp_path / "instruments/blind_review_checklist.json").write_text(json.dumps(cl), encoding="utf-8")
    (tmp_path / "review").mkdir(exist_ok=True)
    rawA = {k: 1 for k in ids}; rawA[ids[-1]] = 0  # 11/12
    rawB = dict(rawA); rawB[ids[-1]] = 0           # 11/12 (no disagreement)
    merged_items = {"A": dict(rawA), "B": dict(rawB)}
    merged = {"raw_items": {"A": rawA, "B": rawB}, "items": merged_items, "disagreements": [],
              "pass_rates": {"A": 11 / 12, "B": 11 / 12}, "high_unresolved": [], "e_pass": True}
    (tmp_path / "review/blind_review_A.json").write_text(json.dumps({"channel": "A", "items": rawA}), encoding="utf-8")
    (tmp_path / "review/blind_review_B.json").write_text(json.dumps({"channel": "B", "items": rawB}), encoding="utf-8")
    (tmp_path / "review/blind_review_merged.json").write_text(json.dumps(merged), encoding="utf-8")
    assert CL.blind_pass(tmp_path) is True
    # raw 与 merged raw_items 不一致 → 拒
    bad = json.loads(json.dumps(merged)); bad["raw_items"]["A"][ids[0]] = 0
    (tmp_path / "review/blind_review_merged.json").write_text(json.dumps(bad), encoding="utf-8")
    assert CL.blind_pass(tmp_path) is False
    # 分歧未裁决 → 拒
    rawA2 = dict(rawA); rawA2[ids[-1]] = 1  # A=1, B=0
    merged2 = {"raw_items": {"A": rawA2, "B": rawB}, "items": {"A": dict(rawB), "B": dict(rawB)},
               "disagreements": [], "pass_rates": {"A": 11 / 12, "B": 11 / 12},
               "high_unresolved": [], "e_pass": True}
    (tmp_path / "review/blind_review_A.json").write_text(json.dumps({"channel": "A", "items": rawA2}), encoding="utf-8")
    (tmp_path / "review/blind_review_merged.json").write_text(json.dumps(merged2), encoding="utf-8")
    assert CL.blind_pass(tmp_path) is False
    # 已裁决 → 通过
    merged2["disagreements"] = [{"item": ids[-1], "A": 1, "B": 0, "adjudicated": 0, "by": "design", "reason": "x"}]
    (tmp_path / "review/blind_review_merged.json").write_text(json.dumps(merged2), encoding="utf-8")
    assert CL.blind_pass(tmp_path) is True
    # pass_rate <0.8 → 拒
    rawB3 = {k: 1 for k in ids}; rawB3[ids[0]] = 0; rawB3[ids[1]] = 0; rawB3[ids[2]] = 0; rawB3[ids[-1]] = 0
    merged3 = {"raw_items": {"A": rawA2, "B": rawB3}, "items": {"A": {k: min(rawA2[k], rawB3[k]) for k in ids},
               "B": {k: min(rawA2[k], rawB3[k]) for k in ids}}, "disagreements": [], "high_unresolved": [],
               "pass_rates": {"A": 0.6, "B": 0.6}, "e_pass": False}
    (tmp_path / "review/blind_review_B.json").write_text(json.dumps({"channel": "B", "items": rawB3}), encoding="utf-8")
    (tmp_path / "review/blind_review_merged.json").write_text(json.dumps(merged3), encoding="utf-8")
    assert CL.blind_pass(tmp_path) is False


def test_curve_problems_and_limit(tmp_path):
    """rev2/A-03/A-11/B-05：曲线逐轮重算/证据 sha/失败类 ≤2；record_round 拒绝非法失败类。"""
    import hashlib
    from scripts.track.s2r2c import closure as CL
    from scripts.track.s2r2c import eval_round as ER
    from scripts.track.s2r2c import spec as S
    root = tmp_path
    (root / "runs/round_00").mkdir(parents=True)
    checks = {k: True for k in S.ALL_CHECK_IDS}
    checks["E3.upstream_cousins_mechanism_executed"] = False
    ev = {"schema": S.SCHEMA_ROUND_EVAL, "round": 0, "checks": checks,
          "passed_checks": 24, "failed_checks": 1,
          "failed_check_ids": ["E3.upstream_cousins_mechanism_executed"],
          "e1_e4_passed_checks": 22, "failure_class_counts": {"FC-03": 2, "FC-05": 1},
          "failure_class_instances": 3}
    ep = root / "runs/round_00/evaluation.json"
    ep.write_text(json.dumps(ev), encoding="utf-8")
    esha = hashlib.sha256(ep.read_bytes()).hexdigest()
    curve = {"schema": S.SCHEMA_CURVE, "rounds": [{
        "round": 0, "passed_checks": 24, "failed_checks": 1,
        "failed_check_ids": ["E3.upstream_cousins_mechanism_executed"],
        "e1_e4_passed_checks": 22, "failure_class_instances": 3,
        "failure_class_counts": {"FC-03": 2, "FC-05": 1}, "newly_passed_checks": [],
        "changes": "baseline", "failure_classes_targeted": [], "cost": {},
        "evidence_file": str(ep), "evidence_file_sha256": esha}]}
    (root / "runs/improvement_curve.json").write_text(json.dumps(curve), encoding="utf-8")
    probs, rounds = CL._curve_problems(root, curve)
    assert probs == [] and len(rounds) == 1
    bad = json.loads(json.dumps(curve)); bad["rounds"][0]["passed_checks"] = 25
    assert CL._curve_problems(root, bad)[0]
    bad2 = json.loads(json.dumps(curve)); bad2["rounds"][0]["failure_classes_targeted"] = ["FC-01", "FC-02", "FC-03"]
    assert CL._curve_problems(root, bad2)[0]
    bad3 = json.loads(json.dumps(curve)); bad3["rounds"][0]["evidence_file_sha256"] = "0" * 64
    assert CL._curve_problems(root, bad3)[0]
    # record_round 拒绝 >2 失败类与非法 id
    try:
        ER.record_round(root, 0, ev, changes="x", failure_classes=["FC-01", "FC-02", "FC-03"])
        assert False, "expected failure max 2"
    except SystemExit:
        pass
    try:
        ER.record_round(root, 0, ev, changes="x", failure_classes=["FC-99"])
        assert False, "expected unknown fc"
    except SystemExit:
        pass


def test_scope_line_self_sign_rejected_and_diagnosis_guards(tmp_path):
    """rev2/B-06/B-05/B-07：自签 scope line 拒绝；诊断空证据/不一致被拒；仪器状态证据校验。"""
    from scripts.track.s2r2c import closure as CL
    from scripts.track.s2r2c import spec as S
    q34b = json.loads(Path(S.Q34B_SCOPE_LINES_PATH).read_text(encoding="utf-8"))
    sl01 = next(e for e in q34b["entries"] if e["id"] == "SL-01")
    ok, probs = CL._sl01_inherited_ok(Path(S.ROOT), sl01)
    assert ok, probs
    evil = {"id": "SL-X", "status": "signed", "criterion": "1-C",
            "substitution": "x", "difference": "y", "rationale": "z",
            "user_signoff": {"verdict": "APPROVE", "by": "executor", "at_iso": "2026-12-18",
                             "quote": "self", "quote_sha256": __import__("hashlib").sha256(b"self").hexdigest()}}
    eff, probs = CL._effective_scope_entries([sl01, evil], sl01, True)
    assert [e["id"] for e in eff] == ["SL-01"]
    assert any("non-user-frozen" in p for p in probs)
    # 诊断证据空 → problem
    root = tmp_path / "diag"
    (root / "instruments").mkdir(parents=True)
    diag = {"schema": S.SCHEMA_DIAGNOSIS, "conclusion": "repairable",
            "questions": {
                "q1_repairable_or_fundamental": {"answer": "repairable", "summary": "s"},
                "q2_proposals_exhausted_or_fixes_ineffective": {"answer": "fixes_ineffective", "summary": "s"},
                "q3_loop_bottleneck": {"answer": "x", "summary": "s"}},
            "evidence_files": {}}
    (root / "instruments/diagnosis_report.json").write_text(json.dumps(diag), encoding="utf-8")
    ok, concl, probs = CL._diagnosis_problems(root)
    assert not ok and any("evidence_files empty" in p for p in probs)
    # 仪器状态缺证据 → problem；有证据 → status 生效
    (root / S.INSTRUMENT_STATUS_REL).parent.mkdir(parents=True, exist_ok=True)
    st_doc = {"schema": S.INSTRUMENT_STATUS_SCHEMA, "instrument_defect": True,
              "invalid_contaminated": False, "evidence_files": []}
    (root / S.INSTRUMENT_STATUS_REL).write_text(json.dumps(st_doc), encoding="utf-8")
    st, probs = CL._instrument_status_problems(root)
    assert st["instrument_defect"] is True and any("evidence_files empty" in p for p in probs)


def test_closure_smoke_with_review_files(tmp_path, monkeypatch):
    """closure.main 在 review 记录/诊断报告存在时不崩溃并输出 Q34c 判件。"""
    from scripts.track.s2r2c import lock_s2r2c as LK
    from scripts.track.s2r2c import closure as CL
    root = tmp_path / "rsi_s2r2c"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2C_ROOT", str(root))
    _mk_precheck(root)
    inst = root / "instruments"
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2C-PREREG.json",
                         engine_head="deadbeef")
    lp = root / "prereg" / "S2R2C-PREREG-LOCK.json"
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    for ch in ("A", "B", "D"):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE_WITH_COMMENTS",
                       head="deadbeef", summary="ok")
    _write_reviews(root, lock)
    out = root / "closeout" / "closure_check.json"
    rc = CL.main(["--root", str(root), "--out", str(out)])
    assert rc == 1  # 证据树为空/缺 stop_record → problems 非空
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["schema"] == "simpraxis.s2r2c.closure_check.v1"
    assert not any("UnboundLocalError" in str(p) for p in doc["problems"])
    assert any("stop_record.json missing" in p for p in doc["problems"])
    assert not any(p.startswith("REVIEW:") for p in doc["problems"])
    assert doc["diagnosis"]["conclusion"] == "repairable"
    assert doc["verdicts"]["q34c"] in ("Q34C_NOT_ESTABLISHED", "Q34C_PARTIAL", "Q34C_ESTABLISHED",
                                       "Q34C_DIAGNOSED_FUNDAMENTAL", "INSTRUMENT_DEFECT", "INVALID_CONTAMINATED")
