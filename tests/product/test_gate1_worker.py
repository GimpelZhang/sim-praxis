"""T2.4/AC07 + T2.2：Gate1 授权绑定、普通聊天不能代批、未批启动数=0。"""
from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.product.config import ProductConfig
from orchestrator.product.gate1 import (
    apply_decision, can_start, create_gate1_request, fixture_payload)
from orchestrator.product.task_store import TaskStore
from orchestrator.product.worker import Worker

BANK1 = Path("/home/vipuser/文档/track_1_samples.txt")
BANK2 = Path("/home/vipuser/文档/track_2_samples.txt")


def _setup(tmp_path):
    cfg = ProductConfig(root=tmp_path / "product", track1_bank=BANK1,
                        track2_bank=BANK2, human_approver_id="human:owner")
    store = TaskStore(cfg.root)
    task, _ = store.create_task(
        submission_key="sub-1", statement="track_2 题号 24", track=2,
        question_no=24, toolchain=None, title="q24",
        bank_sha256="b" * 64, question_snapshot={"number": 24},
        budget=cfg.budget_dict)
    tid = task["task_id"]
    store.confirm_task(tid)
    req = create_gate1_request(
        store, tid, checklist=["answer covered", "evidence sha verified"],
        environment={"mode": "offline"}, external_contact_scope=["none"],
        media_scope=["report"])
    return cfg, store, tid, req


def _ok(store, tid, req, cfg, **kw):
    payload = fixture_payload(
        task_id=tid, bound_digest=req.bound_digest,
        expires_at_ms=kw.pop("expires_at_ms", 10**15),
        approver_id=cfg.human_approver_id,
        action=kw.pop("action", "approve"), **kw)
    return apply_decision(store, tid, payload, config=cfg, now_ms=1000)


def _handler_started(task, ctx):
    return {"ran": True}


def test_approve_binds_task_and_allows_start(tmp_path):
    cfg, store, tid, req = _setup(tmp_path)
    ok = _ok(store, tid, req, cfg)
    assert ok.ok and ok.code == "APPROVED"
    t = store.get_task(tid)
    assert t["state"] == "queued"
    allowed, reason = can_start(store, tid, config=cfg, now_ms=1001)
    assert allowed and reason == "ok"
    w = Worker(cfg, _handler_started, owner="w1")
    res = w.run_once()
    assert res["started"] == 1
    assert [e["kind"] for e in store.events(tid)].count("lease_acquired") == 1


def test_unapproved_zero_starts(tmp_path):
    cfg, store, tid, req = _setup(tmp_path)
    w = Worker(cfg, _handler_started, owner="w1")
    res = w.run_once()
    assert res["started"] == 0
    assert store.get_task(tid)["state"] == "awaiting_authorization"
    assert "lease_acquired" not in [e["kind"] for e in store.events(tid)]


def test_reject_expired_digest_changed_unknown_zero_starts(tmp_path):
    cfg, store, tid, req = _setup(tmp_path)
    cases = [
        ("approve", {"expires_at_ms": 999}, "APPROVAL_EXPIRED"),
        ("maybe", {}, "UNKNOWN_DECISION"),
        ("approve", {"approver_id": "human:someone_else"},
         "UNAUTHORIZED_APPROVER"),
        ("approve", {"bound_digest": "0" * 64}, "BINDING_DIGEST_MISMATCH"),
        ("approve", {"task_id": "pt-ffffffffffff"}, "TASK_MISMATCH"),
        ("approve", {"source": "chat"}, "NOT_HUMAN_CHANNEL"),
    ]
    for action, over, code in cases:
        payload = fixture_payload(
            task_id=tid, bound_digest=req.bound_digest,
            expires_at_ms=10000, approver_id=cfg.human_approver_id,
            action=action)
        payload.update(over)
        now = 2000
        r = apply_decision(store, tid, payload, config=cfg, now_ms=now)
        assert not r.ok and r.code == code
        assert store.get_task(tid)["state"] == "awaiting_authorization"
    # 普通聊天纯文本/非结构化不能代批
    r = apply_decision(store, tid, "批准", config=cfg, now_ms=2000)
    assert not r.ok and r.code == "BAD_PAYLOAD"
    # 合法打回 → 取消，零启动
    r = _ok(store, tid, req, cfg, action="reject")
    assert r.ok and r.code == "REJECTED"
    assert store.get_task(tid)["state"] == "cancelled"
    w = Worker(cfg, _handler_started, owner="w1")
    assert w.run_once()["started"] == 0


def test_target_digest_changed_invalidates_approval(tmp_path):
    cfg, store, tid, req = _setup(tmp_path)
    # 冻结后改动目标字段（预算/外联/清单任一）→ 当前绑定摘要改变
    store.update_fields(tid, external_contact_scope_json=["network:x"])
    r = _ok(store, tid, req, cfg)
    assert not r.ok and r.code == "BINDING_DIGEST_MISMATCH"
    assert store.get_task(tid)["state"] == "awaiting_authorization"
    # 即使批准早先合法落库，目标改变后也不能启动
    cfg2, store2, tid2, req2 = _setup(tmp_path / "b")
    assert _ok(store2, tid2, req2, cfg2).ok
    store2.update_fields(tid2, media_scope_json=["video"])
    allowed, reason = can_start(store2, tid2, config=cfg2, now_ms=1001)
    assert not allowed and reason == "binding_digest_changed"
    assert Worker(cfg2, _handler_started, owner="w").run_once()["started"] == 0
