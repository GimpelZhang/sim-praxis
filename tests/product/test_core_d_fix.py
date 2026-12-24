"""D 批修复 F1：平台解析 fail-closed 与 Gate1 平台来源显示（离线，无网络/容器）。"""
from __future__ import annotations

import json
from pathlib import Path

from orchestrator.product import contract_form as CF
from orchestrator.product import live_cards as LC
from orchestrator.product.config import ProductConfig
from orchestrator.product.task_store import TaskStore


def _cfg(tmp_path: Path, extra=None) -> ProductConfig:
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"; b1.write_text("Track 1\n1. mujoco\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"; b2.write_text("Track 2\n1. q\n", encoding="utf-8")
    return ProductConfig(
        root=tmp_path / "prod", track1_bank=b1, track2_bank=b2,
        run_mode="production", human_approver_id="human:owner",
        external_contact_scope=["provider only"], extra=dict(extra or {}))


def _task(store: TaskStore, cfg: ProductConfig, *, toolchain, track=1, track_num=1):
    task, _ = store.create_task(
        submission_key=f"fix1-{track}-{toolchain}-{track_num}",
        statement="合成平台测试", track=track, question_no=1,
        toolchain=toolchain, title="平台测试", question_snapshot=None,
        budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production"},
        external_contact_scope=["provider only"], media_scope=["report"])
    return task["task_id"]


PLATFORMS = {"mujoco": {"image": "synthetic/mujoco:1"}}


def test_f1_positive_explicit_toolchain_resolves_and_card_shows_source(tmp_path):
    cfg = _cfg(tmp_path, {"platforms": PLATFORMS})
    store = TaskStore(cfg.root)
    tid = _task(store, cfg, toolchain="mujoco")
    r = CF.build_contract(store.get_task(tid), cfg)
    assert r["status"] == "ok"
    env = r["contract"]["environment"]
    assert env["platform_resolution"] == {
        "key": "mujoco", "source": "toolchain", "toolchain": "mujoco"}
    assert env["image"] == "synthetic/mujoco:1"
    card = LC.build_gate1_card(
        task=store.get_task(tid), bound_digest="a" * 64,
        checklist=r["contract"]["checklist"], contract=r["contract"],
        cfg=cfg, expires_at_ms=1, callback_prefix="g")
    text = json.dumps(card, ensure_ascii=False)
    assert "实际平台/来源" in text and "mujoco" in text and "toolchain" in text


def test_f1_negative_missing_explicit_toolchain_blocks_without_default_fallback(
        tmp_path):
    cfg = _cfg(tmp_path, {
        "platforms": PLATFORMS,
        "default_research_platform": "mujoco",
    })
    store = TaskStore(cfg.root)
    tid = _task(store, cfg, toolchain="Gazebo")
    task = store.get_task(tid)
    r = CF.build_contract(task, cfg)
    assert r["status"] == "needs_clarification"
    assert r["status"] != "ok"
    assert any("Gazebo" in x for x in r["clarifications"])
    wr = CF.write_task_contract(store, cfg, tid)
    assert wr["status"] == "needs_clarification"
    assert not store.task_path(tid, "state", "contract.json").exists()
    assert "contract_sha256" not in (store.get_task(tid)["environment"] or {})
    assert "mujoco" not in json.dumps(r, ensure_ascii=False)


def test_f1_default_platform_only_for_empty_toolchain_and_requires_card_confirm(
        tmp_path):
    cfg = _cfg(tmp_path, {
        "platforms": {"research_box": {"image": "research:1"}},
        "default_research_platform": "research_box",
    })
    store = TaskStore(cfg.root)
    tid = _task(store, cfg, toolchain="", track=2, track_num=2)
    r = CF.build_contract(store.get_task(tid), cfg)
    assert r["status"] == "ok"
    env = r["contract"]["environment"]
    assert env["platform_resolution"] == {
        "key": "research_box", "source": "default_research_platform",
        "toolchain": ""}
    card = LC.build_gate1_card(
        task=store.get_task(tid), bound_digest="b" * 64,
        checklist=r["contract"]["checklist"], contract=r["contract"],
        cfg=cfg, expires_at_ms=1, callback_prefix="g")
    text = json.dumps(card, ensure_ascii=False)
    assert "实际平台/来源" in text and "research_box" in text
    assert "default_research_platform" in text
    assert "请确认平台选择后再批准" in text
