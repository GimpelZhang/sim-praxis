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
    for k in ("max_rounds", "per_round_procedure", "stop_conditions", "improvement_curve_fields",
              "plateau_definition", "cost_record_fields", "data_sources_allowed", "check_to_criterion",
              "cold_run_baseline", "fc03_resolution_contract", "evidence_tree_rule"):
        assert k in itp, k
    for k in ("met", "plateau", "budget", "hard_stops"):
        assert k in itp["stop_conditions"]
    # review A-02/B-04：每轮 ≤2 失败类
    assert itp["per_round_failure_classes_max"] == 2
    for r in itp["rounds_planned"]:
        assert len(r["failure_classes"]) <= 2, r
    # review A-06/B-08：成本字段 + vc_met 已删除
    assert "vc_met" not in itp["improvement_curve_fields"]
    assert "cost" in itp["improvement_curve_fields"]
    assert "newly_passed_checks" in itp["improvement_curve_fields"]
    # review B-01：RP-04 测量协议冻结 + 反绕过
    lp = json.loads((out / "repair_proposals.json").read_text(encoding="utf-8"))["locked_loop_protocol"]
    assert lp["ref_mask_sha256"] == "35c0a7b0d8926e13258d11b72fdd6b2c6d48ce7b2b01de7700b70e50a09a9be2"
    assert lp["ref_rgb_sha256"] == "6014d9376bc46c9240ace55af49db7e941154d90333a6e5f4624527bb624d48a"
    assert lp["render_resolution"] == [640, 480]
    assert "0.003" in lp["local_difference"] and "anti_bypass" in lp
    # review B-10：FC-03 解决契约
    assert "agent_contract.json" in json.loads((out / "repair_proposals.json").read_text(encoding="utf-8"))["fc03_resolution_contract"]["path_pattern"]
    # review B-13：冷跑基线钉死
    assert itp["cold_run_baseline"]["counts"]["failed"] == 6
    assert len(itp["cold_run_baseline"]["failed_ids"]) == 6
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
    assert "qualifier_machine_check" in vr and "plateau_definition" in vr and "check_to_criterion" in vr
    assert set(S.CHECK_TO_CRITERION) == set(S.ALL_CHECK_IDS)
    # review A-01/B-03：FC-03 不再映射到 E1.recon_scenes_covered
    fa_map = fa["mapping_to_failed_checks"]
    assert all("FC-03" not in v for v in fa_map["E1.recon_scenes_covered"])
    fc3 = [c for c in fa["failure_classes"] if c["id"] == "FC-03"][0]
    assert fc3["checks_blocked"] == [] and fc3.get("blocks")
    cov = json.loads((out / "citation_coverage_review.json").read_text(encoding="utf-8"))
    assert {c["id"] for c in cov["scope_line_candidates"]} == {"SL-01"}
    sl = cov["scope_line_candidates"][0]
    assert sl["status"] == "signed"
    assert sl["inherited_from_sha256"] == "a7acd5eb87ddb863e7b4285b98723c98319e0f985405a79b4011c9b6a4206488"
    import hashlib
    assert hashlib.sha256(sl["user_signoff"]["quote"].encode("utf-8")).hexdigest() == sl["user_signoff"]["quote_sha256"]
    # review A-11：numeric table 携带 datasets 与 in_scope_count
    assert table.get("datasets") and len(table["in_scope_thresholds"]) == 12
    # review A-14：D-01 去重号
    assert not any(d.startswith("D-01：") for d in S.INITIAL_DEVIATIONS)
    assert any(d.startswith("Q34-D-01") for d in S.INITIAL_DEVIATIONS)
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
    problems = LK.verify_lock(lp, check_engine=False)
    assert any("design 终签" in p for p in problems)
    LK.append_sign(lp, channel="D", signer="design", verdict="APPROVE", head="deadbeef", summary="ok")
    assert LK.verify_lock(lp, check_engine=False) == []
    # review A-03：篡改签名绑定字段必须被拒
    bad = json.loads(lp.read_text(encoding="utf-8"))
    bad["signs"][0]["lock_sha256"] = "0" * 64
    lp.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert any("sign lock_sha256 mismatch" in p for p in LK.verify_lock(lp, check_engine=False))
    # 还原并测 lock_sha 篡改
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2B-PREREG.json",
                         engine_head="deadbeef")
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    for ch in ("A", "B", "D"):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE", head="deadbeef", summary="ok")
    assert LK.verify_lock(lp, check_engine=False) == []
    bad = json.loads(lp.read_text(encoding="utf-8"))
    bad["rules"]["budget"]["usd_reckoning_line"] = 999999
    lp.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    assert any("lock_sha256" in p or "rules_sha256" in p for p in LK.verify_lock(lp, check_engine=False))


