"""T2.1/AC06：题库配置解析、题号/缺号/重号/歧义、样例与私有题库不混用、幂等。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from orchestrator.product.config import ProductConfig, SAMPLE_BANKS
from orchestrator.product.errors import ProductError
from orchestrator.product.question_bank import (
    parse_bank, parse_request, submission_key)
from orchestrator.product.task_store import TaskStore

BANK1 = Path("/home/vipuser/文档/track_1_samples.txt")
BANK2 = Path("/home/vipuser/文档/track_2_samples.txt")


def _cfg(tmp_path: Path, **kw) -> ProductConfig:
    return ProductConfig(root=tmp_path / "product", track1_bank=BANK1,
                         track2_bank=BANK2, **kw)


def test_parse_private_banks_and_fields(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.validate()
    b1 = parse_bank(BANK1, 1)
    b2 = parse_bank(BANK2, 2)
    assert len(b1.questions) == 6
    assert [q.title.lower() for q in b1.questions][:2] == ["maniskill", "mujoco"]
    assert len(b2.questions) == 35
    assert b2.questions[23].number == 24
    assert b2.missing_numbers == []
    assert len(b2.sha256) == 64 and b2.version == b2.sha256[:12]


def test_sample_bank_mode_and_mixing_rejected(tmp_path):
    sample_cfg = ProductConfig(root=tmp_path / "p", bank_mode="sample")
    sample_cfg.validate()
    assert sample_cfg.bank_path(1) == SAMPLE_BANKS[1]
    assert sample_cfg.bank_path(2) == SAMPLE_BANKS[2]
    # 私有模式指向样例文件 → 拒（样例与私有题库不混用）
    bad = ProductConfig(root=tmp_path / "p", bank_mode="private",
                        track1_bank=SAMPLE_BANKS[1], track2_bank=BANK2)
    with pytest.raises(ProductError) as ei:
        bad.validate()
    assert ei.value.code == "SAMPLE_BANK_IN_PRIVATE_MODE"
    # 未显式配置题库 → 拒
    with pytest.raises(ProductError) as ei2:
        parse_request("track_2 题号 1", ProductConfig(root=tmp_path / "p"))
    assert ei2.value.code == "BANK_NOT_CONFIGURED"


def test_track2_number_and_snapshot(tmp_path):
    cfg = _cfg(tmp_path)
    d = parse_request("请用纸浅回答 track_2 题号 24", cfg)
    assert d.status == "ok" and d.track == 2 and d.question_no == 24
    assert "扭矩" in d.statement
    assert d.bank_sha256 == parse_bank(BANK2, 2).sha256
    assert d.question_snapshot["number"] == 24
    d2 = parse_request("track_2 Q24", cfg)
    assert d2.question_no == 24
    d3 = parse_request("第 33 题 track_2", cfg)
    assert d3.question_no == 33
    d4 = parse_request("track_2 题号 35", cfg)
    assert d4.question_no == 35


def test_track2_free_text_accepted(tmp_path):
    cfg = _cfg(tmp_path)
    d = parse_request("用纸浅回答：滑台制动晚到 20 毫秒，会多滑多少？", cfg)
    assert d.status == "ok" and d.track == 2 and d.question_no is None
    assert "滑台制动" in d.statement


def test_missing_and_duplicate_and_ambiguous(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(ProductError) as ei:
        parse_request("track_2 题号 99", cfg)
    assert ei.value.code == "MISSING_QUESTION"
    # 重号题库
    dup = tmp_path / "dup.txt"
    dup.write_text("Track 2: questions\n1. 甲\n1. 乙\n2. 丙\n",
                   encoding="utf-8")
    with pytest.raises(ProductError) as ei2:
        parse_bank(dup, 2)
    assert ei2.value.code == "DUPLICATE_QUESTION"
    # 缺号题库：缺 2，但可查 1/3 且缺号表可解释
    gap = tmp_path / "gap.txt"
    gap.write_text("Track 2: questions\n1. 甲\n3. 丙\n", encoding="utf-8")
    pb = parse_bank(gap, 2)
    assert pb.missing_numbers == [2]
    cfg_gap = ProductConfig(root=tmp_path / "pg", track1_bank=BANK1,
                            track2_bank=gap)
    with pytest.raises(ProductError) as ei3:
        parse_request("track_2 题号 2", cfg_gap)
    assert ei3.value.code == "MISSING_QUESTION" and "缺号" in ei3.value.detail
    # 歧义：多个题号
    amb = parse_request("track_2 题号 1 和 2", cfg)
    assert amb.status == "needs_clarification"
    # 歧义：同时标两个轨道
    both = parse_request("track_1 mujoco 和 track_2 题号 1", cfg)
    assert both.status == "needs_clarification"


def test_track1_needs_goal_and_toolchain_ambiguity(tmp_path):
    cfg = _cfg(tmp_path)
    only_tool = parse_request("用纸浅跑 ManiSkill", cfg)
    assert only_tool.status == "needs_clarification"
    assert any("功能目标" in x for x in only_tool.clarifications)
    ok = parse_request(
        "使用纸浅，帮我做一个根据位置反馈自动刹停的 MuJoCo 滑台 demo", cfg)
    assert ok.status == "ok" and ok.track == 1
    assert ok.toolchain.lower() == "mujoco" and ok.question_no == 2
    multi = parse_request("帮我做一个 MuJoCo 和 Gazebo 对照 demo", cfg)
    assert multi.status == "needs_clarification"
    noname = parse_request("使用纸浅帮我做一个滑台 demo", cfg)
    assert noname.status == "needs_clarification"


def test_bank_change_and_restore_explained(tmp_path):
    bank = tmp_path / "bank.txt"
    shutil.copyfile(BANK2, bank)
    cfg = ProductConfig(root=tmp_path / "product", track1_bank=BANK1,
                        track2_bank=bank)
    store = TaskStore(cfg.root)
    d1 = parse_request("track_2 题号 1", cfg)
    k1 = submission_key(d1, mode="private")
    t1, created = store.create_task(
        submission_key=k1, statement=d1.statement, track=d1.track,
        question_no=d1.question_no, toolchain=d1.toolchain, title=d1.title,
        bank_path=d1.bank_path, bank_sha256=d1.bank_sha256,
        bank_version=d1.bank_version, question_snapshot=d1.question_snapshot)
    assert created
    # 重试同一提交 → 同一任务
    t1b, created_b = store.create_task(
        submission_key=k1, statement=d1.statement, track=d1.track,
        question_no=d1.question_no, toolchain=d1.toolchain, title=d1.title,
        bank_path=d1.bank_path, bank_sha256=d1.bank_sha256,
        bank_version=d1.bank_version, question_snapshot=d1.question_snapshot)
    assert t1b["task_id"] == t1["task_id"] and created_b is False
    # 题库变动（改一题文本）→ 摘要变化 → 新任务 + bank_changed 事件
    bank.write_text(bank.read_text(encoding="utf-8").replace(
        "人形机器人", "人形双足机器人", 1), encoding="utf-8")
    d2 = parse_request("track_2 题号 1", cfg)
    assert d2.bank_sha256 != d1.bank_sha256
    t2, _ = store.create_task(
        submission_key=submission_key(d2, mode="private"),
        statement=d2.statement, track=d2.track, question_no=d2.question_no,
        toolchain=d2.toolchain, title=d2.title, bank_path=d2.bank_path,
        bank_sha256=d2.bank_sha256, bank_version=d2.bank_version,
        question_snapshot=d2.question_snapshot)
    kinds = [e["kind"] for e in store.events(t2["task_id"])]
    assert "bank_changed" in kinds
    # 恢复原题库 → 回到原提交键（幂等得到首任务）+ bank_restored 解释
    shutil.copyfile(BANK2, bank)
    d3 = parse_request("track_2 题号 1", cfg)
    assert d3.bank_sha256 == d1.bank_sha256
    t3, created3 = store.create_task(
        submission_key=submission_key(d3, mode="private"),
        statement=d3.statement, track=d3.track, question_no=d3.question_no,
        toolchain=d3.toolchain, title=d3.title, bank_path=d3.bank_path,
        bank_sha256=d3.bank_sha256, bank_version=d3.bank_version,
        question_snapshot=d3.question_snapshot)
    assert t3["task_id"] == t1["task_id"] and created3 is False
    assert "bank_restored" in [e["kind"] for e in store.events(t3["task_id"])]
