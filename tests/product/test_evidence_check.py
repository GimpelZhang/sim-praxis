"""证据三态（已核/缺证/摘要不符）与正面结论降级测试。"""
from __future__ import annotations

import shutil

from orchestrator.product.evidence_check import (
    DOWNGRADED_LABEL, POSITIVE_LABEL, STATUS_MISMATCH, STATUS_MISSING,
    STATUS_VERIFIED, check_candidates, verdict_display, verify_summary)


def test_all_evidence_verified(sample):
    rep = verify_summary(sample["summary"], sample["root"])
    assert rep.ok and not rep.downgraded
    assert rep.verified_ids == ["ev-record", "ev-media"]
    assert rep.missing_ids == [] and rep.mismatch_ids == []
    disp = verdict_display(sample["summary"], rep)
    assert disp["downgraded"] is False
    assert disp["positive"] is True
    assert disp["label"] == POSITIVE_LABEL
    assert disp["allowed"] is True


def test_missing_media_is_missing_state(sample):
    (sample["root"] / "media" / "pic.png").unlink()
    rep = verify_summary(sample["summary"], sample["root"])
    by = rep.by_id()
    assert by["ev-media"].status == STATUS_MISSING
    assert by["ev-record"].status == STATUS_VERIFIED
    assert rep.missing_ids == ["ev-media"]
    assert not rep.ok and rep.downgraded


def test_corrupted_sha_is_mismatch_state(sample):
    p = sample["root"] / "evidence" / "record.json"
    p.write_text('{"ok": false}\n', encoding="utf-8")
    rep = verify_summary(sample["summary"], sample["root"])
    by = rep.by_id()
    assert by["ev-record"].status == STATUS_MISMATCH
    assert by["ev-media"].status == STATUS_VERIFIED
    assert rep.mismatch_ids == ["ev-record"]
    assert not rep.ok


def test_absolute_and_escape_paths_rejected(sample):
    s = sample["summary"]
    s.result.evidence[0].path = "/etc/passwd"
    s.result.evidence[1].path = "../outside.txt"
    rep = verify_summary(s, sample["root"])
    assert rep.ok is False
    assert rep.missing_ids == ["ev-record", "ev-media"]
    assert all(it.status == STATUS_MISSING for it in rep.items)


def test_downgraded_verdict_never_claims_verified(sample):
    (sample["root"] / "evidence" / "record.json").unlink()
    rep = verify_summary(sample["summary"], sample["root"])
    disp = verdict_display(sample["summary"], rep)
    assert disp["downgraded"] is True
    assert disp["positive"] is False
    assert disp["allowed"] is False
    assert disp["label"] == DOWNGRADED_LABEL
    assert "已验证" not in disp["label"]
    assert "缺证" in disp["notice"]
    assert "ev-record" in disp["notice"]


def test_mismatch_notice_reports_mismatch(sample):
    (sample["root"] / "media" / "pic.png").write_bytes(b"changed")
    rep = verify_summary(sample["summary"], sample["root"])
    disp = verdict_display(sample["summary"], rep)
    assert disp["downgraded"] is True
    assert "摘要不符" in disp["notice"]
    assert "ev-media" in disp["notice"]


def test_candidates_mark_missing_evidence_and_script(sample):
    rep = verify_summary(sample["summary"], sample["root"])
    ccs = check_candidates(sample["summary"], rep, sample["root"])
    assert ccs[0].status == STATUS_VERIFIED
    # 删候选引用的原始记录 → 该候选缺证
    (sample["root"] / "evidence" / "record.json").unlink()
    rep2 = verify_summary(sample["summary"], sample["root"])
    ccs2 = check_candidates(sample["summary"], rep2, sample["root"])
    assert ccs2[0].status == STATUS_MISSING
    assert "ev-record" in ccs2[0].detail
    # 恢复记录但改坏原文件内容 → 候选摘要不符
    (sample["root"] / "evidence" / "record.json").write_text(
        '{"ok": false}\n', encoding="utf-8")
    rep3 = verify_summary(sample["summary"], sample["root"])
    ccs3 = check_candidates(sample["summary"], rep3, sample["root"])
    assert ccs3[0].status == STATUS_MISMATCH


def test_candidate_script_missing_marks_candidate(sample, tmp_path):
    root2 = tmp_path / "copy"
    shutil.copytree(sample["root"], root2)
    (root2 / "evidence" / "glue.py").unlink()
    rep = verify_summary(sample["summary"], root2)
    assert rep.ok  # 证据/媒体本身都在
    ccs = check_candidates(sample["summary"], rep, root2)
    assert ccs[0].status == STATUS_MISSING
    assert any("script:" in d for d in [ccs[0].detail])
