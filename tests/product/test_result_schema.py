"""结果包三对象 schema 与 result_digest 一致性测试。"""
from __future__ import annotations

import copy

import pytest

from orchestrator.product.result_schema import (
    Candidate, ResultSummary, canonical_json, compute_candidate_digest,
    compute_result_digest, dump_summary, finalize_digest, load_summary)


def test_finalize_digest_is_deterministic_and_roundtrips(sample, tmp_path):
    s = sample["summary"]
    d1 = finalize_digest(s)
    d2 = compute_result_digest(s.to_dict())
    assert d1 == d2 and len(d1) == 64
    p = tmp_path / "summary.json"
    dump_summary(s, p)
    loaded = load_summary(p)
    assert loaded.result_digest == d1
    assert loaded.task.task_id == "T0001"
    assert loaded.result.verdict["text"].startswith("SAMPLE_ESTABLISHED")
    assert len(loaded.candidates) == 1
    assert loaded.candidates[0].candidate_version_digest == \
        s.candidates[0].candidate_version_digest
    # 相同内容重复序列化逐字节一致
    assert canonical_json(loaded.to_dict()) == canonical_json(s.to_dict())


def test_tampered_summary_digest_mismatch_fails_closed(sample, tmp_path):
    s = sample["summary"]
    d = s.to_dict()
    tampered = copy.deepcopy(d)
    tampered["result"]["scope_statement"] = "被改过的结论"
    assert compute_result_digest(tampered) != d["result_digest"]
    # load_summary 读入被篡改文件必须抛
    import json
    p = tmp_path / "tampered.json"
    p.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError):
        load_summary(p)


def test_dump_summary_rejects_stale_digest(sample, tmp_path):
    s = sample["summary"]
    s.result.headline = "改了标题但没重算摘要"
    with pytest.raises(ValueError):
        dump_summary(s, tmp_path / "x.json")


def test_candidate_digest_tracks_body_only(sample):
    c = sample["summary"].candidates[0]
    d1 = compute_candidate_digest(c)
    assert c.candidate_version_digest == d1
    c2 = Candidate.from_dict(c.to_dict())
    assert compute_candidate_digest(c2) == d1
    c2.limitations = "改动限制字段"
    assert compute_candidate_digest(c2) != d1


def test_missing_required_fields_fail(sample):
    d = sample["summary"].to_dict()
    del d["task"]["task_id"]
    with pytest.raises(KeyError):
        ResultSummary.from_dict(d)
