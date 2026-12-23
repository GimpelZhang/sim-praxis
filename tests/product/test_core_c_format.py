"""C 批 C1：统一交付格式 v2 定义、表驱动校验、宿主汇总与单文件自检。"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Mapping

import pytest

from orchestrator.product import delivery_format as DF
from orchestrator.product import delivery_host as DH
from orchestrator.product import evidence_check as EC
from orchestrator.product import live_service as LS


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
            {"name": "max_contact_force_n", "unit": "N"}],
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
             "source": "sim"}]
    r = {"episode_id": eid,
         "condition": cond if cond is not None else _cond(mass, freq),
         "outcome": outcome, "measurements": meas,
         "media": list(media or []),
         "sampled_at": "2026-12-23T00:00:00Z"}
    if rerun_of is not None:
        r["rerun_of"] = rerun_of
    return r


def _summary(claims=None, media=None, candidates=None):
    return {"schema": DF.RESULT_SUMMARY_SCHEMA_V2,
            "answer": "合成样例结论", "limits": ["n=3 小样本"],
            "unknowns": [], "rerun_entry": "", "media": media or [],
            "candidates": candidates or [], "kb_usage": [],
            "claims": claims if claims is not None else []}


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


def test_c_prompt_format_generated_from_definition():
    fmt = DF.render_solve_format_text()
    assert fmt in LS.SOLVE_PROMPT
    assert LS.RESULT_SCHEMA_TEXT == DF.render_result_schema_text()
    assert DF.RESULT_SUMMARY_SCHEMA_V2 in LS.RESULT_SCHEMA_TEXT
    assert "simpraxis.product.b_result_summary.v1" not in LS.SOLVE_PROMPT
    assert "simpraxis.product.b_result_summary.v1" not in LS.RESULT_SCHEMA_TEXT
    for key in ("episodes.jsonl", "rerun_of", "episode_plan", "extra_fields",
                "claims", "derived/aggregate.json", "selfcheck.py"):
        assert key in fmt or key in LS.RESULT_SCHEMA_TEXT
    for spec in DF.EPISODE_FIELDS + DF.SUMMARY_FIELDS + DF.CLAIM_FIELDS:
        assert f"`{spec['name']}`" in fmt
        assert f"`{spec['name']}`" in LS.RESULT_SCHEMA_TEXT


def test_c_field_table_drives_validation_and_description():
    # 每个必需字段删掉都必须被校验报缺；枚举字段给错值必须报枚举非法
    rec = _ep("e1")
    for spec in DF.EPISODE_FIELDS:
        r = dict(rec)
        if spec["required"]:
            r.pop(spec["name"], None)
            issues = DF.validate_episode_records([r])
            assert any(x["path"].endswith("." + spec["name"])
                       for x in issues), spec["name"]
        if spec.get("enum"):
            r = dict(rec)
            r[spec["name"]] = "INVALID"
            issues = DF.validate_episode_records([r])
            assert any(x["path"].endswith("." + spec["name"]) and
                       "枚举" in x["message"] for x in issues), spec["name"]
    s = _summary()
    for spec in DF.SUMMARY_FIELDS:
        d = dict(s)
        if spec["required"]:
            d.pop(spec["name"], None)
            issues, _ = DF.validate_summary_doc(d, require_candidates=False)
            assert any(x["path"].endswith("." + spec["name"])
                       for x in issues), spec["name"]
        if spec.get("enum"):
            d = dict(s)
            d[spec["name"]] = "INVALID"
            issues, _ = DF.validate_summary_doc(d, require_candidates=False)
            assert any(x["path"].endswith("." + spec["name"]) for x in issues)
    # 说明文字与字段表同源：改描述会同时出现在渲染文本里
    assert DF.EPISODE_FIELDS[0]["desc"] in DF.render_solve_format_text()
    assert DF.MEASUREMENT_FIELDS[1]["desc"] in LS.RESULT_SCHEMA_TEXT


def _canon_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def test_c_canonical_bytes_and_digest_roundtrip():
    a = {"b": [1, 2], "a": "中文"}
    b = {"a": "中文", "b": [1, 2]}
    assert _canon_bytes(a) == _canon_bytes(b)
    assert hashlib.sha256(_canon_bytes(a)).hexdigest() == \
        hashlib.sha256(_canon_bytes(b)).hexdigest()
    assert len(hashlib.sha256(_canon_bytes(a)).hexdigest()) == 64
    c1, c2 = {"freq_level": "low", "mass_level": "light"}, \
        {"mass_level": "light", "freq_level": "low"}
    assert DF.condition_key(c1) == DF.condition_key(c2)
    raw = {"id": "C1", "kind": "doc", "title": "t", "problem": "p",
           "approach": "a", "applicable_conditions": "c",
           "failed_attempts": "f", "limitations": "l", "content": "body",
           "entry": "", "files": []}
    q1 = DH.qualify_candidates([raw], "限定")[0]
    q2 = DH.qualify_candidates([raw], "限定")[0]
    assert q1["candidate_version_digest"] == q2["candidate_version_digest"]
    assert len(q1["candidate_version_digest"]) == 64
    q3 = DH.qualify_candidates([raw], "限定-改")[0]
    assert q3["candidate_version_digest"] != q1["candidate_version_digest"]


def test_c_write_rejects_stale_digest(tmp_path):
    raw = {"id": "C1", "kind": "doc", "title": "t", "problem": "p",
           "approach": "a", "applicable_conditions": "c",
           "failed_attempts": "f", "limitations": "l", "content": "body",
           "entry": "", "files": []}
    q = DH.qualify_candidates([raw], "限定")[0]
    doc = {"schema": "simpraxis.product.live_result.v1",
           "qualification": "限定", "candidates": [q], "media": []}
    assert EC.check_candidates(doc, EC.verify_live_result(
        doc, tmp_path))[0].status == EC.STATUS_VERIFIED
    stale = dict(q, content="tampered-without-digest-recompute")
    doc2 = dict(doc, candidates=[stale])
    cc = EC.check_candidates(doc2, EC.verify_live_result(doc2, tmp_path))
    assert cc[0].status == EC.STATUS_MISMATCH and "digest" in cc[0].detail


def test_c_missing_required_fields_rejected():
    bad = _summary()
    del bad["answer"]
    del bad["schema"]
    issues, _ = DF.validate_summary_doc(bad, require_candidates=False)
    paths = {x["path"] for x in issues}
    assert "result_summary.answer" in paths
    assert "result_summary.schema" in paths
    ep = _ep("e1")
    del ep["measurements"]
    assert any(x["path"].endswith(".measurements")
               for x in DF.validate_episode_records([ep]))


def test_c_type_arrays_and_extra_fields_definition():
    # C10 类：类型为字符串数组的枚举在字段表一处声明、可自省、按定义可读
    spec = next(f for f in DF.EPISODE_FIELDS if f["name"] == "outcome")
    assert isinstance(spec["enum"], tuple)
    assert all(isinstance(x, str) for x in spec["enum"])
    assert DF.DELIVERY_FORMAT_VERSION == 2
    assert DF.PROOF_GOALS == ("functional", "research", "paper_claim")
    assert DF.validate_episode_records([_ep("e1")]) == []
    assert any("outcome" in x["path"] for x in
               DF.validate_episode_records([_ep("e1", outcome="maybe")]))
    extra = [{"path": "episodes.measurements[].torque", "type": "number",
              "unit": "N*m", "required": True, "example": 0.1,
              "formula": "tau = r x F", "tolerance": 1e-3,
              "denominator": "mass_kg"}]
    assert DF.validate_extra_fields_declaration(extra) == []
    # #1/#3/#6 嵌套错例：数组元素缺失/错类型/枚举错必须报对应路径
    bad_sum = _summary()
    bad_sum.update({"media": [{}], "candidates": [{}],
                    "kb_usage": [{}], "claims": [{}]})
    nested, _ = DF.validate_summary_doc(
        bad_sum, proof_goal_min="paper_claim", require_candidates=False)
    paths = [x["path"] for x in nested]
    assert "result_summary.media[0].kind" in paths
    assert "result_summary.candidates[0].id" in paths
    assert "result_summary.kb_usage[0].source_id" in paths
    assert "result_summary.claims[0].proof_goal" in paths
    bad_rec = _ep("e1", meas=[{"value": "bad"}, 7])
    out = DF.validate_episode_records([bad_rec])
    assert any(x["path"].endswith("measurements[0].unit") for x in out)
    assert any(x["path"].endswith("measurements[1]") for x in out)
    assert DF.validate_extra_fields_declaration(
        [{"path": "x", "type": "float", "unit": None, "required": "yes",
          "example": 1}])
    assert DF.validate_claim_baseline_declaration(
        {"comparison": {"data": "same", "metric": "same", "budget": "same"},
         "components": [{"name": "p", "origin": "upstream"}]}) == []
    assert DF.validate_claim_baseline_declaration(
        {"comparison": {"data": "x"}})


def test_c_episode_plan_missing_cell_count_and_unit(tmp_path):
    recs = [
        _ep("e1", "light"),
        _ep("e3", "heavy"),
        _ep("e4", "heavy", meas=[
            {"name": "final_distance_m", "value": 0.07, "unit": "mm",
             "source": "sim"}])]
    ws = _write_ws(tmp_path, recs, contract=_contract())
    agg = DH.build_aggregate(ws, public_contract=_contract()["public_contract"],
                             require_candidates=False)
    obs = _classes(agg, "observation")
    assert agg["episode_plan_check"]["ok"] is False
    assert agg["episode_plan_check"]["missing_cells"]
    assert any("期望 2 条主回合" in x["message"] for x in obs)
    assert any("单位不符" in x["message"] for x in obs)
    assert any("缺少必需测量" in x["message"] for x in obs)
    recs2 = [_ep("e1", "light"), _ep("e2", "light"),
             _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws2 = _write_ws(tmp_path / "ok", recs2, contract=_contract())
    # #6 嵌套错单位/错类型：measurements 元素缺 unit + 非对象
    recs_bad = [_ep("e1", "light"),
                _ep("e2", "light", meas=[{"value": "bad"}, 7]),
                _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws_bad = _write_ws(tmp_path / "badm", recs_bad, contract=_contract())
    agg_bad = DH.build_aggregate(
        ws_bad, public_contract=_contract()["public_contract"],
        require_candidates=False)
    assert any(x["path"].endswith("measurements[0].name")
               for x in _classes(agg_bad, "format"))
    assert any(x["path"].endswith("measurements[1]")
               for x in _classes(agg_bad, "format"))
    assert any("缺少必需测量" in x["message"]
               for x in _classes(agg_bad, "observation"))
    agg2 = DH.build_aggregate(ws2,
                              public_contract=_contract()["public_contract"],
                              require_candidates=False)
    assert agg2["episode_plan_check"]["ok"] is True
    assert not _classes(agg2, "observation")
    assert agg2["n_episodes_total"] == 4
    assert agg2["denominators"]["overall_main"] == 4


def test_c_episode_plan_no_episodes_requires_reason(tmp_path):
    plan = _plan(no_episodes=True, reason="纯文档整理，无回合")
    ws = _write_ws(tmp_path, [], contract=_contract(plan))
    agg = DH.build_aggregate(ws, public_contract=_contract(plan)["public_contract"],
                             require_candidates=False)
    assert any("NO_EPISODES.md" in x["path"] for x in _classes(agg, "format"))
    (ws / "records" / "NO_EPISODES.md").write_text("无回合任务说明\n",
                                                    encoding="utf-8")
    agg2 = DH.build_aggregate(ws, public_contract=_contract(plan)["public_contract"],
                              require_candidates=False)
    assert agg2["episode_plan_check"]["ok"] is True
    ws3 = _write_ws(tmp_path / "r", [_ep("e1")], contract=_contract(plan))
    (ws3 / "records" / "NO_EPISODES.md").write_text("x\n", encoding="utf-8")
    agg3 = DH.build_aggregate(ws3, public_contract=_contract(plan)["public_contract"],
                              require_candidates=False)
    assert agg3["episode_plan_check"]["ok"] is False
    assert _classes(agg3, "observation")


def test_c_delete_main_episode_rejected_by_plan(tmp_path):
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws = _write_ws(tmp_path, recs, contract=_contract())
    ws2 = _write_ws(tmp_path / "del", recs[:1] + recs[2:],
                    contract=_contract())
    agg = DH.build_aggregate(ws2, public_contract=_contract()["public_contract"],
                             require_candidates=False)
    assert agg["episode_plan_check"]["ok"] is False
    assert any(x["expected"] == 2 and x["found"] == 1
               for x in agg["episode_plan_check"]["count_errors"])
    assert _classes(agg, "observation")
    agg_ok = DH.build_aggregate(ws, public_contract=_contract()["public_contract"],
                                require_candidates=False)
    assert agg_ok["episode_plan_check"]["ok"] is True


def test_c_solver_rerun_excluded_from_main_and_mismatch_listed(tmp_path):
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy"),
            _ep("r1", "light", outcome="failure", rerun_of="e1")]
    ws = _write_ws(tmp_path, recs, contract=_contract())
    agg = DH.build_aggregate(ws, public_contract=_contract()["public_contract"],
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
    recs2 = recs[:4] + [_ep("r1", "light", outcome="success", rerun_of="e1")]
    ws2 = _write_ws(tmp_path / "b", recs2, contract=_contract())
    agg2 = DH.build_aggregate(ws2, public_contract=_contract()["public_contract"],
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
        issues = DF.validate_episode_records(recs)
        assert any(x["path"].endswith(".rerun_of") for x in issues), recs


def test_c_independent_role_only_from_host_runs(tmp_path):
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy")]
    rec_role = _ep("r1", "light", rerun_of="e1")
    rec_role["role"] = "independent_rerun"
    ws = _write_ws(tmp_path, recs + [rec_role], contract=_contract())
    body = _contract()["public_contract"]
    agg = DH.build_aggregate(ws, public_contract=body,
                             require_candidates=False)
    assert agg["roles"]["solver_rerun"] == 1
    assert agg["roles"]["independent_rerun"] == 0
    assert any("ignored solver-reported role" in w
               for w in agg["warnings"])
    host = [{"role": "independent_rerun",
             "records": [_ep("ir1", "light", outcome="success",
                             rerun_of="e1")]},
            {"role": "hidden",
             "records": [_ep("h1", "heavy", outcome="success")]}]
    ws2 = _write_ws(tmp_path / "h", recs, contract=_contract())
    agg2 = DH.build_aggregate(ws2, public_contract=body, host_runs=host,
                              require_candidates=False)
    assert agg2["roles"]["independent_rerun"] == 1
    assert agg2["roles"]["hidden"] == 1
    assert agg2["denominators"]["overall_main"] == 4
    assert agg2["independent_rerun"]["present"] is True
    assert agg2["independent_rerun"]["consistent"] is True


def test_c_empty_claims_paper_min_is_format_error():
    issues, _ = DF.validate_summary_doc(
        _summary(claims=[]), proof_goal_min="paper_claim",
        require_candidates=False)
    assert any("CLAIMS_EMPTY_FOR_PAPER_CLAIM" in x["message"] for x in issues)
    low = [{"id": "c1", "statement": "s", "proof_goal": "functional",
            "work": [], "source": "",
            "components": [{"name": "p", "origin": "upstream"}],
            "comparison": {"data": "same", "metric": "same",
                           "budget": "same"}, "evidence": []}]
    issues2, _ = DF.validate_summary_doc(
        _summary(claims=low), proof_goal_min="paper_claim",
        require_candidates=False)
    assert any("低于宿主下限" in x["message"] for x in issues2)


def test_c_claimed_metrics_ignored_host_computes(tmp_path):
    bad = _summary()
    bad.update({"n_episodes_total": 999, "roles": {"main": 999},
                "denominators": {"overall_main": 999},
                "aggregate": {"n_episodes_total": 999}})
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws = _write_ws(tmp_path, recs, summary=bad, contract=_contract())
    agg = DH.build_aggregate(ws, public_contract=_contract()["public_contract"],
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
        _ep("e4", "heavy", media=["../outside.png"])]
    ws = _write_ws(tmp_path, recs, contract=_contract(),
                   media_files=[("media/a.png", b"PNGDATA")])
    agg = DH.build_aggregate(ws, public_contract=_contract()["public_contract"],
                             require_candidates=False)
    msgs = [x["message"] for x in _classes(agg, "observation")]
    assert any("多个回合" in m for m in msgs)
    assert any("媒体缺失" in m for m in msgs)
    assert any("相对路径" in x["message"] for x in agg["issues"])
    s = _summary(media=[{"kind": "image", "path": "media/none.png",
                         "caption": "c", "what_it_shows": "w"}],
                 candidates=[{"id": "c1", "title": "t", "problem": "p",
                              "approach": "a", "applicable_conditions": "x",
                              "failed_attempts": "f", "limitations": "l",
                              "content": "正文", "files": ["missing.py"]}])
    ws2 = _write_ws(tmp_path / "s", [_ep("e1", "light")], summary=s,
                    contract=_contract())
    agg2 = DH.build_aggregate(ws2, public_contract=_contract()["public_contract"],
                              require_candidates=True)
    assert any("媒体缺失" in x["message"]
               for x in _classes(agg2, "observation"))
    assert any("候选文件缺失" in x["message"]
               for x in _classes(agg2, "format"))


def test_c_format_selfcheck_copied_file_isolated_and_host_parity(tmp_path):
    """design 返工 #3：宿主 import 校验与 python -I 跑复制件，
    同一批错例给出相同的问题集合；复制件是 delivery_format.py 原文单文件。"""
    plan = _plan()
    recs = [_ep("e1", "light"), _ep("e2", "light"),
            _ep("e3", "heavy"), _ep("e4", "heavy")]
    ws = _write_ws(tmp_path, recs, contract=_contract(plan))
    script_dir = tmp_path / "empty"
    script_dir.mkdir()
    script = script_dir / "selfcheck.py"
    script.write_bytes(
        Path(DF.__file__).read_bytes())
    assert sorted(p.name for p in script_dir.iterdir()) == ["selfcheck.py"]

    def cli(ws_dir):
        return subprocess.run(
            [sys.executable, "-I", str(script), str(ws_dir), "--contract",
             str(ws_dir / "input" / "PUBLIC_CONTRACT.json")],
            cwd=str(script_dir), capture_output=True, text=True, timeout=60)

    r = cli(ws)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FORMAT OK" in r.stdout
    bad_recs = [
        _ep("e1", "light"),
        _ep("e3", "heavy", meas=[
            {"name": "final_distance_m", "value": 70, "unit": "mm",
             "source": "sim"},
            {"name": "max_contact_force_n", "value": 0.5, "unit": "N",
             "source": "sim"}]),
        _ep("e4", "heavy"),
        _ep("r9", "light", rerun_of="ghost")]
    bad_summary = _summary()
    del bad_summary["answer"]
    bad_summary.update({"media": [{}], "kb_usage": [{}], "claims": [{}]})
    ws_bad = _write_ws(tmp_path / "bad", bad_recs, summary=bad_summary,
                       contract=_contract(plan))
    r2 = cli(ws_bad)
    assert r2.returncode == 1
    out = r2.stdout
    assert "FORMAT ERROR" in out
    assert "期望 2 条主回合" in out
    assert "单位不符" in out
    assert "result_summary.answer" in out
    assert "result_summary.media[0].kind" in out
    assert "result_summary.kb_usage[0].source_id" in out
    assert "result_summary.claims[0].proof_goal" in out
    assert "指向不存在回合" in out
    cli_issues = {
        line[len("FORMAT ERROR: "):] for line in out.splitlines()
        if line.startswith("FORMAT ERROR: ")}
    host = DF.validate_workspace(
        ws_bad, _contract(plan), require_candidates=False)
    host_issues = {DF.format_issue_line(x) for x in host["issues"]}
    assert cli_issues == host_issues


def test_c_field_table_recursive_all_levels_and_nested_examples():
    """从字段表递归遍历所有层级；并覆盖 design 实测的嵌套错例。"""
    import copy

    def set_at(root, keys, val):
        cur = root
        for k in keys[:-1]:
            cur = cur[k]
        cur[keys[-1]] = val

    def del_at(root, keys):
        cur = root
        for k in keys[:-1]:
            cur = cur[k]
        del cur[keys[-1]]

    wrong = {"string": 123, "number": "bad", "integer": "bad",
             "boolean": "bad", "array": "bad", "object": "bad"}

    def walk(fields, sample, keys, path, validator, root_factory):
        for spec in fields:
            name, fpath = spec["name"], path + "." + spec["name"]
            kc = keys + [name]
            val = sample.get(name) if isinstance(sample, dict) else None
            if spec["required"]:
                bad = root_factory()
                del_at(bad, kc)
                out = validator(bad)
                assert any(x["path"] == fpath and "缺少必需字段" in x["message"]
                           for x in out), (fpath, out)
            if spec.get("enum"):
                bad = root_factory()
                set_at(bad, kc, "INVALID")
                out = validator(bad)
                assert any(x["path"] == fpath and "枚举" in x["message"]
                           for x in out), (fpath, out)
            elif spec["type"] in wrong and not spec.get("fields") and \
                    not isinstance(spec.get("item"), (list, Mapping)):
                bad = root_factory()
                set_at(bad, kc, wrong[spec["type"]])
                out = validator(bad)
                assert any(x["path"] == fpath for x in out), (fpath, out)
            if spec.get("fields") and isinstance(val, dict):
                walk(spec["fields"], val, kc, fpath, validator, root_factory)
            if isinstance(spec.get("item"), list) and \
                    isinstance(val, list) and val:
                walk(spec["item"], val[0], kc + [0], fpath + "[0]",
                     validator, root_factory)
            if isinstance(spec.get("item"), Mapping) and \
                    isinstance(val, list) and val:
                item = spec["item"]
                bad = root_factory()
                set_at(bad, kc, ["INVALID" if item.get("enum")
                                 else wrong.get(item["type"], 1)])
                out = validator(bad)
                assert any(x["path"].startswith(fpath + "[0]") for x in out), \
                    (fpath, out)

    # 1) 回合记录（含 measurements 数组元素）
    rec = _ep("e1")
    walk(DF.EPISODE_FIELDS, rec, [0], "records/episodes.jsonl[0]",
         lambda r: DF.validate_episode_records(r),
         lambda: [copy.deepcopy(rec)])
    # 2) result_summary（含 media/candidates/kb_usage/claims/components）
    summary = _summary(
        media=[{"kind": "image", "path": "media/a.png", "caption": "c",
                "what_it_shows": "w"}],
        candidates=[{"id": "c1", "title": "t", "problem": "p",
                     "approach": "a", "applicable_conditions": "x",
                     "failed_attempts": "f", "limitations": "l",
                     "content": "body", "entry": "run.py",
                     "files": ["run.py"]}])
    summary["kb_usage"] = [{"source_id": "s", "used": True, "how": "h"}]
    summary["claims"] = [{
        "id": "c1", "statement": "s", "proof_goal": "functional",
        "work": ["adaptation"], "source": "",
        "components": [{"name": "p", "origin": "upstream"}],
        "comparison": {"data": "same", "metric": "same", "budget": "same"},
        "evidence": ["e"]}]
    walk(DF.SUMMARY_FIELDS, summary, [], "result_summary",
         lambda d: DF.validate_summary_doc(d, require_candidates=False)[0],
         lambda: copy.deepcopy(summary))
    # 3) episode_plan（conditions/required_measurements 元素）
    plan = _plan()
    walk(DF.EPISODE_PLAN_FIELDS, plan, [], "public_contract.episode_plan",
         DF.validate_episode_plan_declaration, lambda: copy.deepcopy(plan))
    # 4) extra_fields 项与 claim_baseline
    ef = {"path": "episodes.measurements[].torque", "type": "number",
          "unit": "N*m", "required": True, "example": 0.1,
          "formula": "tau=r x F", "tolerance": 1e-3}
    walk(DF.EXTRA_FIELD_FIELDS, ef, [0],
         "public_contract.extra_fields[0]",
         DF.validate_extra_fields_declaration,
         lambda: [copy.deepcopy(ef)])
    base = {"comparison": {"data": "same", "metric": "same",
                           "budget": "same"},
            "components": [{"name": "p", "origin": "upstream"}]}
    walk(DF.BASELINE_FIELDS, base, [], "public_contract.claim_baseline",
         DF.validate_claim_baseline_declaration, lambda: copy.deepcopy(base))

    # design 实测嵌套错例：不得静默通过
    bad_rec = _ep("e1", meas=[{"value": "bad"}, 7])
    out = DF.validate_episode_records([bad_rec])
    assert any("measurements[0].name" in x["path"] for x in out), out
    assert any("measurements[0].unit" in x["path"] for x in out), out
    assert any("measurements[1]" in x["path"] for x in out), out
    bad_sum = _summary()
    bad_sum.update({"media": [{}], "candidates": [{}],
                    "kb_usage": [{}], "claims": [{}]})
    out, _ = DF.validate_summary_doc(bad_sum, proof_goal_min="paper_claim",
                                     require_candidates=False)
    paths = [x["path"] for x in out]
    for prefix, field in (("result_summary.media[0]", "kind"),
                          ("result_summary.candidates[0]", "id"),
                          ("result_summary.kb_usage[0]", "source_id"),
                          ("result_summary.claims[0]", "proof_goal")):
        assert any(p == f"{prefix}.{field}" for p in paths), (prefix, paths)
    bad_plan = {"no_episodes": False, "conditions": [{}],
                "required_measurements": [{}]}
    out = DF.validate_episode_plan_declaration(bad_plan)
    assert any("conditions[0].key" in x["path"] for x in out), out
    assert any("required_measurements[0].name" in x["path"]
               for x in out), out
    bad_base = {"comparison": {"data": "same"},
                "components": [{}]}
    out = DF.validate_claim_baseline_declaration(bad_base)
    assert any("components[0].name" in x["path"] for x in out), out
