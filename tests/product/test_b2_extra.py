"""B2 补充覆盖：会话适配/崩溃恢复/预算终态/权限错误/旧库不打开+离线指纹。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from orchestrator.product.budget import BudgetExceeded, BudgetGuard
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload)
from orchestrator.product.isolation import IsolationPlan, validate_isolation
from orchestrator.product.session_adapter import ProductSessionRunner
from orchestrator.product.task_store import TaskStore
from orchestrator.product.toy_pipeline import ToyHandler, run_toy_e2e
from orchestrator.product.worker import Worker
from orchestrator.product.writer import WriterSandbox

KB = Path("/home/vipuser/embodied-ai-sim-knowledge-base")
BANK1 = Path("/home/vipuser/文档/track_1_samples.txt")
BANK2 = Path("/home/vipuser/文档/track_2_samples.txt")


def _cfg(tmp_path, **kw):
    return ProductConfig(root=tmp_path / "product", track1_bank=BANK1,
                         track2_bank=BANK2, **kw)


def _approved_task(cfg, *, statement="track_2 题号 24"):
    store = TaskStore(cfg.root)
    task, _ = store.create_task(
        submission_key="k", statement=statement, track=2, question_no=24,
        toolchain=None, title="q24", bank_sha256="b" * 64,
        question_snapshot={"number": 24}, budget=cfg.budget_dict)
    tid = task["task_id"]
    store.confirm_task(tid)
    req = create_gate1_request(store, tid, checklist=["c1"],
                               environment={"mode": "offline"},
                               external_contact_scope=["none"], media_scope=[])
    r = apply_decision(store, tid, fixture_payload(
        task_id=tid, bound_digest=req.bound_digest,
        expires_at_ms=10**15, approver_id=cfg.human_approver_id),
        config=cfg, now_ms=1000)
    assert r.ok
    return store, tid


def test_session_adapter_reuses_parse_stream_and_isolated_launch():
    stream = (json.dumps({"type": "result", "result": "done",
                          "usage": {"input_tokens": 10,
                                    "output_tokens": 5}}) + "\n")
    text, usage = ProductSessionRunner.parse_stream(stream)
    assert text == "done" and usage["input_tokens"] == 10
    argv = ProductSessionRunner.container_launch_spec(
        workspace="/tmp/ws", image="img", materials_dir="/tmp/mat")
    joined = " ".join(argv)
    assert "--network none" in joined
    assert ":/work:rw" in joined and ":/materials:ro" in joined
    assert "/home/vipuser/sim-praxis" not in joined
    assert "docker rm -f" not in joined
    ProductSessionRunner.assert_no_legacy_assumptions(argv)
    with pytest.raises(ProductError) as ei:
        ProductSessionRunner.assert_no_legacy_assumptions(
            ["docker", "run", "--network", "host", "img"])
    assert ei.value.code == "LEGACY_CONTAINER_ASSUMPTION"
    runner = ProductSessionRunner()
    rec = runner.run_mock(touchpoint="plan", request={"x": 1},
                          responder=lambda tp, req: {"ok": True})
    assert rec.ok and rec.touchpoint == "plan"
    rec2 = runner.run_mock(touchpoint="execute", request={},
                           stream_json=stream)
    assert rec2.text == "done" and rec2.usage["output_tokens"] == 5
    with pytest.raises(ProductError):
        runner.run_mock(touchpoint="bad", request={},
                        responder=lambda *a: {})


def test_worker_crash_then_recover_no_replayed_side_effects(tmp_path):
    cfg = _cfg(tmp_path)
    store, tid = _approved_task(cfg)
    effects_seen: list[str] = []

    def crash_handler(task, ctx):
        st = ctx.store
        assert st.write_checkpoint(tid, "step1", {"v": 1}) in (True, False)
        if st.claim_effect(tid, "side_effect:once"):
            effects_seen.append("fired")
        raise RuntimeError("simulated worker crash")

    w1 = Worker(cfg, crash_handler, owner="w-crash", lease_ttl_s=1)
    r1 = w1.run_once()
    assert r1["started"] == 1
    assert "error" in r1["results"][0]
    # 崩溃后被 requeue，可再起新 worker；已完成步骤与副作用不重放
    store2 = TaskStore(cfg.root)
    store2.recover_expired_leases(now_ms=10**18)
    seen2: list[str] = []

    def resume_handler(task, ctx):
        st = ctx.store
        cp = st.checkpoints(tid)
        assert cp["step1"] == {"v": 1}
        if st.claim_effect(tid, "side_effect:once"):
            seen2.append("fired")
        st.write_checkpoint(tid, "step2", {"done": True})
        st.start_verifying(tid)
        st.finalize_task(tid, "success")
        return {"resumed": True}

    w2 = Worker(cfg, resume_handler, owner="w-resume")
    r2 = w2.run_once()
    assert r2["started"] == 1
    assert effects_seen == ["fired"] and seen2 == []
    assert store2.get_task(tid)["state"] == "delivered"


def test_budget_exceeded_leaves_verifiable_terminal(tmp_path):
    cfg = _cfg(tmp_path, min_free_bytes=10**18)
    store, tid = _approved_task(cfg)
    worker = Worker(cfg, ToyHandler(cfg, kb_root=KB), owner="w-budget")
    res = worker.run_once()
    assert res["started"] == 1
    t = store.get_task(tid)
    assert t["state"] == "delivered"
    assert t["result_status"] == "resource_exhausted"
    result = store.read_result(tid)
    assert result["result_status"] == "resource_exhausted"
    assert result["budget"]["free_bytes"] < 10**18
    assert result["code"] == "DISK_LOW"


def test_writer_permission_error_keeps_old_version(tmp_path):
    w = WriterSandbox(tmp_path / "store", kb_source=KB)
    c1 = {"id": "c1", "title": "甲", "problem": "alpha_term x",
          "approach": "a", "applicable_conditions": "s", "failed_attempts": "n",
          "limitations": "s", "content": "# 甲\n\nalpha_term x\n",
          "candidate_version_digest": "d" + "1" * 63}
    ap1 = {"schema": "simpraxis.product.kb_approval.v1",
           "kb_state": "已签收，待入库",
           "candidate_digest": c1["candidate_version_digest"],
           "target_scope": "private_kb", "approver_id": "human:owner",
           "decision_id": "cb1"}
    w.deliver(c1, ap1)
    c2 = dict(c1, id="c2", title="乙", content="# 乙\n\nbeta_term y\n",
              candidate_version_digest="d" + "2" * 63)
    c2["problem"] = "beta_term y"
    ap2 = dict(ap1, candidate_digest=c2["candidate_version_digest"],
               decision_id="cb2")
    w.staging_dir.chmod(0o500)
    try:
        with pytest.raises(ProductError) as ei:
            w.deliver(c2, ap2)
        assert ei.value.code == "WRITE_FAILED"
    finally:
        w.staging_dir.chmod(0o700)
    # 旧版本仍完整可读，无半成品版本
    assert w.current()["version"] == 1
    assert w.lookup("alpha_term")["hits"][0]["source_id"] == "signed:c1"
    w.deliver(c2, ap2)
    assert w.current()["version"] == 2


def test_old_library_fingerprint_unchanged_and_no_lancedb_opened(tmp_path,
                                                                 monkeypatch):
    import lancedb

    def _deny(*a, **kw):
        raise AssertionError("产品路径不得打开旧 lancedb")

    monkeypatch.setattr(lancedb, "connect", _deny)
    snap_dir = Path("/home/vipuser/sim-praxis/scripts/phase25/snapshots")
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(snap_dir.glob("*.json"))}
    cfg = _cfg(tmp_path)
    out = run_toy_e2e(cfg, tmp_path / "sb", kb_root=KB)
    assert out["final_state"] == "delivered"
    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(snap_dir.glob("*.json"))}
    assert before == after and len(before) == 8


def test_private_experience_authorizations_are_separate(tmp_path):
    mat = tmp_path / "m.txt"
    mat.write_text("x", encoding="utf-8")
    from orchestrator.product.isolation import Material
    plan = IsolationPlan(
        workspace=tmp_path / "ws",
        materials=[Material(str(mat), "m.txt",
                            hashlib.sha256(b"x").hexdigest())])
    assert plan.private_experience_to_model_authorized is False
    assert plan.private_experience_local_store_authorized is False
    plan.private_experience_to_model_authorized = True
    assert plan.private_experience_local_store_authorized is False
    validate_isolation(plan)
