"""研究结论候选确定性提取：六字段、同构候选 schema、契约 v2 与可写入性（离线）。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from orchestrator.product.errors import ProductError
from orchestrator.product.live_cards import build_signoff_card
from orchestrator.product import research_extract as RX
from orchestrator.product.writer_core import (
    ProductionWriterAdapter, candidate_summary_digest)


def _doc(task_id="pt-abc123456789"):
    return {
        "schema": "simpraxis.product.live_result.v1",
        "task_id": task_id, "engine_version": "abc1234",
        "status": "accepted", "finalized_utc": "2026-12-21T00:00:00Z",
        "headline": "合成研究发现：A 条件 3/4 成功，B 条件 0/4",
        "answer": ("在固定的 2×2 网格与 3 个配对初态中：总体 3/4 成功；"
                   "B 条件全部失败并伴随 overshoot。"),
        "key_values": {"stable_a": "3/4", "c_b": "0/4",
                       "most_common_failure": "overshoot",
                       "note": "n=4 小样本"},
        "limits": ["仅固定网格与固定增益", "n=4 不是总体估计"],
        "unknowns": ["隐藏初始态未知"],
        "checks": [{"name": "C01", "ok": True, "detail": "x"},
                   {"name": "C02", "ok": True, "detail": "y"}],
        "verdict": {"accepted": True, "checks": [
            {"id": "C01", "ok": True}, {"id": "C02", "ok": True}]},
        "media": [{"kind": "image", "path": "/mnt/ev/media/00.png",
                   "source_rel": "media/00.png", "bytes": 10,
                   "sha256": "a" * 64, "caption": "图"}],
        "signoff": {"required": False},
    }


def _write_source(tmp_path: Path):
    ev = tmp_path / "ev"
    ev.mkdir()
    res = ev / "result.json"
    res.write_text(json.dumps(_doc(), ensure_ascii=False), encoding="utf-8")
    intake = ev / "intake.json"
    intake.write_text(json.dumps({
        "status": "accepted", "task_id": "pt-abc123456789",
        "understood": {"statement": "合成研究问题是什么？", "track": 2}},
        ensure_ascii=False), encoding="utf-8")
    return res, intake, ev


def test_extract_six_fields_schema_determinism_and_no_rewrite(tmp_path):
    res, intake, ev = _write_source(tmp_path)
    before = res.read_bytes()
    out = RX.extract_research_candidates(
        result=_doc(), intake=json.loads(intake.read_text()),
        result_path=res, intake_path=intake, evidence_dir=ev, label="a2")
    out2 = RX.extract_research_candidates(
        result=_doc(), intake=json.loads(intake.read_text()),
        result_path=res, intake_path=intake, evidence_dir=ev, label="a2")
    assert res.read_bytes() == before  # 原 result 零改写
    assert out == out2  # 逐字节确定性（extracted_utc 同 if same second?）
    c = out["candidates"][0]
    assert re.match(r"^[A-Za-z0-9_.-]{1,48}$", c["id"])
    assert set(c["six_fields"]) == {"结论", "适用条件", "局限", "证据",
                                     "拟入库范围", "来源"}
    assert c["kind"] == "doc" and c["files"] == [] and c["entry"] == ""
    for sec in ("## 结论", "## 适用条件", "## 局限", "## 失败尝试与负结果",
                "## 证据", "## 拟入库范围", "## 来源"):
        assert sec in c["content"]
    assert "3/4" in c["content"] and "0/4" in c["content"]
    assert "overshoot" in c["failed_attempts"]
    assert c["candidate_version_digest"] == RX.candidate_version_digest(c)
    assert out["signoff_required_original"] is False
    assert out["source_result_sha256"] == hashlib.sha256(before).hexdigest()
    assert c["six_fields"]["来源"]["task_id"] == "pt-abc123456789"


def test_extract_rejects_non_accepted_or_wrong_schema(tmp_path):
    res, intake, ev = _write_source(tmp_path)
    bad = _doc()
    bad["schema"] = "other"
    with pytest.raises(ProductError) as ei:
        RX.extract_research_candidates(result=bad, intake=None,
                                       result_path=res)
    assert ei.value.code == "RESEARCH_SOURCE_SCHEMA"
    bad2 = _doc()
    bad2["status"] = "negative"
    with pytest.raises(ProductError) as ei2:
        RX.extract_research_candidates(result=bad2, intake=None,
                                       result_path=res)
    assert ei2.value.code == "RESEARCH_SOURCE_NOT_ACCEPTED"
    with pytest.raises(ProductError) as ei3:
        RX.extract_research_candidates(result=_doc(), intake=None,
                                       result_path=tmp_path / "missing.json")
    assert ei3.value.code == "RESEARCH_SOURCE_MISSING"


def test_extracted_candidate_is_writable_by_existing_writer_schema(tmp_path):
    res, intake, ev = _write_source(tmp_path)
    cand = RX.extract_research_candidates(
        result=_doc(), intake=json.loads(intake.read_text()),
        result_path=res, intake_path=intake, evidence_dir=ev, label="a2"
    )["candidates"][0]
    priv = tmp_path / "priv"
    priv.mkdir()
    kb = tmp_path / "kb"
    (kb / "knowledge").mkdir(parents=True)
    (kb / "knowledge" / "README.md").write_text("# KB\n", encoding="utf-8")
    adapter = ProductionWriterAdapter(priv / "product",
                                      private_kb_root=priv,
                                      kb_source=kb)
    approval = {
        "schema": "simpraxis.product.kb_approval.v1",
        "kb_state": "已签收，待入库",
        "candidate_digest": cand["candidate_version_digest"],
        "target_scope": "private_kb",
        "approver_id": "fixture:reviewer",
        "decision_id": "fixture-decision-1",
        "signoff_receipt": {
            "schema": "simpraxis.product.signoff_receipt.v1",
            "decision_id": "fixture-decision-1",
            "approver_id": "fixture:reviewer",
            "candidate_digest": cand["candidate_version_digest"],
            "candidate_summary_digest": candidate_summary_digest(cand),
            "purpose": "private_kb_signoff",
            "visibility_scope": "private",
        },
    }
    rec = adapter.deliver(cand, approval)
    assert rec["candidate_id"] == cand["id"]
    assert adapter.current()["items"][0]["id"] == cand["id"]
    hit = adapter.search("合成研究发现 A 条件", top_k=3)
    assert any(h["source_id"] == "signed:" + cand["id"]
               for h in hit.get("hits") or [])


def test_contract_v2_default_generation_and_history_preserved(tmp_path):
    res, intake, ev = _write_source(tmp_path)
    contract_v1 = {"signoff_required": False}
    assert RX.attach_research_candidates_in_memory(
        contract_v1, {"task_id": "pt-abc123456789", "statement": "q"},
        _doc(), result_path=res) is None
    contract_v2 = {"contract_version": 2, "signoff_required": False}
    out = RX.attach_research_candidates_in_memory(
        contract_v2, {"task_id": "pt-abc123456789", "statement": "合成研究问题是什么？"},
        _doc(), result_path=res, evidence_dir=ev)
    assert out is not None
    assert out["research_candidate_extraction"]["contract_version"] == 2
    assert out["research_candidates"][0]["id"].startswith("research-")
    # 历史机制事实保留：signoff_required 字段不改写
    assert out["signoff"]["required"] is False
    out_file = RX.attach_research_candidates_v2(
        contract_v2, {"task_id": "pt-abc123456789"},
        _doc(), result_path=res, intake_path=intake, evidence_dir=ev)
    assert out_file["research_candidates"][0]["candidate_version_digest"] == \
        out["research_candidates"][0]["candidate_version_digest"]
    # signoff_required=true 不走研究提取附加路径
    assert RX.attach_research_candidates_in_memory(
        {"contract_version": 2, "signoff_required": True},
        {"task_id": "pt-abc123456789", "statement": "q"},
        _doc(), result_path=res) is None


def test_signoff_card_shows_evidence_source_and_clips_long_fields(tmp_path):
    res, intake, ev = _write_source(tmp_path)
    cand = RX.extract_research_candidates(
        result=_doc(), intake=json.loads(intake.read_text()),
        result_path=res, intake_path=intake, evidence_dir=ev, label="a2"
    )["candidates"][0]
    cand = dict(cand)
    cand["limitations"] = "长局限" * 2000
    card, expected = build_signoff_card(
        task={"task_id": cand["six_fields"]["来源"]["task_id"],
              "statement": "合成研究问题是什么？"},
        candidate=cand, card_task_id="signoff-x", expires_at_ms=123)
    text = json.dumps(card, ensure_ascii=False)
    assert "**证据**" in text and "**来源**" in text
    assert "…" in text
    assert len(text.encode("utf-8")) < 30000
    assert expected == {"candidate_id": cand["id"],
                        "candidate_version_digest":
                            cand["candidate_version_digest"]}