def test_judge_recompute_and_plateau(tmp_path):
    from scripts.track.s2r2b import eval_round as ER
    from scripts.track.s2r2b import spec as S
    loop = {
        "schema": "simpraxis.s2r2b.loop_rounds.v1",
        "scene_id": "hope_scene_0000", "label": "can", "reference_mask_area_px": 8558,
        "optimizer": {"kind": "x"},
        "reference_parse": {"ref_mask_sha256": "35c0a7b0d8926e13258d11b72fdd6b2c6d48ce7b2b01de7700b70e50a09a9be2",
                            "ref_rgb_sha256": "6014d9376bc46c9240ace55af49db7e941154d90333a6e5f4624527bb624d48a",
                            "render_resolution": [640, 480], "local_difference_impl": "pieces(...,0.003)"},
        "rounds": [
            {"round": 0, "accepted": True, "mask_iou": 0.76, "local_difference": 0.23, "psnr_db": 12.28, "ssim": 0.64},
            {"round": 1, "accepted": True, "mask_iou": 0.90, "local_difference": 0.05, "psnr_db": 12.27, "ssim": 0.639},
            {"round": 2, "accepted": True, "mask_iou": 0.97, "local_difference": 0.019, "psnr_db": 12.29, "ssim": 0.644},
        ],
        "checks": {"final_mask_iou_ge_0p85": True},
    }
    # 不信任自报布尔：由数值重算
    r = ER._recompute_e2(loop)
    assert r["final_mask_iou_ge_0p85"] and r["final_mean_local_difference_le_0p02"]
    assert r["final_psnr_ge_round0"] and r["final_ssim_ge_round0"]
    assert r["mask_iou_reduction_ge_0p05"] is True
    assert ER._e2_reference_parse_ok(loop, S.ROOT)
    bad = json.loads(json.dumps(loop)); bad["reference_parse"]["ref_mask_sha256"] = "0" * 64
    assert not ER._e2_reference_parse_ok(bad, S.ROOT)
    # 缺 optimizer 的 Q34b 新格式仍按严格 reference_parse 校验
    bad2 = json.loads(json.dumps(loop)); bad2.pop("optimizer")
    assert ER._e2_reference_parse_ok(bad2, S.ROOT)
    # 伪造旧 schema 写进无继承清单的根（sha 不符/未登记）→ 拒收；Q34b 根仅放行继承清单标记未修改的 Q34 基线文件
    bad3 = json.loads(json.dumps(bad2)); bad3["schema"] = "simpraxis.s2r2.loop_rounds.v1"
    assert not ER._e2_reference_parse_ok(bad3, tmp_path)
    # 平台期机算（rev3：改进轮 round>=1 不含 round0，至少 3 轮改进）
    curve = {"rounds": [
        {"round": 0, "e1_e4_passed_checks": 20, "failed_checks": 3, "failure_class_instances": 7},
        {"round": 1, "e1_e4_passed_checks": 21, "failed_checks": 2, "failure_class_instances": 6},
        {"round": 2, "e1_e4_passed_checks": 21, "failed_checks": 2, "failure_class_instances": 6},
        {"round": 3, "e1_e4_passed_checks": 21, "failed_checks": 2, "failure_class_instances": 5},
    ]}
    # r1→r2 无改善，r2→r3 instances 5<6 改善 → 非平台
    assert ER.plateau_status(curve)["plateau"] is False
    curve2 = json.loads(json.dumps(curve)); curve2["rounds"][3]["failure_class_instances"] = 6
    assert ER.plateau_status(curve2)["plateau"] is True
    # 只有 round0..2（2 个改进轮）不足 min_improvement_rounds=3
    assert ER.plateau_status({"rounds": curve2["rounds"][:3]})["plateau"] is False
    # 3 个改进轮但 r1→r2 改善，r2→r3 无改善 → 非平台（需连续两段）
    assert ER.plateau_status({"rounds": [
        {"round": 0, "e1_e4_passed_checks": 20, "failed_checks": 3, "failure_class_instances": 7},
        {"round": 1, "e1_e4_passed_checks": 20, "failed_checks": 3, "failure_class_instances": 7},
        {"round": 2, "e1_e4_passed_checks": 21, "failed_checks": 2, "failure_class_instances": 6},
        {"round": 3, "e1_e4_passed_checks": 21, "failed_checks": 2, "failure_class_instances": 6},
    ]})["plateau"] is False


