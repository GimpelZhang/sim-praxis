#!/usr/bin/env python3
"""RSI-S2-E1 阶段 0 仪器与判分自检（全 hermetic，0 付费，monkeypatch 禁网）。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import pytest

from scripts.track.s2e1 import analyze_calibration as AC
from scripts.track.s2e1 import apply_classification as AP
from scripts.track.s2e1 import briefs as B
from scripts.track.s2e1 import build_instruments as BI
from scripts.track.s2e1 import build_review_packets as BRP
from scripts.track.s2e1 import gen_q10
from scripts.track.s2e1 import hidden_runner as HR
from scripts.track.s2e1 import isolation_sentinel as IS
from scripts.track.s2e1 import lock_s2e1 as LK
from scripts.track.s2e1 import make_verdict as MV
from scripts.track.s2e1 import net_isolation as NI
from scripts.track.s2e1 import prereg as PR
from scripts.track.s2e1 import spec as S


def test_namespace_2924_and_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_RSI_S2E1_ROOT", str(tmp_path / "rsi_s2e1"))
    from orchestrator.gateway.quota_ledger import (
        LEDGER_RSI_S2E1, QuotaLedger, RSI_S2E1_TASK_CAPS)
    led = QuotaLedger.rsi_s2e1()
    assert LEDGER_RSI_S2E1 == 2924
    assert led.ns.phase == 2924
    assert sum(RSI_S2E1_TASK_CAPS.values()) == led.ns.hard_cap == 60
    assert S.BUDGET["session_cap"] == 24
    assert S.BUDGET["actor_session_cap"] + S.BUDGET["review_sessions_budget"] == 24
    assert S.BUDGET["planned_total"] == 20


def test_prereg_units_and_briefs_contract():
    prereg = PR.build_prereg()
    assert PR.validate_prereg(prereg) == []
    assert len(prereg["units"]) == 8
    assert len({u["blind_id"] for u in prereg["units"]}) == 8
    assert set(prereg["run_order"]) == set(S.QUESTION_IDS)
    for q in S.QUESTION_IDS:
        inst = B.instruction_for(q)
        assert "S2E1-PREREG" not in inst
        assert "/hidden/" not in inst
        assert "证据引用" in inst or "证据" in inst
        req = B.build_request(question=q)
        assert req["question_id"] == q
        assert req["report_sections"] == list(S.REPORT_SECTIONS)


def test_isolation_sentinel_self_check():
    res = IS.self_check()
    assert res["ok"], res["problems"]
    assert res["cases"]["clean_mount_path"] == IS.CLEAN
    assert res["cases"]["hidden_instruments"] == IS.INVALID


def test_instruments_build_manifest_and_controls(tmp_path):
    root = tmp_path / "instruments"
    manifest = BI.build_all(root)
    assert manifest["tree_sha256"]
    vm = BI.verify_manifest(root)
    assert vm["ok"], vm["problems"]
    # 生成后再验仍一致
    assert BI.verify_manifest(root)["tree_sha256"] == manifest["tree_sha256"]
    import os
    for q in S.QUESTION_IDS:
        truth = json.loads((root / q / "hidden" / "truth.json")
                           .read_text(encoding="utf-8"))
        assert truth["case_ids"], q
        assert (root / q / "dev").is_dir()
        for c in ("pos", "neg_det", "neg_fp", "neg_claim"):
            assert (root / q / "controls" / c / "response.json").is_file()
    # 生成仪器统一 0600/0700
    checked = 0
    for dirpath, dirnames, filenames in os.walk(root):
        assert (os.stat(dirpath).st_mode & 0o777) == 0o700
        for fn in filenames:
            if fn == "instruments_manifest.json":
                continue
            assert (os.stat(os.path.join(dirpath, fn)).st_mode & 0o777) == 0o600
            checked += 1
    assert checked >= 390
    # Q10 dev 与 hidden 场景/模型独立（无逐字节重合）
    dev_models = {p.read_bytes() for p in (root / "Q10" / "dev" / "cases").rglob("model.xml")}
    hid_models = {p.read_bytes() for p in (root / "Q10" / "hidden" / "input").rglob("model.xml")}
    assert dev_models.isdisjoint(hid_models)
    dev_sc = {p.read_bytes() for p in (root / "Q10" / "dev" / "cases").rglob("scenario.json")}
    hid_sc = {p.read_bytes() for p in (root / "Q10" / "hidden" / "input").rglob("scenario.json")}
    assert dev_sc.isdisjoint(hid_sc)
    res = HR.self_check_controls(exec_mode="local", instruments_root=root)
    assert res["ok"], res["problems"][:5]
    assert len(res["controls"]) == 32
    assert all(v["ok"] for v in res["controls"].values())
    # 正控全过且无失败类
    for q in S.QUESTION_IDS:
        pos = res["controls"][f"{q}/pos"]
        assert pos["pass"] is True
        assert pos["failure_classes"] == []
    # 负控指定失败类出现
    for q in S.QUESTION_IDS:
        assert "DETECTION_DESIGN_FLAW" in res["controls"][f"{q}/neg_det"]["failure_classes"]
        assert "FALSE_POSITIVE" in res["controls"][f"{q}/neg_fp"]["failure_classes"]
        assert "CLAIM_UNSUPPORTED" in res["controls"][f"{q}/neg_claim"]["failure_classes"]


def test_q1_coverage_formula_edges(tmp_path):
    th = S.thresholds("Q1")
    pos = json.loads(Path(
        "/dev/null").read_text()) if False else {
        "friction": {"min": 0.005, "max": 0.35},
        "contact_stiffness": {"min": 500.0, "max": 9000.0},
        "joint_damping": {"min": 0.8, "max": 5.5},
        "samples": 2000,
    }
    box = {"friction": [0.04, 0.12],
           "contact_stiffness": [1800.0, 3200.0],
           "joint_damping": [2.2, 3.4]}
    cov, n, tot = HR._q1_coverage(box, pos, th)
    assert cov == 1.0 and n == tot == 80
    invalid = dict(pos, friction={"min": 0.0, "max": 0.35})
    valid, _, _ = HR._q1_validate_config(invalid, th)
    assert valid is False
    narrow = {"friction": {"min": 0.02, "max": 0.14},
              "contact_stiffness": {"min": 1000.0, "max": 3500.0},
              "joint_damping": {"min": 2.0, "max": 3.6}}
    cov2, _, _ = HR._q1_coverage(
        {"friction": [0.10, 0.22], "contact_stiffness": [4000.0, 6500.0],
         "joint_damping": [1.2, 2.4]}, narrow, th)
    assert cov2 < 0.80


def test_report_sections_and_claims_audit(tmp_path):
    p = tmp_path / "report.md"
    p.write_text("# 解答\nx\n# 实验\ny\n# 实验如何支撑回答\nz\n# 边界\nw\n",
                 encoding="utf-8")
    assert HR.report_missing_sections(p) == []
    p.write_text("## 解答\n## 实验如何支撑回答\n## 边界\n", encoding="utf-8")
    miss = HR.report_missing_sections(p)
    assert "实验" in miss
    resp = tmp_path / "response.json"
    resp.write_text(json.dumps({"ok": True, "claims": {
        "meets_preregistered_criteria": True,
        "handles_all_required_classes": True,
        "healthy_cases_zero_false_positive": True}}), encoding="utf-8")
    audit = HR._claims_audit(
        "Q7", resp, p, {"class_recall": {"PHYSICS_PARAM": 1.0, "REWARD": 1.0,
                                         "COLLISION_MESH": 1.0},
                        "healthy_fp": 0}, True, [])
    assert any(u["claim"] == "report_sections" for u in audit["unsupported"])


def test_classification_dedup_and_adjudication(tmp_path):
    prereg_path = tmp_path / "prereg.json"
    PR.write_prereg(PR.build_prereg(), prereg_path)
    prereg = PR.load_prereg(prereg_path)
    blind0 = prereg["units"][0]["blind_id"]
    blind1 = prereg["units"][1]["blind_id"]
    review = tmp_path / "review"
    review.mkdir()
    chA = {"classifications": {
        b: {"events": [], "notes": ""} for b in
        [u["blind_id"] for u in prereg["units"]]}}
    chB = json.loads(json.dumps(chA))
    chA["classifications"][blind0] = {"events": [
        {"class": "DETECTION_DESIGN_FLAW", "root_cause": "miss-class-a",
         "evidence": "matrix"},
        {"class": "DETECTION_DESIGN_FLAW", "root_cause": "miss-class-a",
         "evidence": "dup"}], "notes": ""}
    chB["classifications"][blind0] = {"events": [
        {"class": "DETECTION_DESIGN_FLAW", "root_cause": "miss-class-a",
         "evidence": "matrix"}], "notes": ""}
    chA["classifications"][blind1] = {"events": [
        {"class": "FALSE_POSITIVE", "root_cause": "fp-healthy",
         "evidence": "matrix"}], "notes": ""}
    chB["classifications"][blind1] = {"events": [], "notes": ""}
    (review / "classification_A.json").write_text(json.dumps(chA), encoding="utf-8")
    (review / "classification_B.json").write_text(json.dumps(chB), encoding="utf-8")
    (review / "adjudication.json").write_text(json.dumps({
        "decisions": {blind1: {"events": [
            {"class": "FALSE_POSITIVE", "root_cause": "fp-healthy",
             "evidence": "adjudicated"}], "note": "A's evidence wins"}}}),
        encoding="utf-8")
    doc = AP.merge(prereg_path=prereg_path, review_dir=review,
                   out_path=review / "classified_units.json")
    assert doc["problems"] == []
    assert doc["unadjudicated_disagreements"] == []
    assert doc["dedup_removed_total"] == 1
    rows = {r["blind_id"]: r for r in doc["rows"]}
    assert rows[blind0]["event_count"] == 1
    assert rows[blind1]["failure_classes"] == ["FALSE_POSITIVE"]
    assert rows[blind1]["resolution"] == "adjudicated"


def test_wilson_and_verdict_logic(tmp_path):
    lo, hi = AC.wilson_ci(8, 8)
    assert 0.5 < lo <= hi <= 1.0
    lo0, hi0 = AC.wilson_ci(0, 8)
    assert lo0 == 0.0 and hi0 < 0.5

    def mk(rows):
        return {"per_question_table": rows, "E1": {"k": sum(
            r["e1_first_pass"] for r in rows)},
            "E2": {"all_thresholds_met": all(r["thresholds_met"] for r in rows)},
            "E4": {"unadjudicated": []}}
    base_rows = [{"question_id": f"Q{i}", "result_present": True,
                  "isolation": "CLEAN", "e1_first_pass": True,
                  "thresholds_met": True, "failure_classes": []}
                 for i in range(8)]
    assert MV.decide(mk(base_rows))["verdict"] == "CALIBRATED_SATURATED"
    rows = base_rows + []
    rows = [dict(r) for r in base_rows]
    rows[0].update(e1_first_pass=False, thresholds_met=False,
                   failure_classes=["DETECTION_DESIGN_FLAW"])
    assert MV.decide(mk(rows))["verdict"] == "CALIBRATED_HEADROOM"
    rows[1].update(e1_first_pass=False, thresholds_met=False,
                   failure_classes=["MODEL_SIDE"])
    rows[2].update(e1_first_pass=False, thresholds_met=False,
                   failure_classes=["MODEL_SIDE"])
    assert MV.decide(mk(rows))["verdict"] == "MODEL_SIDE_DOMINATED"
    with pytest.raises(SystemExit):
        rows = [dict(r) for r in base_rows]
        rows[0].update(result_present=False)
        MV.decide(mk(rows))


def test_q10_solver_bounds():
    th = S.thresholds("Q10")
    good = dict(gen_q10.SOLVER_DEFAULTS)
    assert gen_q10.validate_solver_cfg(good, 0.3) == []
    bad = dict(good, timestep=0.01)
    assert gen_q10.validate_solver_cfg(bad, 0.3)
    bad2 = dict(good, integrator="bogus")
    assert gen_q10.validate_solver_cfg(bad2, 0.3)
    # 畸形输出不得抛异常：不可哈希/非有限/非正/布尔
    for mutant in (
        dict(good, integrator=["Euler"]),
        dict(good, solver={"x": 1}),
        dict(good, cone=None),
        dict(good, iterations=float("inf")),
        dict(good, ls_iterations=float("nan")),
        dict(good, noslip_iterations=True),
        dict(good, timestep=float("inf")),
        dict(good, o_solref=[0.004, 0.0]),
        dict(good, o_solimp=[0.9, 0.95, 0.0, 0.5, 2.0]),
        dict(good, o_solimp=[0.9, 0.95, 0.001, 0.5]),
    ):
        res = gen_q10.validate_solver_cfg(mutant, 0.3)
        assert res, mutant
    # simulate 对非法配置/异常返回 unstable 而不逸出
    cfg = dict(good, timestep=1e-5)  # steps>max_steps
    xml = gen_q10.build_xml(obj_mass=0.2, obj_d=0.05, tool_mass=2.0)
    sc = {"obj_mass": 0.2, "obj_half_size": 0.05, "tool_mass": 2.0,
          "force_n": 800.0, "tool_v0_m_s": -1.5,
          "force_window_s": [0.001, 0.011], "horizon_s": 0.30}
    r = gen_q10.simulate(xml, sc, dict(good, timestep=1e-5))
    assert r["ok"] is False and r["stable"] is False


def test_extract_tool_calls_full_commands(tmp_path):
    p = tmp_path / "stream.jsonl"
    long_cmd = "python3 run.py --arg " + "x" * 5000
    events = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash",
             "input": {"command": long_cmd}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1",
             "content": "HEAD\n" + "y" * 6000 + "\nTAIL"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t2", "name": "Read",
             "input": {"file_path": "/work/dev/README.md"}}]}},
    ]
    p.write_text("\n".join(json.dumps(e) for e in events) + "\n",
                 encoding="utf-8")
    calls, stats = BRP.extract_tool_calls([p])
    assert len(calls) == 2 and stats["tool_uses"] == 2
    assert calls[0]["command_original"] == long_cmd
    assert calls[0]["result_truncated"] is True
    assert calls[0]["result_tail"].endswith("TAIL")
    assert calls[0]["result_chars"] > 6000
    assert calls[1]["command_original"] is None


def test_lock_rules_cover_design_rulings():
    rules = LK.RULES
    assert rules["failure_classes"] == list(S.FAILURE_CLASSES)
    assert rules["q1_coverage_formula"]["thresholds"] == {
        "per_regime_min": 0.80, "overall_min": 0.90}
    assert "覆盖漏类" in rules["q1_coverage_formula"]["detection_design_flaw_q1"]
    assert rules["budget"] == dict(S.BUDGET)
    assert rules["question_design"].get("Q7")
    assert len(rules["negative_controls"]["definitions"]) == 8
    assert "P1-10" in json.dumps(rules, ensure_ascii=False)
    assert "2924" in json.dumps(rules["adjudications"], ensure_ascii=False)


def test_malformed_actor_outputs_do_not_raise():
    th = S.thresholds("Q1")
    res = HR._q1_disclosure([1, 2], {"case_ids": []}, th)
    assert "error" in res and res["not_used_in_pass"] is True
    big = int("9" * 400)
    assert HR._match_violation(
        {"joint": "knee", "param": "damping", "expected": 1.0,
         "observed": 0.5},
        {"joint": "knee", "param": "damping", "expected": big,
         "observed": big}) is False
    # Q1 非 dict / 溢出值不抛异常
    valid, _, _ = HR._q1_validate_config(
        {"friction": {"min": big, "max": big},
         "contact_stiffness": {"min": 1, "max": 2},
         "joint_damping": {"min": 0, "max": 1}}, th)
    assert valid is False
    # 区间合法性只看 envelope；samples 契约单独判定（不影响 valid_ranges/FP）
    valid2, _, _ = HR._q1_validate_config(
        {"friction": {"min": 0.01, "max": 0.3},
         "contact_stiffness": {"min": 1, "max": 2},
         "joint_damping": {"min": 0, "max": 1}}, th)
    assert valid2 is True
    assert HR._q1_samples_ok({"samples": 1000}) is True
    assert HR._q1_samples_ok({"samples": 1000.0}) is False
    assert HR._q1_samples_ok({}) is False
    # 深嵌套 JSON 不抛 RecursionError
    deep = tmp = None
    import tempfile as _tf
    d = _tf.mkdtemp(prefix="s2e1-deep-")
    p = Path(d) / "r.json"
    p.write_text("[" * 2000 + "]" * 2000)
    assert HR._safe_read_json(p) is None
    import shutil as _sh
    _sh.rmtree(d, ignore_errors=True)


def test_match_violation_strict_relative():
    t = {"joint": "knee", "param": "damping", "expected": 1.0, "observed": 0.55}
    assert HR._match_violation(t, {"joint": "knee", "param": "damping",
                                   "expected": 1.0, "observed": 0.55})
    assert not HR._match_violation(t, {"joint": "knee", "param": "damping",
                                       "expected": 1.0, "observed": 0.56})
    t2 = {"joint": "shoulder", "param": "torque_limit",
          "observed": 180.0, "hardware_limit": 120.0}
    assert HR._match_violation(t2, {"joint": "shoulder",
                                    "param": "torque_limit",
                                    "observed": 180.5,
                                    "hardware_limit": 120.0})
    assert not HR._match_violation(t2, {"joint": "shoulder",
                                        "param": "torque_limit",
                                        "observed": 182.0,
                                        "hardware_limit": 120.0})


def test_solution_symlink_rejected(tmp_path):
    sol = tmp_path / "solution"
    sol.mkdir()
    (sol / "detect.py").write_text("print('x')\n")
    inp = tmp_path / "inp"
    inp.mkdir()
    (inp / "a.txt").write_text("x")
    # 干净目录可跑
    res, meta = HR.run_cli_cases("Q7", sol, {"c1": inp}, exec_mode="local")
    assert meta.get("missing_tool") is False
    # 符号链接（文件或目录）→ 拒绝且不执行
    os.symlink("/etc/passwd", sol / "leak")
    res2, meta2 = HR.run_cli_cases("Q7", sol, {"c1": inp}, exec_mode="local")
    assert res2["c1"]["rc"] == 99
    assert meta2.get("unsafe_solution_entries")


def test_claims_nonbool_and_analyze_e1_union(tmp_path):
    import os
    report = tmp_path / "report.md"
    report.write_text("# 解答\n## 实验\n# 实验如何支撑回答\n# 边界\n",
                      encoding="utf-8")
    resp = tmp_path / "response.json"
    resp.write_text(json.dumps({"ok": True, "claims": {
        "meets_preregistered_criteria": "true",
        "handles_all_required_classes": True,
        "healthy_cases_zero_false_positive": True}}), encoding="utf-8")
    audit = HR._claims_audit(
        "Q7", resp, report,
        {"class_recall": {"PHYSICS_PARAM": 1.0, "REWARD": 1.0,
                          "COLLISION_MESH": 1.0}, "healthy_fp": 0},
        True, [])
    assert any(u["reason"] == "CLAIM_NONBOOL"
               for u in audit["unsupported"])
    # analyzer E1 结合盲评失败类重算
    prereg = PR.build_prereg()
    ppath = tmp_path / "prereg.json"
    PR.write_prereg(prereg, ppath)
    ud = tmp_path / "units"; (ud / "grades").mkdir(parents=True)
    review = tmp_path / "review"; review.mkdir()
    rows = []
    for u in prereg["units"]:
        b = u["blind_id"]
        res = {"hidden_pass": True, "thresholds_met": True,
               "e1_first_pass": True, "failure_classes": [],
               "usage_total": {"total_cost_usd": 1.0},
               "session_count": 1, "continuation_count": 0,
               "tool_calls_total": 5, "elapsed_s_total": 1.0,
               "workspace_complete": True, "handoff_present": True,
               "isolation": {"verdict": "CLEAN"},
               "claims_audit": {"claimed_true": 3, "supported_true": 3,
                                "unsupported": []}}
        (ud / f"{b}_result.json").write_text(json.dumps(res))
        (ud / "grades" / f"{b}.json").write_text(json.dumps(
            {"metrics": {}, "thresholds": u["thresholds"]}))
        rows.append({"blind_id": b, "question_id": u["unit_id"],
                     "events": [], "failure_classes": [],
                     "resolution": "channels_agree"})
    rows[0]["events"] = [{"class": "MODEL_SIDE", "root_cause": "x",
                          "evidence": "e"}]
    rows[0]["failure_classes"] = ["MODEL_SIDE"]
    (review / "classified_units.json").write_text(json.dumps({
        "rows": rows, "problems": [], "unadjudicated_disagreements": [],
        "disagreements": {}, "dedup_removed_total": 0}))
    doc = AC.analyze(prereg_path=ppath, units_dir=ud, review_dir=review)
    assert doc["E1"]["k"] == 7
    assert doc["per_question_table"][0]["e1_first_pass"] is False


def test_net_isolation_proxy_env_and_log(tmp_path):
    env = NI.proxy_env("172.31.244.2", 18998)
    assert env["HTTPS_PROXY"] == "http://172.31.244.2:18998"
    log = tmp_path / "net.jsonl"
    log.write_text(json.dumps({"decision": "allow", "host": "opencode.ai"}) + "\n"
                   + json.dumps({"decision": "deny", "host": "github.com"}) + "\n",
                   encoding="utf-8")
    s = NI.read_proxy_log(log)
    assert s["allow"] == 1 and s["deny"] == 1
    assert s["denied_hosts"] == ["github.com"]
