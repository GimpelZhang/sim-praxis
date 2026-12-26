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
            "unknowns": [], "rerun_entry": "python run.py", "media": media or [],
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


