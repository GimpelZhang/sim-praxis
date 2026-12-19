"""T2.2/AC08：持久队列、状态机、任务根、租约/恢复/暂停/取消/幂等副作用。"""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.task_store import TaskStore


def _mk(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "product")


def _new_task(store: TaskStore, key: str = "k1", *, now: int = 1000):
    return store.create_task(
        submission_key=key, statement="toy statement", track=2,
        question_no=1, toolchain=None, title="t1", budget={"max_sessions": 6},
        question_snapshot={"number": 1, "text": "toy"},
        now_ms=now)


def test_create_idempotent_and_task_root_modes(tmp_path):
    store = _mk(tmp_path)
    t1, created = _new_task(store)
    assert created and t1["task_id"].startswith("pt-")
    assert "toy" not in t1["task_id"]  # ID 由宿主生成，不拼用户原话
    t2, created2 = _new_task(store)
    assert created2 is False and t2["task_id"] == t1["task_id"]
    td = store.task_dir(t1["task_id"])
    assert stat.S_IMODE(td.stat().st_mode) == 0o700
    for area in ("work", "state", "evidence", "result", "review"):
        d = td / area
        assert d.is_dir() and stat.S_IMODE(d.stat().st_mode) == 0o700
    sub = td / "state" / "submission.json"
    assert sub.is_file() and stat.S_IMODE(sub.stat().st_mode) == 0o600


def test_path_guard_rejects_escape_and_symlink(tmp_path):
    store = _mk(tmp_path)
    task, _ = _new_task(store)
    tid = task["task_id"]
    for bad in ("../x", "/etc/passwd", "a/../../b"):
        with pytest.raises(ProductError) as ei:
            store.task_path(tid, "work", bad)
        assert ei.value.code == "PATH_ESCAPE"
    # 符号链接逃逸
    outside = tmp_path / "outside"
    outside.mkdir()
    link = store.task_dir(tid) / "work" / "link"
    link.symlink_to(outside)
    with pytest.raises(ProductError) as ei2:
        store.task_path(tid, "work", "link/file")
    assert ei2.value.code == "PATH_SYMLINK_ESCAPE"
    with pytest.raises(ProductError):
        store.task_dir("../../etc")


def test_state_machine_flow_and_invalid_transitions(tmp_path):
    store = _mk(tmp_path)
    task, _ = _new_task(store)
    tid = task["task_id"]
    assert task["state"] == "awaiting_confirmation"
    with pytest.raises(ProductError) as ei:
        store.queue_task(tid)  # 未确认/未授权直接排队非法
    assert ei.value.code == "BAD_TRANSITION"
    store.confirm_task(tid)
    assert store.get_task(tid)["state"] == "awaiting_authorization"
    store.queue_task(tid)
    assert store.get_task(tid)["state"] == "queued"
    leased = store.acquire_lease(tid, "w1", 60, now_ms=1000)
    assert leased["state"] == "running"
    store.start_verifying(tid)
    done = store.finalize_task(tid, "success")
    assert done["state"] == "delivered" and done["result_status"] == "success"
    with pytest.raises(ProductError) as ei2:
        store.finalize_task(tid, "success")
    assert ei2.value.code == "ALREADY_DELIVERED"


def test_lease_exclusive_heartbeat_and_recovery(tmp_path):
    store = _mk(tmp_path)
    task, _ = _new_task(store)
    tid = task["task_id"]
    store.confirm_task(tid)
    store.queue_task(tid)
    a = store.acquire_lease(tid, "workerA", 10, now_ms=1000)
    assert a is not None and a["lease_owner"] == "workerA"
    assert store.acquire_lease(tid, "workerB", 10, now_ms=1001) is None
    assert store.heartbeat_lease(tid, "workerA", 10, now_ms=2000) is True
    # 未到期不恢复
    assert store.recover_expired_leases(now_ms=9000) == []
    # 到期恢复（崩溃/无心跳）→ 回 queued
    assert store.recover_expired_leases(now_ms=12001) == [tid]
    t = store.get_task(tid)
    assert t["state"] == "queued" and t["lease_owner"] is None
    b = store.acquire_lease(tid, "workerB", 10, now_ms=13000)
    assert b is not None and b["lease_owner"] == "workerB"


def test_checkpoint_only_complete_step_and_effect_no_replay(tmp_path):
    store = _mk(tmp_path)
    task, _ = _new_task(store)
    tid = task["task_id"]
    assert store.write_checkpoint(tid, "step1", {"a": 1}) is True
    assert store.write_checkpoint(tid, "step1", {"a": 1}) is False
    with pytest.raises(ProductError) as ei:
        store.write_checkpoint(tid, "step1", {"a": 2})
    assert ei.value.code == "CHECKPOINT_CONFLICT"
    assert set(store.checkpoints(tid)) == {"step1"}
    # 副作用幂等键：首次 True，重放 False（恢复时不重放已确认副作用）
    assert store.claim_effect(tid, "notify:card1") is True
    assert store.claim_effect(tid, "notify:card1") is False
    assert store.effects(tid) == ["notify:card1"]
    # 崩溃恢复后跳过已完成步骤/副作用
    assert store.write_checkpoint(tid, "step2", {"b": 2}) is True
    cp = store.checkpoints(tid)
    assert cp["step2"] == {"b": 2}
    assert store.claim_effect(tid, "notify:card1") is False


def test_cancel_keeps_evidence_and_isolates_other_tasks(tmp_path):
    store = _mk(tmp_path)
    t1, _ = _new_task(store, "k1")
    t2, _ = _new_task(store, "k2")
    tid1, tid2 = t1["task_id"], t2["task_id"]
    store.write_task_file(tid1, "evidence", "e1.txt", "evidence-keep")
    store.write_task_file(tid2, "evidence", "e2.txt", "other")
    store.confirm_task(tid1)
    out = store.cancel_task(tid1, "user request")
    assert out["state"] == "cancelled"
    assert out["result_status"] == "user_cancelled"
    assert store.task_path(tid1, "evidence", "e1.txt").read_text() == "evidence-keep"
    assert store.task_path(tid2, "evidence", "e2.txt").read_text() == "other"
    assert store.get_task(tid2)["state"] == "awaiting_confirmation"
    assert store.acquire_lease(tid1, "w", 10, now_ms=1) is None


def test_pause_resume_idempotent_and_lease(tmp_path):
    store = _mk(tmp_path)
    task, _ = _new_task(store)
    tid = task["task_id"]
    store.confirm_task(tid)
    store.queue_task(tid)
    store.pause_task(tid)
    assert store.acquire_lease(tid, "w", 10, now_ms=1000) is None
    r1 = store.resume_task(tid)
    assert r1["paused"] == 0 and r1["state"] == "queued"
    # 两次并发恢复幂等：不重复排队/不产生第二执行者
    r2 = store.resume_task(tid)
    assert r2["state"] == "queued"
    acquired = [store.acquire_lease(tid, f"w{i}", 10, now_ms=2000)
                for i in range(3)]
    assert sum(1 for x in acquired if x is not None) == 1
