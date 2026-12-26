"""D 批测试共用 fixture 帮助函数（revised in core/next-m1：原 revision/W3
用例已随能力退役移除，仅保留被 lifecycle/prepare 测试共用的构造器）。"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from orchestrator.product import contract_form as CF
from orchestrator.product.config import ProductConfig
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload)
from orchestrator.product.task_store import TaskStore

PLATFORMS = {
    "mujoco": {
        "image": "synthetic:1", "design_timeout_s": 600,
        "solve_timeout_s": 600, "gate1_timeout_s": 10,
        "signoff_timeout_s": 10}}


def _cfg(tmp_path: Path) -> ProductConfig:
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"
    b1.write_text("Track 1: tools\n1. mujoco\nmu\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"
    b2.write_text("Track 2: q\n1. q\n", encoding="utf-8")
    return ProductConfig(
        root=tmp_path / "prod", track1_bank=b1, track2_bank=b2,
        run_mode="production", human_approver_id="human:owner",
        external_contact_scope=["provider only"], max_sessions=6,
        max_repair_rounds=2, max_active_seconds=10800,
        min_free_bytes=1,
        extra={
            "data_root": str(tmp_path / "data"),
            "kb_root": str(tmp_path / "kb"),
            "data_product_root": str(tmp_path / "data" / "product"),
            "platforms": PLATFORMS,
            "executor": {"kind": "container", "image": "synthetic:1"},
            "execution_enabled": True,
            "lease_ttl_s": 60, "worker_poll_s": 0.05,
        })


def _approved_task(store: TaskStore, cfg: ProductConfig, text: str):
    task, _ = store.create_task(
        submission_key="k-" + hashlib.sha256(
            (text + str(time.time_ns())).encode()).hexdigest()[:12],
        statement=text, track=1, question_no=1, toolchain="mujoco",
        title="合成", question_snapshot=None, budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production", "acceptance_clauses": ["验收条款一：可复算的事实可测", "验收条款二：真实证据非自报", "验收条款三：可独立复跑"]},
        external_contact_scope=["provider only"], media_scope=["report"])
    tid = task["task_id"]
    store.confirm_task(tid)
    cf = CF.write_task_contract(store, cfg, tid)
    assert cf["status"] == "ok", cf
    contract = cf["contract"]
    task = store.get_task(tid)
    env = dict(contract["environment"])
    env["contract_sha256"] = task["environment"]["contract_sha256"]
    req = create_gate1_request(
        store, tid, checklist=contract["checklist"], environment=env,
        external_contact_scope=contract["external_contact_scope"],
        media_scope=contract["media_scope"])
    dec = apply_decision(
        store, tid,
        fixture_payload(task_id=tid, bound_digest=req.bound_digest,
                        expires_at_ms=10 ** 15,
                        approver_id=cfg.human_approver_id,
                        source="human_card", nonce="n-" + tid[:8]),
        config=cfg, now_ms=1000)
    assert dec.ok, dec.to_dict()
    return tid, contract


def _write_state(store: TaskStore, tid: str, sessions: list[dict],
                 active: float = 10.0):
    import json
    p = store.task_path(tid, "state", "live_service_state.json")
    p.write_text(json.dumps({
        "schema": "simpraxis.product.live_service_state.v1",
        "task_id": tid, "engine_version": "test", "sessions": sessions,
        "solve_attempts": 0, "repairs_used": 0, "active_seconds": active,
        "start_task_bytes": 0}, ensure_ascii=False, indent=2,
        sort_keys=True) + "\n", encoding="utf-8")
    p.chmod(0o600)


def _deliver_blocked(store: TaskStore, tid: str):
    lease = store.acquire_execution_slot(tid, "w", 60)
    assert lease is not None
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "blocked", "error_code": "DESIGN_INVALID",
           "active_seconds": 10.0, "finalized_utc": "2026-12-24T00:00:00Z"}
    store.fenced_publish(tid, "w", int(lease["lease_generation"]), doc,
                         "external_blocked", detail={"code": "DESIGN_INVALID"})
