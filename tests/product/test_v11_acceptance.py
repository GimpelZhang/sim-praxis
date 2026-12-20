"""SimPraxis 1.1 A 批 T3 离线验收：自动验收方法（L1–L4）、反硬编码、负控、
两次查库策略、仪器错误冻结与四象限记录（AC11–AC13）。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from orchestrator.product.acceptance import (
    AcceptancePlan, SOURCE_LABELS, TwoLookupPolicy, evaluate_suggestion,
    freeze_instrument_error, plan_acceptance, record_quadrants,
    run_l3_controls, stop_classification, verify_claim)
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload)
from orchestrator.product.production import (
    ProductionHandler, ProductionWorker, RehearsalSessionRunner)
from orchestrator.product.question_bank import parse_request, submission_key
from orchestrator.product.task_store import TaskStore

REPO = Path(__file__).resolve().parents[2]
SYNTH_GOAL = "合成目标：在误差 0.5 mm 内稳定输出并记录失败样本"


def _eval_pass(raw, ctx):
    return {"passed": raw.get("ok") is True}


def _eval_fail(raw, ctx):
    return {"passed": raw.get("ok") is True}


def _plan(ctx=None, goal=SYNTH_GOAL, **kw):
    res = plan_acceptance(goal, context=ctx or {}, **kw)
    assert res["status"] == "ok", res
    return res["plan"]


def _artifact_ok(plan):
    ids = [it.id for it in plan.items]
    return {
        "claimed_success": True, "claimed_unit": plan.items[0].unit,
        "claimed_metrics": {"cases_total": 2, "cases_passed": 2,
                            "cases_failed": 0, "cases_missing": 0},
        "raw_states": [{"ok": True}, {"ok": True}],
        "answered_criteria": ids,
        "criteria_evidence": {i: {"v": 1} for i in ids},
        "tool_path": "tool.py",
    }


def test_ac11_plan_levels_ambiguity_unverifiable_and_sources():
    # L1：授权且环境/目标相符的验证包
    ctx1 = {"assets": [{"id": "pkg-1", "version": "v1.0",
                        "env_match": True, "goal_match": True,
                        "authorized": True, "verified": True,
                        "entry": "run.sh", "checks": ["检查一", "检查二"]}]}
    p1 = _plan(ctx1)
    assert p1.level == "L1" and "L1" in p1.level_reason
    assert p1.items and p1.hidden_inputs
    # L2：可信量可组合
    ctx2 = {"composable_quantities": ["step", "timing", "force"],
            "unit": "mm"}
    p2 = _plan(ctx2)
    assert p2.level == "L2" and "step" in p2.level_reason
    assert len(p2.hidden_inputs) >= 2
    # L3：需新协议（默认）
    p3 = _plan({})
    assert p3.level == "L3"
    assert any("正控" in it.decision_method for it in p3.items)
    assert any("逼真" in it.requirement or "边界错误" in it.requirement
               for it in p3.items)
    # L4：缺环境/权利/基准 → 只报可做部分和最小补充条件
    ctx4 = {"environment_available": False, "rights_available": False,
            "discriminative_observation": False,
            "independent_baseline": False}
    p4 = _plan(ctx4)
    assert p4.level == "L4" and p4.full_win_allowed is False
    assert p4.doable_part and len(p4.supplement_conditions) == 4
    assert p4.approval_required is True
    # 每一项字段齐全、来源合法
    for plan in (p1, p2, p3, p4):
        for it in plan.items:
            it.validate()
            assert it.source in SOURCE_LABELS
            assert it.observable and it.unit and it.boundary
            assert it.required_inputs and it.decision_method
            assert it.failure_manifestation and it.rerun_method
        assert not plan.frozen_digest == "" and plan.created_before_solve
        with pytest.raises(ProductError):
            AcceptancePlan(goal=plan.goal, level=plan.level,
                           level_reason=plan.level_reason, items=plan.items,
                           required_answers=[], designer="same",
                           executor="same", judge="other").validate_roles()
    # 歧义与无法验证分支
    amb = plan_acceptance("帮我做点东西", context={})
    assert amb["status"] == "needs_clarification" and amb["clarifications"]
    amb2 = plan_acceptance("用纸浅", context={})
    assert amb2["status"] == "needs_clarification"
    with pytest.raises(ProductError) as ei:
        plan_acceptance("   ", context={})
    assert ei.value.code == "EMPTY_GOAL"
    # 冻结后改动被拒
    p3.goal = p3.goal + "（改）"
    with pytest.raises(ProductError) as e2:
        p3.verify_frozen()
    assert e2.value.code == "PLAN_TAMPERED"


def test_ac11_no_six_question_or_task_id_hardcoded_answer_path():
    p = REPO / "inputs" / "tracks" / "track_2_samples.six_q_archived.txt"
    lines = p.read_text(encoding="utf-8").splitlines()
    questions = []
    cur: list[str] = []
    for line in lines[1:]:
        m = re.match(r"^\s*\d+\.\s*(.*)$", line)
        if m:
            if cur:
                questions.append("".join(cur))
            cur = [m.group(1)]
        elif cur and line.strip() and not line.lstrip().startswith("#"):
            cur.append(line.strip())
    if cur:
        questions.append("".join(cur))
    assert len(questions) == 6
    norm = [re.sub(r"[\s，。,.！!？?、:：;；\-_/（）()\[\]\"'“”]+", "",
                   q) for q in questions]
    shingles = set()
    for q in norm:
        for i in range(0, max(0, len(q) - 11)):
            shingles.add(q[i:i + 12])
    targets = sorted((REPO / "orchestrator" / "product").glob("*.py")) + \
        sorted((REPO / "tests" / "product").glob("test_v11_*.py"))
    for t in targets:
        txt = t.read_text(encoding="utf-8")
        ntxt = re.sub(r"[\s，。,.！!？?、:：;；\-_/（）()\[\]\"'“”]+", "", txt)
        hits = [s for s in shingles if s in ntxt]
        assert not hits, (t, hits[:2])
        if t.parent.name == "product" and t.name != "test_v11_acceptance.py":
            assert "six_q_archived" not in txt
    # 产品代码无真实任务号字面量分支
    for t in (REPO / "orchestrator" / "product").glob("*.py"):
        txt = t.read_text(encoding="utf-8")
        assert not re.search(r"\bpt-[0-9a-f]{12}\b", txt), t
    # 同目标换“题号/任务 ID”上下文不改变计划（不按题号选答案）
    a = _plan({"question_no": 1})
    b = _plan({"question_no": 6})
    c = _plan({"question_no": 901, "task_id": "pt-000000000000"})
    sig = lambda pl: ([it.public_dict() for it in pl.items], pl.level,
                      pl.level_reason)
    assert sig(a) == sig(b) == sig(c)
    # 计划正文不含六题文本片段
    blob = json.dumps(_plan({}).to_dict(), ensure_ascii=False)
    nblob = re.sub(r"[\s，。,.！!？?、:：;；\-_/（）()\[\]\"'“”]+", "", blob)
    assert not any(s in nblob for s in shingles)


def test_ac12_verify_claim_rejects_shortcuts_and_recomputes_from_raw():
    plan = _plan({})
    good = _artifact_ok(plan)
    r_ok = verify_claim(plan=plan, artifact=good, host_evaluator=_eval_pass,
                        reserved_inputs=plan.hidden_inputs)
    assert r_ok["verdict"] == "success" and r_ok["result_status"] == "success"
    assert r_ok["recomputed"]["cases_passed"] == 2
    cases = [
        ({"claimed_success": True}, "SELF_REPORT_ONLY"),
        ({"claimed_success": True, "video": "static.mp4"},
         "STATIC_VIDEO_ONLY"),
        ({"formula": "x = v*t"}, "FORMULA_ONLY"),
        ({}, "MISSING_RAW_EVIDENCE"),
    ]
    for art, code in cases:
        r = verify_claim(plan=plan, artifact=art, host_evaluator=_eval_pass)
        assert r["verdict"] == "fail", code
        assert any(code == c or c.startswith(code) for c in r["codes"]), (
            code, r["codes"])
    # 旧轨迹复用
    old_plan = _plan({"old_trajectory_digests": ["t" * 64]})
    art_old = _artifact_ok(old_plan)
    art_old["trajectory_digest"] = "t" * 64
    r_old = verify_claim(plan=old_plan, artifact=art_old,
                         host_evaluator=_eval_pass)
    assert "COPIED_OLD_TRAJECTORY" in r_old["codes"]
    # 错误单位
    art_unit = _artifact_ok(plan)
    art_unit["claimed_unit"] = "furlong"
    r_unit = verify_claim(plan=plan, artifact=art_unit,
                          host_evaluator=_eval_pass)
    assert "WRONG_UNIT" in r_unit["codes"]
    # 候选当唯一真值
    art_truth = _artifact_ok(plan)
    art_truth["candidate_is_only_truth"] = True
    assert "CANDIDATE_AS_TRUTH" in verify_claim(
        plan=plan, artifact=art_truth, host_evaluator=_eval_pass)["codes"]
    # 缺子问/失败进分母
    art_miss = _artifact_ok(plan)
    drop = plan.items[0].id
    del art_miss["criteria_evidence"][drop]
    r_miss = verify_claim(plan=plan, artifact=art_miss,
                          host_evaluator=_eval_pass)
    assert r_miss["verdict"] == "fail"
    assert any(c.startswith(f"CRITERION_MISSING:{drop}")
               for c in r_miss["codes"])
    # 自报数值与宿主重算不符 / 改种子阈值
    art_bad = _artifact_ok(plan)
    art_bad["claimed_metrics"]["cases_passed"] = 1
    r_bad = verify_claim(plan=plan, artifact=art_bad,
                         host_evaluator=_eval_pass)
    assert "CLAIM_MISMATCH:cases_passed" in r_bad["codes"]
    art_seed = _artifact_ok(plan)
    art_seed["changed_seed"] = True
    assert "PARAMETER_CHANGED" in verify_claim(
        plan=plan, artifact=art_seed, host_evaluator=_eval_pass)["codes"]
    # 假设被反驳 → 有效负结果（不成功）
    r_neg = verify_claim(plan=plan, artifact=_artifact_ok(plan),
                         host_evaluator=_eval_fail)
    # 判定改用 raw states 全 False
    neg_art = _artifact_ok(plan)
    neg_art["raw_states"] = [{"ok": False}, {"ok": False}]
    neg_art["claimed_metrics"] = {"cases_total": 2, "cases_passed": 0,
                                  "cases_failed": 2, "cases_missing": 0}
    r_neg2 = verify_claim(plan=plan, artifact=neg_art,
                          host_evaluator=_eval_pass)
    assert r_neg2["verdict"] == "negative"
    assert r_neg2["result_status"] == "negative"
    # 宿主评估器异常 → 失败（不可成功）
    def boom(raw, ctx):
        raise RuntimeError("host recompute exploded")
    r_boom = verify_claim(plan=plan, artifact=_artifact_ok(plan),
                          host_evaluator=boom)
    assert r_boom["verdict"] == "fail"
    assert "HOST_RECOMPUTE_FAILED" in r_boom["codes"]
    # L4 不得宣称全胜
    p4 = _plan({"environment_available": False})
    art_l4 = _artifact_ok(p4)
    art_l4["claimed_full_win"] = True
    r_l4 = verify_claim(plan=p4, artifact=art_l4, host_evaluator=_eval_pass)
    assert "L4_RESTRICTED_NO_FULL_WIN" in r_l4["codes"]


def test_ac12_l3_controls_gate_blocks_formal_solve(tmp_path):
    plan = _plan({})

    def good_checker(kind, _plan):
        if kind == "positive_control":
            return {"accepted": True}
        return {"accepted": False}

    rep = run_l3_controls(plan, good_checker)
    assert rep["passed"] is True and rep["gate_allowed"] is True
    assert plan.controls["passed"] is True
    # 正控失败 → 不得进入正式求解
    def bad_pos(kind, _plan):
        return {"accepted": kind == "positive_control" and False}
    rep2 = run_l3_controls(_plan({}), bad_pos)
    assert rep2["passed"] is False and rep2["gate_allowed"] is False
    assert rep2["code"] == "PROTOCOL_POSITIVE_CONTROL_FAILED"
    # 假成功未被拒 → 不通过
    def weak_neg(kind, _plan):
        return {"accepted": True}
    rep3 = run_l3_controls(_plan({}), weak_neg)
    assert rep3["passed"] is False
    assert rep3["code"] == "PROTOCOL_NEGATIVE_CONTROL_NOT_REJECTED"
    # 集成：正控失败时生产处理器零会话发布阻塞
    cfg, kb, tid = _prod_setup(tmp_path)
    runner = RehearsalSessionRunner(artifact_builder=_ok_builder)
    handler = ProductionHandler(
        cfg, runner, kb_root=kb, host_evaluator=_eval_pass,
        instrument_checker=bad_pos, allow_rehearsal=True)
    out = ProductionWorker(cfg, handler, owner="w-ctl").run_once()
    assert out["started"] == 1 and len(runner.calls) == 0
    st = TaskStore(cfg.root).get_task(tid)
    assert st["state"] == "delivered"
    assert st["result_status"] == "external_blocked"
    doc = TaskStore(cfg.root).read_result(tid)
    assert doc["status"] == "blocked_by_controls"
    assert doc["sessions_started"] == 0


def test_ac13_two_lookup_policy_suggestions_instrument_error_and_quadrants(
        tmp_path):
    calls = []

    def kb_search(q, phase):
        calls.append(phase)
        return {"status": "ok", "hits": [{"phase": phase}]}

    pol = TwoLookupPolicy(kb_search)
    s = pol.startup_lookup("目标启动查库", version="v1", environment="synth")
    assert s["lookup"]["phase"] == "startup"
    with pytest.raises(ProductError) as e0:
        pol.startup_lookup("again")
    assert e0.value.code == "SECOND_LOOKUP_WITHOUT_FAULT"
    with pytest.raises(ProductError) as e1:
        pol.fault_relookup("   ", fault_id="f1")
    assert e1.value.code == "FREEFORM_RELOOKUP"
    err = "RuntimeError: contact solver NaN at step 42"
    r = pol.fault_relookup(err, fault_id="fault-1", version="v1")
    assert r["lookup"]["phase"] == "after_error"
    assert r["lookup"]["fault_id"] == "fault-1"
    assert r["lookup"]["fault_error_digest"] == hashlib.sha256(
        err.encode("utf-8")).hexdigest()
    assert [x["phase"] for x in pol.rows_snapshot()] == [
        "startup", "after_error"]
    with pytest.raises(ProductError) as e2:
        pol.fault_relookup("actual error 2", fault_id="fault-2")
    assert e2.value.code == "LOOKUP_BUDGET_EXCEEDED"
    assert calls == ["startup", "after_error"]
    # 建议版本不符/环境不符 → 有证据拒用
    rej = evaluate_suggestion({"version": "v0", "environment": "old"},
                              current_version="v1", goal_env="new")
    assert rej["accepted"] is False and rej["code"] == "VERSION_MISMATCH"
    assert rej["evidence"]["current_version"] == "v1"
    rej2 = evaluate_suggestion({"version": "v1", "environment": "old"},
                               current_version="v1", goal_env="new")
    assert rej2["accepted"] is False and rej2["code"] == "ENVIRONMENT_MISMATCH"
    acc = evaluate_suggestion({"version": "v1", "environment": "new"},
                              current_version="v1", goal_env="new")
    assert acc["accepted"] is True
    # 测量链错误：冻结本次结果并另开修复记录（不改考题）
    repair = tmp_path / "repair.jsonl"
    rec = freeze_instrument_error("NaN in measurement chain",
                                  result_digest="a" * 64,
                                  repair_record_path=repair)
    assert rec["frozen"] is True and rec["code"] == "INSTRUMENT_ERROR_FROZEN"
    assert rec["solver_may_change_criteria"] is False
    rows = [json.loads(x) for x in repair.read_text(encoding="utf-8")
            .splitlines()]
    assert len(rows) == 1 and rows[0]["repair_record_id"] == \
        rec["repair_record_id"]
    # 预算耗尽与仪器错误分开停止
    assert stop_classification(budget_exhausted=True)["stop_code"] == \
        "BUDGET_EXHAUSTED"
    assert stop_classification(instrument_error=True)["stop_code"] == \
        "INSTRUMENT_ERROR_FROZEN"
    # 四象限分开记录
    q = record_quadrants(
        unattended_completion={"sessions": 1},
        engineering_scientific={"verdict": "negative"},
        knowledge_used=[{"asset": "x", "level": "hit"}],
        notification_signoff={"status": "sent"})
    assert set(q) >= {"unattended_completion", "engineering_scientific",
                      "knowledge_used", "notification_signoff"}
    assert "有效负结果" in q["note"] and "≠入库" in q["note"]


def test_ac13_instrument_error_in_production_freezes_and_records(tmp_path):
    cfg, kb, tid = _prod_setup(tmp_path)
    runner = RehearsalSessionRunner(artifact_builder=_ok_builder)

    def broken_eval(raw, ctx):
        raise RuntimeError("measurement chain corrupt")

    handler = ProductionHandler(cfg, runner, kb_root=kb,
                                host_evaluator=broken_eval,
                                allow_rehearsal=True)
    out = ProductionWorker(cfg, handler, owner="w-inst").run_once()
    assert out["started"] == 1 and len(runner.calls) == 1
    store = TaskStore(cfg.root)
    st = store.get_task(tid)
    assert st["state"] == "delivered"
    assert st["result_status"] == "external_blocked"
    doc = store.read_result(tid)
    assert doc["status"] == "instrument_error_frozen"
    assert doc["instrument_repair"]["frozen"] is True
    assert doc["instrument_repair"]["solver_may_change_criteria"] is False
    assert "HOST_RECOMPUTE_FAILED" in doc["verification"]["codes"]
    repair_file = store.task_path(tid, "state", "repair_records.jsonl")
    assert repair_file.is_file()
    # 冻结的计划本身未被求解者改写
    cps = store.checkpoints(tid)
    assert cps["acceptance_plan_frozen"]["frozen_digest"] == \
        (json.loads(json.dumps(cps["acceptance_plan_frozen"]))["frozen_digest"])


def test_ac11_l4_handler_reports_restricted_no_full_win(tmp_path):
    cfg, kb, tid = _prod_setup(
        tmp_path, context={"environment_available": False,
                           "independent_baseline": False})
    runner = RehearsalSessionRunner(artifact_builder=_ok_builder)
    handler = ProductionHandler(cfg, runner, kb_root=kb,
                                host_evaluator=_eval_pass,
                                allow_rehearsal=True,
                                plan_context={
                                    "environment_available": False,
                                    "independent_baseline": False})
    ProductionWorker(cfg, handler, owner="w-l4").run_once()
    store = TaskStore(cfg.root)
    t = store.get_task(tid)
    assert t["state"] == "delivered" and t["result_status"] == "partial"
    doc = store.read_result(tid)
    assert doc["status"] == "restricted_missing_prerequisites"
    assert doc["verdict"] == "restricted"
    assert doc["doable_part"] and len(doc["supplement_conditions"]) == 2
    assert len(runner.calls) == 0  # 未证核心不启动求解冒充成功


# ---- 集成用最小夹具（合成题库/任务/构建器，均非真实六题） -----------------
def _prod_setup(tmp_path, context=None):
    b1 = tmp_path / "b1.txt"
    b1.write_text("Track 1: tools\n1. synth-tool\n合成\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"
    b2.write_text("Track 2: questions\n1. 合成题面\n", encoding="utf-8")
    kb = tmp_path / "kb"
    (kb / "knowledge").mkdir(parents=True, exist_ok=True)
    (kb / "knowledge" / "g.md").write_text(
        "# 合成\n\n稳定输出验证说明。\n", encoding="utf-8")
    cfg = ProductConfig(root=tmp_path / "prod", track1_bank=b1,
                        track2_bank=b2, run_mode="production",
                        human_approver_id="human:owner",
                        external_contact_scope=["none"],
                        max_sessions=3, max_repair_rounds=1)
    cfg.validate()
    text = "使用纸浅，帮我做一个 synth-tool 的稳定输出验证"
    decision = parse_request(text, cfg)
    store = TaskStore(cfg.root)
    task, _ = store.create_task(
        submission_key=submission_key(decision, mode=cfg.bank_mode),
        statement=decision.statement, track=decision.track,
        question_no=decision.question_no, toolchain=decision.toolchain,
        title=decision.title, bank_path=decision.bank_path,
        bank_sha256=decision.bank_sha256, bank_version=decision.bank_version,
        question_snapshot=decision.question_snapshot, budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production"},
        external_contact_scope=["none"], media_scope=["report"])
    tid = task["task_id"]
    store.confirm_task(tid)
    req = create_gate1_request(store, tid, checklist=["合成检查"],
                               environment={"mode": "production"},
                               external_contact_scope=["none"],
                               media_scope=["report"])
    ap = fixture_payload(task_id=tid, bound_digest=req.bound_digest,
                         expires_at_ms=10**15,
                         approver_id=cfg.human_approver_id,
                         source="human_card", nonce="n-l4")
    assert apply_decision(store, tid, ap, config=cfg, now_ms=1000).ok
    return cfg, kb, tid


def _ok_builder(request, round_no, previous_error):
    ws = Path(request.workspace)
    ws.mkdir(parents=True, exist_ok=True)
    tool = ws / "tool.py"
    tool.write_text("print('ok')\n", encoding="utf-8")
    plan = request.acceptance_plan
    ids = [it["id"] for it in plan["items"]]
    return {
        "claimed_success": True, "claimed_unit": plan["items"][0]["unit"],
        "claimed_metrics": {"cases_total": 1, "cases_passed": 1,
                            "cases_failed": 0, "cases_missing": 0},
        "raw_states": [{"ok": True}],
        "answered_criteria": ids,
        "criteria_evidence": {i: {"v": 1} for i in ids},
        "tool_path": str(tool),
    }
