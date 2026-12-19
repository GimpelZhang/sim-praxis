"""T3.2/AC10 + T6.1/AC16 离线部：来源对账、精确定位、回归例、降级与五要素记录。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator.product.retrieval import (
    RetrievalIndex, SemanticUnavailable, enumerate_sources)

KB = Path("/home/vipuser/embodied-ai-sim-knowledge-base")


def test_source_inventory_fields_and_hashes():
    inv = enumerate_sources(KB)
    kinds = {}
    for s in inv:
        kinds[s.kind] = kinds.get(s.kind, 0) + 1
        assert len(s.sha256) == 64
        assert s.source_id and s.relpath and s.title and s.version
        assert s.applicable and s.license
        assert Path(s.abs_path).exists()
    assert kinds["knowledge"] >= 49
    assert kinds["solution"] == 25
    assert kinds["skill"] >= 1
    assert any(s.relpath == "knowledge/real2worlds2real_repro_playbook.md"
               and s.license == "Apache-2.0" for s in inv)
    # solution manifest 经 resolver 校验
    sol = next(s for s in inv if s.relpath ==
               "solutions/track1_tools/01_maniskill_pushcube/manifest.yaml")
    assert sol.extra["manifest_valid"] is True
    assert sol.extra["files"]


def test_regression_queries_without_filenames():
    idx = RetrievalIndex(KB)
    r1 = idx.search("如何对照独立上限和实际执行力", top_k=10)
    assert r1["status"] == "ok"
    rels1 = [h["relpath"] for h in r1["hits"]]
    assert "knowledge/real2worlds2real_repro_playbook.md" in rels1
    # Q24 正文（不含文件名）
    r2 = idx.search("关节扭矩上限被篡改 防作弊 硬件物理极限", top_k=10)
    assert r2["hits"][0]["relpath"] == \
        "knowledge/track2_q24_torque_cheat_guard_s2e1_answer.md"
    assert "扭矩" in r2["hits"][0]["snippet"] or "硬件" in r2["hits"][0]["snippet"]
    assert r2["hits"][0]["locator"].startswith(
        "knowledge/track2_q24_torque_cheat_guard_s2e1_answer.md:")
    # 既有方案
    r3 = idx.search("ManiSkill3 PushCube rollout", top_k=5)
    assert r3["hits"][0]["relpath"] == \
        "solutions/track1_tools/01_maniskill_pushcube/manifest.yaml"
    for h in (r1["hits"][0], r2["hits"][0], r3["hits"][0]):
        assert h["match_reason"] and h["sha256"] and h["version"]
        assert h["applicable"] and h["license"]
    # 报错精确定位与版本/工具链
    r4 = idx.search("CONFIG_TAMPER 静态配置审计", top_k=5)
    assert r4["status"] == "ok"
    assert any("扭矩" in h["relpath"] or "torque" in h["relpath"]
               for h in r4["hits"])
    r5 = idx.search("SAPIEN 3.0.3 ManiSkill3 PushCube", top_k=5)
    assert r5["hits"][0]["relpath"].startswith("solutions/track1_tools/")


def test_signed_asset_not_found_before_after(tmp_path):
    signed = tmp_path / "signed"
    signed.mkdir()
    body = "# 合成签收资产：wangge 反重力夹具校准协议\n\n" \
           "本条目只用于回归：wangge_anti_gravity_clamp 校准三步法。\n"
    (signed / "note.md").write_text(body, encoding="utf-8")
    import hashlib
    sha = hashlib.sha256(body.encode()).hexdigest()
    (signed / "signed_manifest.json").write_text(json.dumps({
        "schema": "simpraxis.product.signed_manifest.v1",
        "items": [{"id": "c1", "relpath": "note.md", "sha256": sha,
                   "title": "wangge 反重力夹具校准协议",
                   "version": "v1", "applicable": "synthetic",
                   "license": "private-signed"}]}, ensure_ascii=False),
        encoding="utf-8")
    before = RetrievalIndex(KB).search("wangge_anti_gravity_clamp", top_k=5)
    assert all("wangge" not in h["relpath"] for h in before["hits"])
    idx = RetrievalIndex(KB, signed_root=signed)
    after = idx.search("wangge_anti_gravity_clamp 校准三步法", top_k=5)
    assert after["hits"][0]["source_id"] == "signed:c1"
    assert after["hits"][0]["sha256"] == sha
    raw = idx.deliver_hit(after["hits"][0])
    assert raw.decode() == body


def test_semantic_fallback_index_unreachable_and_zero_hits(tmp_path):
    log = tmp_path / "retrieval.jsonl"

    def _sem_fail(q, sources, k):
        raise SemanticUnavailable("semantic index missing")

    idx = RetrievalIndex(KB, semantic_backend=_sem_fail)
    r = idx.search("扭矩上限被篡改", top_k=3, log_path=log, phase="startup")
    assert r["mode"] == "lexical_fallback"
    assert r["semantic_status"] == "unavailable"
    assert "semantic index missing" in r["fallback_reason"]
    assert r["hits"]
    # 零命中与不可达分开
    z = idx.search("zzzz_no_such_term_zzzz", top_k=3, log_path=log,
                   phase="after_error")
    assert z["status"] == "zero_hits" and z["hits"] == []
    assert z["no_match_branch"] == "no_candidate_above_threshold"
    bad = RetrievalIndex(tmp_path / "nonexistent_kb")
    u = bad.search("anything", log_path=log)
    assert u["status"] == "index_unreachable"
    assert u["no_match_branch"] == "index_unreachable"
    # 五要素日志：匹配理由/投递摘要/无匹配分支/真实哈希/去向
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 3
    assert rows[0]["destination"] == "task_evidence"
    assert rows[0]["hits"][0]["match_reason"] and rows[0]["delivered_digests"]
    assert rows[1]["status"] == "zero_hits" and rows[1]["no_match_branch"]
    assert rows[2]["status"] == "index_unreachable"
    assert all(r["phase"] in ("startup", "after_error") for r in rows)
