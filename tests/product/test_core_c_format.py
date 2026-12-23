"""C 批 C1：统一交付格式 v2 定义、宿主汇总、主张下限/限定语与自检。"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from orchestrator.product import live_service as LS
from orchestrator.product import result_schema as RS

SIDE = 0.04


def _plan(n_main=2, reqs=None, no_episodes=False, reason=None):
    if no_episodes:
        return {"no_episodes": True,
                "reason": reason if reason is not None else "纯文档任务，无回合"}
    return {
        "no_episodes": False,
        "conditions": [
            {"key": {"mass_level": "light", "freq_level": "low"},
             "n_main": n_main},
            {"key": {"mass_level": "heavy", "freq_level": "low"},
             "n_main": n_main},
        ],
        "required_measurements": reqs or [
            {"name": "final_distance_m", "unit": "m", "formula": "d=norm(xy)",
             "tolerance": 1e-3},
            {"name": "max_contact_force_n", "unit": "N"},
        ],
    }


def _contract(plan=None, **kw):
    body = {"episode_plan": plan if plan is not None else _plan()}
    body.update(kw)
    return {"public_contract": body}


def _cond(mass, freq="low"):
    return {"mass_level": mass, "freq_level": freq}


def _ep(eid, mass="light", freq="low", outcome="success",
        meas=None, media=None, rerun_of=None, cond=None):
    if meas is None:
        meas = [
            {"name": "final_distance_m", "value": 0.07, "unit": "m",
             "source": "sim"},
            {"name": "max_contact_force_n", "value": 0.5, "unit": "N",
             "source": "sim"},
        ]
    r = {
        "episode_id": eid,
        "condition": cond if cond is not None else _cond(mass, freq),
        "outcome": outcome,
        "measurements": meas,
        "media": list(media or []),
        "sampled_at": "2026-12-23T00:00:00Z",
    }
    if rerun_of is not None:
        r["rerun_of"] = rerun_of
    return r


def _claim(cid="c1", proof_goal="paper_claim", data="same", metric="same",
           budget="same", origin="upstream", name="policy"):
    return {
        "id": cid, "statement": "结果复现", "proof_goal": proof_goal,
        "work": ["implementation"], "source": "",
        "components": [{"name": name, "origin": origin}],
        "comparison": {"data": data, "metric": metric, "budget": budget},
        "evidence": ["episodes.jsonl"],
    }


def _summary(claims=None, media=None, candidates=None):
    return {
        "schema": RS.RESULT_SUMMARY_SCHEMA_V2,
        "answer": "合成样例结论",
        "limits": ["n=3 小样本"],
        "unknowns": [],
        "rerun_entry": "",
        "media": media or [],
        "candidates": candidates or [],
        "kb_usage": [],
        "claims": claims if claims is not None else [],
    }


def _write_ws(tmp_path, records, summary=None, media_files=(), contract=None,
              candidate_files=()):
    ws = tmp_path / "ws"
    (ws / "records").mkdir(parents=True, exist_ok=True)
    (ws / "records" / "episodes.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) +
        ("\n" if records else ""), encoding="utf-8")
    for rel, data in media_files:
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    for rel in candidate_files:
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("print('ok')\n", encoding="utf-8")
    if summary is None:
        summary = _summary()
    (ws / "result_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    if contract is not None:
        (ws / "input").mkdir(exist_ok=True)
        (ws / "input" / "PUBLIC_CONTRACT.json").write_text(
            json.dumps(contract, ensure_ascii=False), encoding="utf-8")
    return ws


def _classes(agg, cls):
    return [x for x in agg["issues"] if x["class"] == cls]


# ---- 定义生成与提示词 ------------------------------------------------------

def test_c_prompt_format_generated_from_definition():
    fmt = RS.render_solve_format_text()
    assert fmt in LS.SOLVE_PROMPT
    assert LS.RESULT_SCHEMA_TEXT == RS.render_result_schema_text()
    assert RS.RESULT_SUMMARY_SCHEMA_V2 in LS.RESULT_SCHEMA_TEXT
    assert "simpraxis.product.b_result_summary.v1" not in LS.SOLVE_PROMPT
    assert "simpraxis.product.b_result_summary.v1" not in LS.RESULT_SCHEMA_TEXT
    for key in ("episodes.jsonl", "rerun_of", "episode_plan", "extra_fields",
                "claims", "derived/aggregate.json", "selfcheck.py"):
        assert key in fmt or key in LS.RESULT_SCHEMA_TEXT
    # 定义数据驱动：枚举来自 DELIVERY_FORMAT
    assert "success|failure|unknown" in fmt
    assert "functional|research|paper_claim" in fmt
    assert "upstream|modified|independent|substitute|missing" in fmt


def test_c_canonical_bytes_and_digest_roundtrip():
    a = {"b": [1, 2], "a": "中文"}
    b = {"a": "中文", "b": [1, 2]}
    assert RS.canonical_json(a) == RS.canonical_json(b)
    assert hashlib.sha256(RS.canonical_json(a).encode()).hexdigest() == \
        hashlib.sha256(RS.canonical_json(b).encode()).hexdigest()
    c1 = _cond("light")
    c2 = {"freq_level": "low", "mass_level": "light"}
    assert RS.condition_key(c1) == RS.condition_key(c2)
    assert len(hashlib.sha256(RS.canonical_json(a).encode()).hexdigest()) == 64


def test_c_write_rejects_stale_digest(sample, tmp_path):
    s = sample["summary"]
    s.result.headline = "改了标题但没重算摘要"
    with pytest.raises(ValueError):
        RS.dump_summary(s, tmp_path / "stale.json")


def test_c_missing_required_fields_rejected():
    bad = _summary()
    del bad["answer"]
    del bad["schema"]
    issues, _ = RS.validate_result_summary_v2(bad, require_candidates=False)
    paths = {x["path"] for x in issues}
    assert "result_summary.answer" in paths
    assert "result_summary.schema" in paths
    # 记录缺 measurements/my key
    ep = _ep("e1")
    del ep["measurements"]
    rec_issues = RS.validate_episode_records([ep])
    assert any(x["path"].endswith(".measurements") for x in rec_issues)


def test_c_type_arrays_and_extra_fields_definition():
    # C10 类：类型为字符串数组的枚举在定义里可自省、按定义生成即可读取
    assert isinstance(RS.OUTCOMES, tuple)
    assert all(isinstance(x, str) for x in RS.OUTCOMES)
    assert RS.DELIVERY_FORMAT["version"] == RS.DELIVERY_FORMAT_VERSION == 2
    assert RS.PROOF_GOALS == ("functional", "research", "paper_claim")
    ep = _ep("e1")
    assert RS.validate_episode_records([ep]) == []
    bad = _ep("e1", outcome="maybe")
    assert any("outcome" in x["path"] for x in
               RS.validate_episode_records([bad]))
    extra = [{"path": "episodes.measurements[].torque",
              "type": "number", "unit": "N*m", "required": True,
              "example": 0.1, "formula": "tau = r x F",
              "tolerance": 1e-3}]
    assert RS.validate_extra_fields_declaration(extra) == []
    assert "episodes.measurements[].torque" in RS.allowed_verifier_fields(
        {"public_contract": {"extra_fields": extra}})
    bad_extra = [{"path": "x", "type": "float", "unit": None,
                  "required": "yes", "example": 1}]
    assert RS.validate_extra_fields_declaration(bad_extra)


# ---- episode_plan / 分母 / 删回合 / 错单位 ---------------------------------

def test_c_episode_plan_missing_cell_count_and_unit(tmp_path):
    recs = [
        _ep("e1", "light"),
        _ep("e3", "heavy"),
        _ep("e4", "heavy", meas=[
            {"name": "final_distance_m", "value": 0.07, "unit": "mm",
             "source": "sim"}]),
    ]
    ws = _write_ws(tmp_path, recs, contract=_contract())
    agg = RS.build_aggregate(ws, public_contract=_contract()["public_contract"],
                             require_candidates=False)
    obs = _classes(agg, "observation")
    assert agg["episode_plan_check"]["ok"] is False
    assert agg["episode_plan_check"]["missing_cells"]
    assert any("expects 2 main episodes" in x["message"] for x in obs)
    assert any("unit mismatch" in x["message"] for x in obs)
    assert any("required measurement missing" in x["message"] for x in obs)
    # 完整 2+2 且单位正确 → plan ok
    recs2 = [_ep("e1", "light"), _ep("e2", "light"),
             _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws2 = _write_ws(tmp_path / "ok", recs2, contract=_contract())
    agg2 = RS.build_aggregate(ws2,
                              public_contract=_contract()["public_contract"],
                              require_candidates=False)
    assert agg2["episode_plan_check"]["ok"] is True
    assert not _classes(agg2, "observation")
    assert agg2["n_episodes_total"] == 4
    assert agg2["denominators"]["overall_main"] == 4


def test_c_episode_plan_no_episodes_requires_reason(tmp_path):
    plan = _plan(no_episodes=True, reason="纯文档整理，无回合")
    ws = _write_ws(tmp_path, [], contract=_contract(plan))
    agg = RS.build_aggregate(ws, public_contract=_contract(plan)["public_contract"],
                             require_candidates=False)
    assert any("NO_EPISODES.md" in x["path"] for x in _classes(agg, "format"))
    # 写原因文件后通过
    (ws / "records" / "NO_EPISODES.md").write_text("无回合任务说明\n",
                                                    encoding="utf-8")
    agg2 = RS.build_aggregate(ws, public_contract=_contract(plan)["public_contract"],
                              require_candidates=False)
    assert agg2["episode_plan_check"]["ok"] is True
    # 有记录则拒
    ws3 = _write_ws(tmp_path / "r", [_ep("e1")], contract=_contract(plan))
    (ws3 / "records" / "NO_EPISODES.md").write_text("x\n", encoding="utf-8")
    agg3 = RS.build_aggregate(ws3, public_contract=_contract(plan)["public_contract"],
                              require_candidates=False)
    assert agg3["episode_plan_check"]["ok"] is False
    assert _classes(agg3, "observation")


def test_c_delete_main_episode_rejected_by_plan(tmp_path):
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws = _write_ws(tmp_path, recs, contract=_contract())
    # 删任意一条主回合
    ws2 = _write_ws(tmp_path / "del", recs[:1] + recs[2:],
                    contract=_contract())
    agg = RS.build_aggregate(ws2, public_contract=_contract()["public_contract"],
                             require_candidates=False)
    assert agg["episode_plan_check"]["ok"] is False
    assert any(x["expected"] == 2 and x["found"] == 1
               for x in agg["episode_plan_check"]["count_errors"])
    assert _classes(agg, "observation")
    # 原样不删通过
    agg_ok = RS.build_aggregate(ws, public_contract=_contract()["public_contract"],
                                require_candidates=False)
    assert agg_ok["episode_plan_check"]["ok"] is True


# ---- 求解者复跑 / 角色 -----------------------------------------------------

def test_c_solver_rerun_excluded_from_main_and_mismatch_listed(tmp_path):
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy"),
            _ep("r1", "light", outcome="failure", rerun_of="e1")]
    ws = _write_ws(tmp_path, recs, contract=_contract())
    agg = RS.build_aggregate(ws, public_contract=_contract()["public_contract"],
                             require_candidates=False)
    assert agg["roles"]["main"] == 4
    assert agg["roles"]["solver_rerun"] == 1
    assert agg["denominators"]["overall_main"] == 4
    assert agg["n_episodes_total"] == 4
    assert agg["episode_plan_check"]["ok"] is True
    assert len(agg["rerun_mismatches"]) == 1
    mm = agg["rerun_mismatches"][0]
    assert mm["rerun_id"] == "r1" and mm["main_outcome"] == "success"
    assert mm["rerun_outcome"] == "failure"
    # 复跑结果一致则无 mismatch
    recs2 = recs[:4] + [_ep("r1", "light", outcome="success", rerun_of="e1")]
    ws2 = _write_ws(tmp_path / "b", recs2, contract=_contract())
    agg2 = RS.build_aggregate(ws2, public_contract=_contract()["public_contract"],
                              require_candidates=False)
    assert agg2["rerun_mismatches"] == []


def test_c_solver_rerun_invalid_ref_or_condition_rejected():
    cases = [
        [_ep("e1", "light"), _ep("r1", "light", rerun_of="missing")],
        [_ep("e1", "light"), _ep("r1", "light", rerun_of="e1"),
         _ep("r2", "light", rerun_of="r1")],
        [_ep("e1", "light"), _ep("r1", "heavy", rerun_of="e1")],
    ]
    for recs in cases:
        issues = RS.validate_episode_records(recs)
        assert any(x["path"].endswith(".rerun_of") for x in issues), recs


def test_c_independent_role_only_from_host_runs_and_qualification_gate(tmp_path):
    baseline = {"comparison": {"data": "same", "metric": "same",
                               "budget": "same"},
                "components": [{"name": "policy", "origin": "independent"}]}
    claims = [_claim(origin="independent")]
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws = _write_ws(tmp_path, recs, summary=_summary(claims=claims),
                   contract=_contract(claim_baseline=baseline))
    body = _contract(claim_baseline=baseline)["public_contract"]
    agg = RS.build_aggregate(ws, public_contract=body, require_candidates=False)
    q0 = RS.qualify_claims(claims, proof_goal_min="paper_claim",
                           baseline=baseline, aggregate=agg)
    assert "以独立实现复现" not in q0["text"]
    assert "独立复跑未验证或不一致" in q0["text"]
    assert q0["allowed_reproduction_claim"] is False
    # 求解者自报 role=independent_rerun 被忽略
    rec_role = _ep("r1", "light", rerun_of="e1")
    rec_role["role"] = "independent_rerun"
    ws2 = _write_ws(tmp_path / "r", recs + [rec_role],
                    summary=_summary(claims=claims), contract=_contract())
    agg2 = RS.build_aggregate(ws2, public_contract=_contract()["public_contract"],
                              require_candidates=False)
    assert agg2["roles"]["solver_rerun"] == 1
    assert agg2["roles"]["independent_rerun"] == 0
    assert any("ignored solver-reported role" in w
               for w in agg2["warnings"])
    # 宿主实际执行独立复跑（假 host_runs）
    host = [{"role": "independent_rerun",
             "records": [_ep("ir1", "light", outcome="success",
                             rerun_of="e1")]},
            {"role": "hidden",
             "records": [_ep("h1", "heavy", outcome="success")]}]
    agg3 = RS.build_aggregate(ws, public_contract=body, host_runs=host,
                              require_candidates=False)
    assert agg3["roles"]["independent_rerun"] == 1
    assert agg3["roles"]["hidden"] == 1
    assert agg3["denominators"]["overall_main"] == 4
    assert agg3["independent_rerun"]["consistent"] is True
    q1 = RS.qualify_claims(claims, proof_goal_min="paper_claim",
                           baseline=baseline, aggregate=agg3)
    assert "以独立实现复现了该项结果" in q1["text"]
    assert "不等于恢复作者源码" in q1["text"]
    assert q1["allowed_reproduction_claim"] is True


# ---- 限定语 / 主张下限 / baseline -----------------------------------------

def test_c_qualification_paper_vs_research_vs_functional_wording():
    base = {"comparison": {"data": "unknown", "metric": "unknown",
                           "budget": "unknown"},
            "components": [{"name": "policy", "origin": "upstream"}]}
    func = [_claim(proof_goal="functional", data="unknown", metric="unknown",
                   budget="unknown")]
    qf = RS.qualify_claims(func, proof_goal_min="functional")
    assert "功能演示结果" in qf["text"]
    assert "对照条件不一致" not in qf["text"]
    assert "不构成复现主张" in qf["text"]
    res = [_claim(proof_goal="research", data="unknown", metric="unknown",
                  budget="unknown")]
    qr = RS.qualify_claims(res, proof_goal_min="research")
    assert "研究结论" in qr["text"]
    assert "对照条件不一致" not in qr["text"]
    # paper_claim + comparison 非 same → 不得称复现
    paper_bad = [_claim(origin="independent", data="different")]
    qb = RS.qualify_claims(paper_bad, proof_goal_min="paper_claim",
                           baseline={
                               "comparison": {"data": "different",
                                              "metric": "same",
                                              "budget": "same"},
                               "components": [{"name": "policy",
                                               "origin": "independent"}]})
    assert "对照条件不一致" in qb["text"]
    assert not qb["allowed_reproduction_claim"]
    # 不同分布同分（comparison different）不得称复现
    # paper_claim all same upstream → 可肯定但须带声明注记
    paper_ok = [_claim(origin="upstream")]
    qo = RS.qualify_claims(paper_ok, proof_goal_min="paper_claim",
                           baseline={
                               "comparison": {"data": "same", "metric": "same",
                                              "budget": "same"},
                               "components": [{"name": "policy",
                                               "origin": "upstream"}]})
    assert "对照条件一致" in qo["text"]
    assert "设计会话声明，宿主未独立核实" in qo["text"]
    # missing 组件 → 未验证
    qm = RS.qualify_claims(
        [_claim(origin="upstream")], proof_goal_min="paper_claim",
        baseline={"comparison": {"data": "same", "metric": "same",
                                 "budget": "same"},
                  "components": [{"name": "policy", "origin": "missing"}]})
    assert "未验证" in qm["text"]


def test_c_empty_claims_paper_min_is_format_error_and_wording():
    issues, _ = RS.validate_result_summary_v2(
        _summary(claims=[]), proof_goal_min="paper_claim",
        require_candidates=False)
    assert any("CLAIMS_EMPTY_FOR_PAPER_CLAIM" in x["message"] for x in issues)
    q = RS.qualify_claims([], proof_goal_min="paper_claim")
    assert q["text"] == "未声明主张，复现未验证"
    assert not q["allowed_reproduction_claim"]
    # 低档 proof_goal 拒
    low = [_claim(proof_goal="functional")]
    issues2, _ = RS.validate_result_summary_v2(
        _summary(claims=low), proof_goal_min="paper_claim",
        require_candidates=False)
    assert any("below host minimum" in x["message"] for x in issues2)


def test_c_claim_baseline_downgrade_only_and_worse_merge():
    base = {"comparison": {"data": "same", "metric": "same", "budget": "same"},
            "components": [{"name": "policy", "origin": "upstream"},
                           {"name": "env", "origin": "upstream"}]}
    # 求解者降级 data same→different，宿主取较差
    c = _claim(data="different")
    m = RS.merge_claim_baseline(base, [c])
    eff = m["effective_claims"][0]["effective"]
    assert eff["comparison"]["data"] == "different"
    assert eff["comparison"]["metric"] == "same"
    # 求解者自报 better（baseline different → solver same）被忽略并告警
    base2 = {"comparison": {"data": "different", "metric": "same",
                            "budget": "same"},
             "components": [{"name": "policy", "origin": "independent"}]}
    m2 = RS.merge_claim_baseline(base2, [_claim(origin="upstream")])
    eff2 = m2["effective_claims"][0]["effective"]
    assert eff2["comparison"]["data"] == "different"
    assert eff2["components"][0]["origin"] == "independent"
    assert m2["warnings"]
    # 求解者新增未声明组件 upstream → 按 missing；省略声明组件 → missing
    c3 = _claim(origin="upstream")
    c3["components"] = [{"name": "new_solver_component", "origin": "upstream"}]
    m3 = RS.merge_claim_baseline(base, [c3])
    comps3 = {x["name"]: x["origin"]
              for x in m3["effective_claims"][0]["effective"]["components"]}
    assert comps3["policy"] == "missing"
    assert comps3["env"] == "missing"
    assert comps3["new_solver_component"] == "missing"
    assert m3["warnings"]
    assert RS.validate_claim_baseline_declaration(base) == []
    assert RS.validate_claim_baseline_declaration({"comparison": {"data": "x"}})


def test_c_qualification_notes_session_declared_comparison():
    base = {"comparison": {"data": "same", "metric": "same", "budget": "same"},
            "components": [{"name": "policy", "origin": "upstream"}]}
    q0 = RS.qualify_claims([_claim(origin="upstream")],
                           proof_goal_min="paper_claim", baseline=base)
    assert "设计会话声明，宿主未独立核实" in q0["text"]
    q1 = RS.qualify_claims([_claim(origin="upstream")],
                           proof_goal_min="paper_claim", baseline=base,
                           host_verified_comparison=True)
    assert "设计会话声明，宿主未独立核实" not in q1["text"]
    q2 = RS.qualify_claims([_claim(origin="upstream")],
                           proof_goal_min="paper_claim", baseline=base,
                           host_verified_claim_ids=("c1",))
    assert "设计会话声明，宿主未独立核实" not in q2["text"]
    # 关键词规则
    assert RS.infer_proof_goal_min("请复现论文里的结果")[0] == "paper_claim"
    assert RS.infer_proof_goal_min("研究成功率随摩擦的变化")[0] == "research"
    assert RS.infer_proof_goal_min("做一个倒立摆 demo")[0] == "functional"
    assert RS.infer_proof_goal_min("   ")[0] == "paper_claim"


# ---- 求解者自报宿主字段 / 媒体错绑 / 错误分类 ------------------------------

def test_c_claimed_metrics_ignored_host_computes(tmp_path):
    bad_summary = _summary()
    bad_summary.update({"n_episodes_total": 999, "roles": {"main": 999},
                        "denominators": {"overall_main": 999},
                        "aggregate": {"n_episodes_total": 999}})
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws = _write_ws(tmp_path, recs, summary=bad_summary, contract=_contract())
    agg = RS.build_aggregate(ws, public_contract=_contract()["public_contract"],
                             require_candidates=False)
    assert agg["n_episodes_total"] == 4
    assert agg["denominators"]["overall_main"] == 4
    assert agg["roles"]["main"] == 4
    for k in ("n_episodes_total", "roles", "denominators", "aggregate"):
        assert any(k in w for w in agg["warnings"]), k


def test_c_media_misbinding_and_missing_rejected(tmp_path):
    recs = [
        _ep("e1", "light", media=["media/a.png"]),
        _ep("e2", "light", media=["media/a.png"]),
        _ep("e3", "heavy", media=["media/missing.png"]),
        _ep("e4", "heavy", media=["../outside.png"]),
    ]
    ws = _write_ws(tmp_path, recs, contract=_contract(),
                   media_files=[("media/a.png", b"PNGDATA")])
    agg = RS.build_aggregate(ws, public_contract=_contract()["public_contract"],
                             require_candidates=False)
    msgs = [x["message"] for x in _classes(agg, "observation")]
    assert any("multiple episodes" in m for m in msgs)
    assert any("media missing" in m for m in msgs)
    assert any("unsafe media path" in m or "workspace-relative" in m
               for m in [x["message"] for x in agg["issues"]])
    # 摘要媒体缺失/候选文件缺失
    s = _summary(media=[{"kind": "image", "path": "media/none.png",
                         "caption": "c", "what_it_shows": "w"}],
                 candidates=[{"id": "c1", "title": "t", "problem": "p",
                              "approach": "a", "applicable_conditions": "x",
                              "failed_attempts": "f", "limitations": "l",
                              "content": "正文", "files": ["missing.py"]}])
    ws2 = _write_ws(tmp_path / "s", [_ep("e1", "light")], summary=s,
                    contract=_contract())
    agg2 = RS.build_aggregate(ws2, public_contract=_contract()["public_contract"],
                              require_candidates=True)
    assert any("media missing" in x["message"]
               for x in _classes(agg2, "observation"))
    assert any("candidate file missing" in x["message"]
               for x in _classes(agg2, "format"))


def test_c_classify_verifier_checks_undeclared_format_is_instrument():
    body = {"public_contract": {
        "episode_plan": _plan(),
        "extra_fields": [{"path": "episodes.measurements[].torque",
                          "type": "number", "unit": "N*m", "required": True,
                          "example": 0.1, "formula": "tau=r x F"}]}}
    checks = [
        {"id": "declared_ok", "ok": False, "category": "format",
         "field": "episodes.measurements[].final_distance_m"},
        {"id": "extra_ok", "ok": False, "category": "format",
         "field": "episodes.measurements[].torque"},
        {"id": "undeclared", "ok": False, "category": "format",
         "field": "analysis/consistency_checks.json:relative_error"},
        {"id": "no_cat", "ok": False},
        {"id": "format_no_field", "ok": False, "category": "format"},
        {"id": "obs", "ok": False, "category": "observation"},
        {"id": "target", "ok": False, "category": "target"},
    ]
    cls = {c["check_id"]: c["class"] for c in
           RS.classify_verifier_checks(checks, body)}
    assert cls["declared_ok"] == "format"
    assert cls["extra_ok"] == "format"
    assert cls["undeclared"] == "instrument"
    assert cls["no_cat"] == "instrument"
    assert cls["format_no_field"] == "instrument"
    assert cls["obs"] == "observation"
    assert cls["target"] == "target"
    reasons = {c["check_id"]: c.get("reason") for c in
               RS.classify_verifier_checks(checks, body)}
    assert reasons["undeclared"] == "format_field_not_declared"


# ---- 自检脚本：python -I 空目录单文件运行 ----------------------------------

def test_c_format_selfcheck_isolated_stdlib_only(tmp_path):
    plan = _plan()
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws = _write_ws(tmp_path, recs, contract=_contract(plan))
    script_dir = tmp_path / "empty"
    script_dir.mkdir()
    script = script_dir / "selfcheck.py"
    script.write_text(RS.render_selfcheck_script(), encoding="utf-8")
    assert sorted(p.name for p in script_dir.iterdir()) == ["selfcheck.py"]

    def run():
        return subprocess.run(
            [sys.executable, "-I", str(script), str(ws), "--contract",
             str(ws / "input" / "PUBLIC_CONTRACT.json")],
            cwd=str(script_dir), capture_output=True, text=True, timeout=60)

    r = run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FORMAT OK" in r.stdout
    # 破坏多处：删一条主回合（格不足）、错单位、缺 summary.answer、非法 rerun_of
    bad_recs = [
        _ep("e1", "light"),
        _ep("e3", "heavy", meas=[
            {"name": "final_distance_m", "value": 70, "unit": "mm",
             "source": "sim"},
            {"name": "max_contact_force_n", "value": 0.5, "unit": "N",
             "source": "sim"}]),
        _ep("e4", "heavy"),
        _ep("r9", "light", rerun_of="ghost"),
    ]
    bad_summary = _summary()
    del bad_summary["answer"]
    ws_bad = _write_ws(tmp_path / "bad", bad_recs, summary=bad_summary,
                       contract=_contract(plan))
    r2 = subprocess.run(
        [sys.executable, "-I", str(script), str(ws_bad), "--contract",
         str(ws_bad / "input" / "PUBLIC_CONTRACT.json")],
        cwd=str(script_dir), capture_output=True, text=True, timeout=60)
    assert r2.returncode == 1
    out = r2.stdout
    assert "FORMAT ERROR" in out
    assert "expects 2 main episodes" in out
    assert "unit mismatch" in out
    assert "result_summary.answer" in out
    assert "references missing episode" in out
