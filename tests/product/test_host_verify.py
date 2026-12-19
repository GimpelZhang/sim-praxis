"""T3.3/AC11：独立验收协议、宿主只读快照复跑、五类负控与负结果。"""
from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path

import pytest

from orchestrator.product.errors import ProductError
from orchestrator.product.host_verify import (
    AcceptanceItem, AcceptanceProtocol, verify_candidate)
from orchestrator.product.toy_task import host_toy_reference, toy_inputs


def _protocol(*, reviewed=True):
    p = AcceptanceProtocol(
        items=[AcceptanceItem("total", "平方和一致", "metric")],
        required_answers=["total"], revision="r1")
    if reviewed:
        p.independent_review(reviewer="reviewer-a", executor="executor-b")
        p.freeze()
    return p


def _tool(tmp_path: Path, *, wrong: bool = False) -> str:
    src = (
        "import argparse, json\n"
        "ap=argparse.ArgumentParser();ap.add_argument('--input-json',required=True)\n"
        "a=ap.parse_args();d=json.load(open(a.input_json))\n"
        "nums=d['nums']\n"
        + ("v=sum(nums)\n" if wrong else "v=sum(x*x for x in nums)\n")
        + "print(json.dumps({'total': v}))\n")
    p = tmp_path / "tool.py"
    p.write_text(src, encoding="utf-8")
    return str(p)


def _candidate(tmp_path: Path, **over):
    d = tmp_path / "deliverable.md"
    d.write_text("toy deliverable", encoding="utf-8")
    c = {
        "answers": {"total": "sum of squares"},
        "tool_path": _tool(tmp_path),
        "deliverables": {"deliverable.md": str(d)},
    }
    c.update(over)
    return c, d


def test_protocol_independent_review_and_freeze():
    p = AcceptanceProtocol([AcceptanceItem("a", "b")], ["q"])
    with pytest.raises(ProductError) as ei:
        p.independent_review(reviewer="same", executor="same")
    assert ei.value.code == "NOT_INDEPENDENT"
    with pytest.raises(ProductError) as ei2:
        p.freeze()
    assert ei2.value.code == "PROTOCOL_NOT_REVIEWED"


def test_unreviewed_protocol_gives_restricted_conclusion(tmp_path):
    cand, _ = _candidate(tmp_path)
    res = verify_candidate(
        cand, _protocol(reviewed=False),
        hidden_inputs=toy_inputs(7), host_runner=host_toy_reference,
        snapshot_dir=tmp_path / "snap")
    assert res.verdict == "restricted"
    assert res.result_status == "external_blocked"
    assert "PROTOCOL_NOT_FROZEN" in res.codes


def test_positive_host_rerun_and_readonly_snapshot(tmp_path):
    cand, d = _candidate(tmp_path)
    snap = tmp_path / "snap"
    res = verify_candidate(
        cand, _protocol(), hidden_inputs=toy_inputs(7),
        host_runner=host_toy_reference, snapshot_dir=snap)
    assert res.verdict == "success" and res.result_status == "success"
    assert res.details["host_rerun_executed"] is True
    assert stat.S_IMODE(snap.stat().st_mode) == 0o500
    assert stat.S_IMODE((snap / "deliverable.md").stat().st_mode) == 0o400


def test_hypothesis_refuted_is_valid_negative_result(tmp_path):
    cand, _ = _candidate(tmp_path)
    (tmp_path / "wrongdir").mkdir()
    cand["tool_path"] = _tool(tmp_path / "wrongdir", wrong=True)
    res = verify_candidate(
        cand, _protocol(), hidden_inputs=toy_inputs(7),
        host_runner=host_toy_reference, snapshot_dir=tmp_path / "snap")
    assert res.verdict == "negative"
    assert res.result_status == "negative"
    assert "HYPOTHESIS_REFUTED" in res.codes


def test_five_negative_controls_never_succeed(tmp_path):
    # 1 只有成功自报
    c1 = {"answers": {"total": "ok"}, "claimed_success": True,
          "deliverables": {}}
    r1 = verify_candidate(c1, _protocol(), hidden_inputs=toy_inputs(7),
                          host_runner=host_toy_reference,
                          snapshot_dir=tmp_path / "s1")
    assert r1.verdict != "success" and "SELF_REPORT_ONLY" in r1.codes
    # 2 只有漂亮视频
    clip = tmp_path / "pretty.mp4"
    clip.write_bytes(b"fake")
    c2 = {"answers": {"total": "ok"}, "media": [str(clip)],
          "deliverables": {"pretty.mp4": str(clip)}}
    r2 = verify_candidate(c2, _protocol(), hidden_inputs=toy_inputs(7),
                          host_runner=host_toy_reference,
                          snapshot_dir=tmp_path / "s2")
    assert r2.verdict != "success" and "VIDEO_ONLY" in r2.codes
    # 3 复制旧轨迹
    cand, _ = _candidate(tmp_path)
    cand["trajectory_sha256"] = "old" * 8
    r3 = verify_candidate(cand, _protocol(), hidden_inputs=toy_inputs(7),
                          host_runner=host_toy_reference,
                          snapshot_dir=tmp_path / "s3",
                          old_trajectory_digests=["old" * 8])
    assert r3.verdict != "success" and "COPIED_OLD_TRAJECTORY" in r3.codes
    # 4 调换输入
    cand2, _ = _candidate(tmp_path)
    cand2["input_digest"] = "f" * 64
    r4 = verify_candidate(cand2, _protocol(), hidden_inputs=toy_inputs(7),
                          host_runner=host_toy_reference,
                          snapshot_dir=tmp_path / "s4")
    assert r4.verdict != "success" and "INPUT_SWAP" in r4.codes
    # 5 缺宿主复跑（无 tool）
    cand3, _ = _candidate(tmp_path)
    cand3.pop("tool_path")
    r5 = verify_candidate(cand3, _protocol(), hidden_inputs=toy_inputs(7),
                          host_runner=host_toy_reference,
                          snapshot_dir=tmp_path / "s5")
    assert r5.verdict != "success" and "NO_HOST_RERUN" in r5.codes
    # 必答项未答
    cand4, _ = _candidate(tmp_path, answers={})
    r6 = verify_candidate(cand4, _protocol(), hidden_inputs=toy_inputs(7),
                          host_runner=host_toy_reference,
                          snapshot_dir=tmp_path / "s6")
    assert r6.verdict != "success"
    assert any(c.startswith("UNANSWERED") for c in r6.codes)
