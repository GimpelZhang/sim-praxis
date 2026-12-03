"""S2i 尾债准入四项单测（AC-02）：写盘守卫/生成器 sha 钉/batch_id 修根/blocked 余量。"""
from __future__ import annotations

import json

import pytest

from orchestrator.track import s2i_admission as G


def test_write_guard_first_write_anchors_then_blocks_flip(tmp_path):
    doc = tmp_path / "rules.json"
    anchor = tmp_path / "anchor.json"
    # 首次写：建立锚点并写 doc
    G.write_criteria_guarded(doc, {"threshold": 0.85, "tolerance": 0.05},
                             anchor_path=anchor, anchored_keys=("threshold", "tolerance"))
    assert doc.is_file() and anchor.is_file()
    assert json.loads(anchor.read_text())["values"] == {"threshold": 0.85, "tolerance": 0.05}
    # 同值再写：放行
    G.write_criteria_guarded(doc, {"threshold": 0.85, "tolerance": 0.05, "extra": 1},
                             anchor_path=anchor, anchored_keys=("threshold", "tolerance"))
    # 翻转判据：必拒，且 doc 不被改（保持上一次）
    before = doc.read_text()
    with pytest.raises(G.CriterionDriftError):
        G.write_criteria_guarded(doc, {"threshold": 0.86, "tolerance": 0.05},
                                 anchor_path=anchor, anchored_keys=("threshold", "tolerance"))
    assert doc.read_text() == before


def test_write_guard_requires_keys(tmp_path):
    with pytest.raises(ValueError):
        G.write_criteria_guarded(tmp_path / "d.json", {}, anchor_path=tmp_path / "a.json",
                                 anchored_keys=())


def _gen(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body)
    return p


def test_reference_stamp_roundtrip_and_tamper(tmp_path):
    gen = _gen(tmp_path, "gen.py", "print('ref generator v1')\n")
    doc = {"values": [1, 2, 3]}
    stamped = G.stamp_reference(doc, generator_path=gen, params={"n": 10, "seed": 7})
    assert "print" not in json.dumps(stamped)  # 只记 hash 与参数，不含正文
    # 验签通过
    G.verify_reference_stamp(stamped, generator_path=gen)
    # 生成器被改 → 拒
    gen.write_text("print('changed')\n")
    with pytest.raises(G.ReferenceStampError):
        G.verify_reference_stamp(stamped, generator_path=gen)


def test_reference_stamp_params_tamper(tmp_path):
    gen = _gen(tmp_path, "gen.py", "x=1\n")
    stamped = G.stamp_reference({"v": 1}, generator_path=gen, params={"n": 5})
    stamped["_reference_generator"]["params"]["n"] = 6  # 篡改参数但不动 sha
    with pytest.raises(G.ReferenceStampError):
        G.verify_reference_stamp(stamped, generator_path=gen)


def test_make_batch_id_valid_and_quote_rejected():
    assert G.make_batch_id("s2i-baseline", "E1") == "s2i-baseline-E1"
    # S2h 的 D'1 引号缺陷：构造处即拒，不流到批准件落盘
    with pytest.raises(ValueError):
        G.make_batch_id("s2i-baseline", "D'1")


def test_plan_blocked_margin():
    plan = G.plan_blocked_margin(40)
    assert plan.calls == 40 and plan.blocked_reserved == G.BLOCKED_ROWS_PER_ROUND == 13
    assert plan.total_rows == 53 and plan.approved_for() == 53
    assert plan.approved_for(reserve_blocked=False) == 40
    plan2 = G.plan_blocked_margin(10, rounds=2, blocked_per_round=5)
    assert plan2.total_rows == 20


def test_plan_blocked_margin_rejects_bad():
    with pytest.raises(ValueError):
        G.plan_blocked_margin(-1)
    with pytest.raises(ValueError):
        G.plan_blocked_margin(5, rounds=0)