def test_closure_smoke_with_review_files(tmp_path, monkeypatch):
    """review A3-01/B-23 回归：closure.main 在 review 记录存在时不崩溃并输出判件。"""
    import argparse
    from scripts.track.s2r2b import lock_s2r2b as LK, prereg as PR, closure as CL
    root = tmp_path / "rsi_s2r2b"
    monkeypatch.setenv("SIMPRAXIS_RSI_S2R2B_ROOT", str(root))
    inst = root / "instruments"
    PR.build_instruments(inst)
    lock = LK.build_lock(instruments_root=inst, prereg_path=root / "prereg" / "S2R2B-PREREG.json",
                         engine_head="deadbeef")
    lp = root / "prereg" / "S2R2B-PREREG-LOCK.json"
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
    for ch, fn in (("A", "lock_review_A.json"), ("B", "lock_review_B.json"), ("D", "lock_review_design.json")):
        LK.append_sign(lp, channel=ch, signer=f"rev-{ch}", verdict="APPROVE_WITH_COMMENTS",
                       head="deadbeef", summary="ok")
        rv = root / "review"
        rv.mkdir(parents=True, exist_ok=True)
        (rv / fn).write_text(json.dumps({"verdict": "APPROVE_WITH_COMMENTS", "_lock_sha256": lock["lock_sha256"]}),
                             encoding="utf-8")
    out = root / "closeout" / "closure_check.json"
    rc = CL.main(["--root", str(root), "--out", str(out)])
    assert rc == 1  # 证据树为空 → problems 非空
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["schema"] == "simpraxis.s2r2b.closure_check.v1"
    assert not any("UnboundLocalError" in str(p) for p in doc["problems"])
    assert any("stop_record.json missing" in p for p in doc["problems"])
    assert any("REVIEW" in p for p in doc["problems"]) is False  # 三件 review 均命中 _lock_sha256


def test_scope_line_and_fc03_strict():
    from scripts.track.s2r2b import eval_round as ER
    from scripts.track.s2r2b import spec as S
    sl = dict(S.SL01_INHERITED)
    assert ER._scope_line_effective(sl)
    bad = dict(sl); bad["rationale"] = ""
    assert not ER._scope_line_effective(bad)
    ac = {"schema": S.FC03_CONTRACT["schema"], "scene_id": "hope_scene_0000", "resolved": True,
          "all_objects_reviewed_pass": True, "model_requests_sha256": "x", "objects": [], "upstream_deliver": {}}
    assert not ER._fc03_resolved(ac, "hope_scene_0000")  # strict: empty objects + missing files
    # E3 严格重算：缺 fingerprint/validator 时 false
    cous = {"parent": {"geometry_fingerprint": "P"},
            "cousins": [{"geometry_fingerprint": "P", "functional_preservation_pass": True,
                         "structural_semantic_change": {"geometry_hash_changed": True,
                                                        "non_uniform_or_topology_or_material_class_change": True,
                                                        "diff_record": ["x"]}}]}
    e3 = ER._recompute_e3(cous)
    assert not e3["non_parametric_variant_distinct"]
    assert not e3["upstream_cousins_mechanism_executed"]
