"""V5：产品语义索引（mpnet/768 独立派生目录）+ r4 融合与三态降级测试（离线、合成嵌入器）。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from orchestrator.product import semantic_index as SI
from orchestrator.product.errors import ProductError
from orchestrator.product.retrieval import RetrievalIndex


def _kb(tmp_path: Path) -> Path:
    kb = tmp_path / "kb"
    (kb / "knowledge").mkdir(parents=True)
    (kb / "knowledge" / "sem.md").write_text(
        "# 语义近邻 概念甲\n\n这是只谈概念甲与语义近邻的文档。\n",
        encoding="utf-8")
    (kb / "knowledge" / "lex.md").write_text(
        "# 精确词\n\nlex_target_tok 是只出现一次的精确标识符。\n",
        encoding="utf-8")
    return kb


def _doc_embed(texts):
    out = []
    for t in texts:
        v = np.zeros(SI.MODEL_DIM, dtype=np.float32)
        if "语义近邻" in t or "概念甲" in t:
            v[0] = 1.0
        if "lex_target_tok" in t:
            v[1] = 1.0
        v[767] = 0.01
        out.append(v)
    return out


def _query_embed(texts):
    out = []
    for t in texts:
        v = np.zeros(SI.MODEL_DIM, dtype=np.float32)
        if "概念乙" in t or "语义近邻" in t:
            v[0] = 1.0
        if "lex_target_tok" in t:
            v[1] = 0.2
        v[767] = 0.01
        out.append(v)
    return out


def test_build_index_schema_derived_and_idempotent(tmp_path):
    kb = _kb(tmp_path)
    idx = tmp_path / "product_semantic"
    r1 = SI.build_index(kb_root=kb, out_dir=idx, embedder=_doc_embed)
    meta1, vec1, rows1 = SI.load_index(idx)
    assert meta1["schema"] == SI.INDEX_SCHEMA
    assert meta1["model_name"] == SI.MODEL_NAME
    assert meta1["dim"] == 768
    assert meta1["derived"] is True and meta1["is_knowledge_artifact"] is False
    assert meta1["item_count"] == 2 and vec1.shape == (2, 768)
    assert np.isfinite(vec1).all()
    norms = np.linalg.norm(vec1, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)
    assert sorted(p.name for p in idx.iterdir()) == [
        "ids.json", "index_meta.json", "vectors.npy"]
    assert not (idx / "lancedb").exists()
    # 重建幂等：同来源+同嵌入器 → 同 content_digest/同文件字节，无重复残留
    vec_bytes_1 = (idx / "vectors.npy").read_bytes()
    ids_bytes_1 = (idx / "ids.json").read_bytes()
    r2 = SI.build_index(kb_root=kb, out_dir=idx, embedder=_doc_embed)
    meta2, vec2, rows2 = SI.load_index(idx)
    assert r2["content_digest"] == r1["content_digest"]
    assert meta2["content_digest"] == meta1["content_digest"]
    assert (idx / "vectors.npy").read_bytes() == vec_bytes_1
    assert (idx / "ids.json").read_bytes() == ids_bytes_1
    assert rows2 == rows1 and vec2.shape == vec1.shape
    assert sorted(p.name for p in idx.iterdir()) == [
        "ids.json", "index_meta.json", "vectors.npy"]


def test_retrieval_semantic_hybrid_r4_and_three_states(tmp_path):
    kb = _kb(tmp_path)
    idx_dir = tmp_path / "product_semantic"
    SI.build_index(kb_root=kb, out_dir=idx_dir, embedder=_doc_embed)
    log = tmp_path / "retrieval.jsonl"
    # 1) 语义可用：稠密 top-8 ⊕ 词法 top-8，RRF k=60；dense 命中 sem，词法命中 lex
    ridx = RetrievalIndex(kb, semantic_index_dir=idx_dir,
                          semantic_embedder=_query_embed)
    r = ridx.search("lex_target_tok 概念乙", top_k=5, log_path=log)
    assert r["mode"] == "semantic_hybrid_r4"
    assert r["semantic_status"] == "ok" and r["fallback_reason"] is None
    assert r["status"] == "ok"
    rels = [h["relpath"] for h in r["hits"]]
    assert "knowledge/sem.md" in rels and "knowledge/lex.md" in rels
    fus = r["fusion"]
    assert fus["method"] == "r4_rrf" and fus["rrf_k"] == 60
    assert fus["dense_top"] == 8 and fus["lexical_top"] == 8
    assert fus["dense_ids"][0] == "knowledge:knowledge/sem.md"
    assert fus["lexical_ids"][0] == "knowledge:knowledge/lex.md"
    for h in r["hits"]:
        assert h["match_reason"] == "r4_rrf"
        assert "dense_rank" in h and "lexical_rank" in h
        assert h["locator"].startswith(h["relpath"] + ":")
        assert len(h["sha256"]) == 64
    # 2) 语义不可用（索引缺失）：显式 lexical_fallback
    rmiss = RetrievalIndex(kb, semantic_index_dir=tmp_path / "missing_idx")
    rm = rmiss.search("lex_target_tok", top_k=5, log_path=log)
    assert rm["mode"] == "lexical_fallback"
    assert rm["semantic_status"] == "unavailable"
    assert "semantic index missing" in (rm["fallback_reason"] or "")
    assert rm["hits"] and rm["hits"][0]["relpath"] == "knowledge/lex.md"
    # 3) 语义不可用（索引陈旧）：来源变化后不静默用旧索引
    (kb / "knowledge" / "lex.md").write_text(
        "# 精确词\n\nlex_target_tok 内容已改（sha 变化）。\n", encoding="utf-8")
    rstale = RetrievalIndex(kb, semantic_index_dir=idx_dir,
                            semantic_embedder=_query_embed)
    rs = rstale.search("lex_target_tok", top_k=5, log_path=log)
    assert rs["mode"] == "lexical_fallback"
    assert rs["semantic_status"] == "unavailable"
    assert "stale" in (rs["fallback_reason"] or "")
    assert rs["hits"] and rs["hits"][0]["relpath"] == "knowledge/lex.md"
    # 4) 库不可达与零命中/降级分开
    bad = RetrievalIndex(tmp_path / "none_kb", semantic_index_dir=idx_dir)
    ru = bad.search("anything", log_path=log)
    assert ru["status"] == "index_unreachable"
    assert ru["no_match_branch"] == "index_unreachable"
    # 五要素日志仍落盘且含模式
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 4
    assert {x["mode"] for x in rows} >= {"semantic_hybrid_r4",
                                         "lexical_fallback"}
    assert rows[0]["hits"][0]["match_reason"] == "r4_rrf"


def test_rrf_r4_matches_phase25_r4_construction():
    from orchestrator.direction.lexical_index import rrf_fuse
    dense = ["a", "b", "c", "d"]
    lex = ["c", "a", "e", "b"]
    ours = SI.rrf_fuse_r4(dense, lex, top_k=8, k=60)
    theirs = rrf_fuse(dense, [(100.0 - i, rid) for i, rid in
                              enumerate(lex)], top_k=8, k=60)
    assert ours == theirs
    assert [rid for _s, rid in ours][:2] == ["a", "c"]


def test_missing_mpnet_cache_refuses_without_download(tmp_path):
    empty_cache = tmp_path / "no_cache"
    from orchestrator.product.retrieval import SemanticUnavailable
    with pytest.raises(SemanticUnavailable) as ei:
        SI.assert_mpnet_cache(empty_cache)
    assert "mpnet cache missing" in str(ei.value)
    kb = _kb(tmp_path)
    idx = tmp_path / "idx"
    with pytest.raises(SemanticUnavailable):
        SI.build_index(kb_root=kb, out_dir=idx, cache_dir=empty_cache)
    assert not (idx / "index_meta.json").exists()


def test_build_refuses_protected_output_paths(tmp_path):
    kb = _kb(tmp_path)
    for bad in (Path("/mnt/artifacts/embodied-kb/data/product/semantic_probe"),
                Path("/home/vipuser/sim-praxis/semantic_probe"),
                Path("/mnt/artifacts/embodied-kb/data/lancedb/product_semantic")):
        with pytest.raises(ProductError) as ei:
            SI.build_index(kb_root=kb, out_dir=bad, embedder=_doc_embed)
        assert ei.value.code == "SEMANTIC_INDEX_WRITE_FORBIDDEN"
        assert not bad.exists()
