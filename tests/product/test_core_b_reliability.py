"""Core B2：真机路径可靠性移交（单槽/接管/心跳/副作用台账/再查 KB/发布后签收）。"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

import pytest

from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product import live_session as LX
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.feishu_live import PRODUCT_MARKER, CallbackStore
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload)
from orchestrator.product.task_store import TaskStore
from orchestrator.product.writer_core import (
    ProductionWriterAdapter, candidate_summary_digest)

CONTRACT = {
    "title": "合成任务", "checklist": ["合成验收清单已冻结"],
    "environment": {"image": "synthetic:1",
                    "timeouts": {"design_timeout_s": 600,
                                 "solve_timeout_s": 600,
                                 "gate1_timeout_s": 10,
                                 "signoff_timeout_s": 10}},
    "external_contact_scope": ["provider only"],
    "media_scope": ["report"], "design_constraints": "仅依据用户目标",
    "acceptance_level": "L3", "signoff_required": True,
    "require_candidates": True, "delivery_format_version": 2}


def _cfg(tmp_path: Path, *, extra=None, max_repair_rounds=1) -> ProductConfig:
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"
    b1.write_text("Track 1: tools\n1. mujoco\nmu\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"
    b2.write_text("Track 2: q\n1. q\n", encoding="utf-8")
    base_extra = {
        "data_root": str(tmp_path / "data"),
        "kb_root": str(tmp_path / "kb"),
        "data_product_root": str(tmp_path / "data" / "product"),
        "platforms": {"mujoco": {
            "image": "synthetic:1",
            "design_timeout_s": 600, "solve_timeout_s": 600,
            "gate1_timeout_s": 10, "signoff_timeout_s": 10}},
    }
    base_extra.update(extra or {})
    return ProductConfig(
        root=tmp_path / "prod", track1_bank=b1, track2_bank=b2,
        run_mode="production", human_approver_id="human:owner",
        external_contact_scope=["provider only"], max_sessions=4,
        max_repair_rounds=max_repair_rounds, max_active_seconds=5400,
        min_free_bytes=1, extra=base_extra)


def _new_task(store: TaskStore, cfg: ProductConfig, text: str, *,
              approve: bool = True, track: int = 1,
              toolchain: str | None = "mujoco",
              media: list[str] | None = None):
    task, _ = store.create_task(
        submission_key="k-" + hashlib.sha256(
            (text + str(time.time_ns())).encode()).hexdigest()[:12],
        statement=text, track=track, question_no=1, toolchain=toolchain,
        title="合成", question_snapshot=None, budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production", "acceptance_clauses": ["验收条款一：可复算的事实可测", "验收条款二：真实证据非自报", "验收条款三：可独立复跑"]},
        external_contact_scope=["provider only"],
        media_scope=list(media or ["report"]))
    tid = task["task_id"]
    store.confirm_task(tid)
    _genv = dict(CONTRACT["environment"])
    _genv["acceptance_clauses"] = list(task["environment"].get(
        "acceptance_clauses") or [])
    req = create_gate1_request(
        store, tid, checklist=list(CONTRACT["checklist"]),
        environment=_genv,
        external_contact_scope=["provider only"],
        media_scope=list(media or ["report"]))
    if approve:
        res = apply_decision(
            store, tid,
            fixture_payload(task_id=tid, bound_digest=req.bound_digest,
                            expires_at_ms=10**15,
                            approver_id=cfg.human_approver_id,
                            source="human_card", nonce="n-" + tid[:8]),
            config=cfg, now_ms=1000)
        assert res.ok and res.code == "APPROVED", res.to_dict()
    return tid


def _service(cfg: ProductConfig, *, contract=None, owner=None, probe_fn=None):
    c = dict(contract or CONTRACT)
    env = dict(c.get("environment") or {})
    if "provisioning_envelope" not in env:
        from orchestrator.product.provisioning import (
            build_authorization_envelope)
        entry = ((cfg.extra or {}).get("platforms") or {}).get("mujoco") \
            or {"image": env.get("image") or "synthetic:1"}
        env["provisioning_envelope"] = build_authorization_envelope(cfg, entry)
        c["environment"] = env
    return LS.LiveProductionService(
        cfg, contract=c, owner=owner, probe_fn=probe_fn)


class _FakeGateway:
    def __init__(self, cstore: CallbackStore, cfg: ProductConfig):
        self.cstore = cstore
        self.cfg = cfg
        self.cards: list[dict] = []

    def send_product_card(self, card, *, card_key: str, card_kind: str,
                          task_id: str, card_version: int,
                          expires_at_ms: int, expected=None, recipient=None,
                          **kw):
        msg = "om-" + hashlib.sha256(card_key.encode()).hexdigest()[:10]
        self.cstore.register_card(
            card_key=card_key, card_kind=card_kind, task_id=task_id,
            card_version=card_version,
            recipient=recipient or self.cfg.human_approver_id,
            sent_at_ms=1, expires_at_ms=expires_at_ms,
            expected=dict(expected or {}), card=card, message_id=msg,
            open_chat_id="oc", schema_name="2.0")
        rec = {"card_key": card_key, "card_kind": card_kind,
               "task_id": task_id, "card_version": card_version,
               "message_id": msg, "expected": dict(expected or {})}
        self.cards.append(rec)
        return {"message_id": msg, "chat_id": "oc", "schema": "2.0"}

    def upload_image_file(self, path):
        return "img-key"

    def send_video_native(self, path, cover_png=None):
        return {"ok": True}

    def stop_ws(self):
        pass

    def close(self):
        pass


def _fake_channel(monkeypatch, cfg: ProductConfig):
    ev = Path(cfg.root) / "evidence"
    ev.mkdir(parents=True, exist_ok=True)
    cstore = CallbackStore(ev / "feishu_state" / "callback_state.sqlite")
    gw = _FakeGateway(cstore, cfg)
    monkeypatch.setattr(LC, "open_card_channel",
                        lambda evidence_dir: (gw, cstore))
    return ev, gw, cstore


def _frozen_design(store: TaskStore, tid: str, digest: str = "f" * 64):
    frozen = store.task_path(tid, "state", "l3_frozen")
    frozen.mkdir(parents=True, exist_ok=True)
    (frozen / "freeze.json").write_text(json.dumps({
        "schema": "simpraxis.product.l3_freeze.v1", "task_id": tid,
        "freeze_digest": digest, "controls_passed": True}), encoding="utf-8")
    (frozen / "public_contract.json").write_text(json.dumps({
        "schema": "simpraxis.product.public_contract.v1", "task_id": tid,
        "public_contract": {}, "criteria": []}), encoding="utf-8")


def test_b_double_claim_single_execution_unique_owner(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "并发领取测试")
    store.close()
    from orchestrator.product.modes import claim_root_mode
    claim_root_mode(cfg.root, "production")
    entered: list[str] = []
    barrier = threading.Barrier(2, timeout=0.8)

    def fake_session(self, tid_, st, *, phase, **kw):
        entered.append(phase)
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return {"ok": False, "error": "injected design failure", "rc": 1,
                "elapsed_s": 0.0, "timed_out": False}

    monkeypatch.setattr(LS.LiveProductionService, "_run_session",
                        fake_session)
    monkeypatch.setattr(
        LS.LiveProductionService, "_kb_lookup",
        lambda self, tid_, task_, *, query, phase: {
            "query": query, "phase": phase, "status": {}, "hits": [],
            "log": ""})
    monkeypatch.setattr(
        LS.LiveProductionService, "_stage_kb_assets",
        lambda self, tid_, hits, stage_dir: [])
    services = [_service(cfg, owner=f"prod-{hashlib.sha256(str(i).encode()).hexdigest()[:6]}-{i}")
                for i in (1, 2)]
    assert services[0].owner != services[1].owner
    out: dict = {}

    def drive(name, svc):
        try:
            out[name] = svc.run(tid)
        except Exception as exc:  # noqa: BLE001
            out[name] = {"error": f"{type(exc).__name__}: {exc}"}

    threads = [threading.Thread(target=drive, args=(f"p{i}", svc))
               for i, svc in enumerate(services)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert all(not t.is_alive() for t in threads)
    assert entered == ["design"], f"应为单次执行：entered={entered} out={out}"
    assert any("SLOT_BUSY" in json.dumps(v, ensure_ascii=False)
               for v in out.values()), out


def test_b_takeover_only_via_assess_original_alive_not_restarted(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "接管审查测试")
    old = store.acquire_execution_slot(tid, "worker-old", 1, now_ms=1)
    old_gen = int(old["lease_generation"])
    calls: list[str] = []

    def fake_session(self, tid_, st, *, phase, **kw):
        calls.append(phase)
        return {"ok": False, "error": "design failed", "rc": 1,
                "elapsed_s": 0.0, "timed_out": False}

    monkeypatch.setattr(LS.LiveProductionService, "_run_session",
                        fake_session)
    monkeypatch.setattr(
        LS.LiveProductionService, "_kb_lookup",
        lambda self, tid_, task_, *, query, phase: {
            "query": query, "phase": phase, "status": {}, "hits": [],
            "log": ""})
    monkeypatch.setattr(
        LS.LiveProductionService, "_stage_kb_assets",
        lambda self, tid_, hits, stage_dir: [])
    alive = _service(
        cfg, owner="prod-999998-a",
        probe_fn=lambda task: {"process_alive": True,
                               "container_running": False})
    res_alive = alive.run(tid)
    assert res_alive["status"] == "wait_alive"
    cur = store.get_task(tid)
    assert cur["lease_owner"] == "worker-old"
    assert calls == []
    dead = _service(
        cfg, owner="prod-999997-b",
        probe_fn=lambda task: {"process_alive": False,
                               "container_running": False})
    res_dead = dead.run(tid)
    assert res_dead["status"] == "blocked"
    assert calls == ["design"]
    cur = store.get_task(tid)
    assert cur["state"] == "delivered"
    evs = [e["kind"] for e in store.events(tid)]
    assert "takeover_requeued" in evs and "lease_acquired" in evs
    assert not store.renew_execution(tid, "worker-old", old_gen, 120)
    with pytest.raises(ProductError) as ei:
        store.fenced_write_checkpoint(tid, "worker-old", old_gen, "x", {})
    assert ei.value.code == "FENCED_OUT"


def test_b_verification_crash_resumes_publish_without_session(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "验证后崩溃续发布")
    old = store.acquire_execution_slot(tid, "worker-v", 1, now_ms=1)
    gen_old = int(old["lease_generation"])
    store.start_verifying(tid, now_ms=1100)
    pending = store.task_path(tid, "state", "pending_result.json")
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "续发布答案"}
    pending.write_text(json.dumps({
        "schema": "simpraxis.product.pending_result.v1",
        "result_status": "success", "detail": {"recovered": True},
        "doc": doc}, ensure_ascii=False) + "\n", encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(
        LS.LiveProductionService, "_run_session",
        lambda self, *a, **k: calls.append("session") or
        {"ok": False, "error": "no", "rc": 1, "elapsed_s": 0.0,
         "timed_out": False})
    svc = _service(cfg, owner="prod-999996-c",
                   probe_fn=lambda task: {
                       "process_alive": False, "container_running": False,
                       "result_ready": True, "result_published": False})
    res = svc.run(tid)
    assert res["status"] == "already_delivered"
    assert calls == []
    cur = store.get_task(tid)
    assert cur["state"] == "delivered"
    assert cur["result_status"] == "success"
    assert store.read_result(tid)["answer"] == "续发布答案"
    assert store.task_path(tid, "state", "pending_result.json").is_file()
    effects = store.list_effects(tid)
    assert any(e["kind"] == "publish" and e["state"] == "confirmed"
               for e in effects)
    with pytest.raises(ProductError) as ei:
        store.fenced_publish(tid, "worker-v", gen_old, {"x": 1}, "success")
    assert ei.value.code == "FENCED_OUT"


def test_b_reentry_validates_can_start_and_contract(tmp_path, monkeypatch):
    from orchestrator.product import contract_form as CF
    cfg = _cfg(tmp_path, extra={"platforms": {
        "mujoco": {"image": "synthetic:1", "solve_timeout_s": 600,
                   "design_timeout_s": 600, "gate1_timeout_s": 10,
                   "signoff_timeout_s": 10}}})
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "重入校验", approve=False)
    cf = CF.write_task_contract(store, cfg, tid)
    assert cf["status"] == "ok"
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
                        expires_at_ms=10**15,
                        approver_id=cfg.human_approver_id,
                        source="human_card", nonce="reentry-1"),
        config=cfg, now_ms=1000)
    assert dec.ok
    # 预算字段变更后绑定摘要变化 → 重入被 can_start 拒绝，零执行
    store.update_fields(tid, budget_json={"max_sessions": 1})
    calls: list[str] = []
    monkeypatch.setattr(
        LS.LiveProductionService, "_run_session",
        lambda self, *a, **k: calls.append("x") or {
            "ok": False, "error": "no", "rc": 1, "elapsed_s": 0.0,
            "timed_out": False})
    svc = _service(cfg, contract=contract)
    res = svc.run(tid)
    assert res["status"] == "gate1_not_approved"
    assert res["reason"] == "binding_digest_changed"
    assert calls == []
    # 过期批准同样被拒
    tid2 = _new_task(store, cfg, "过期批准", approve=False)
    cf2 = CF.write_task_contract(store, cfg, tid2)
    c2 = cf2["contract"]
    env2 = dict(c2["environment"])
    env2["contract_sha256"] = store.get_task(tid2)["environment"][
        "contract_sha256"]
    req2 = create_gate1_request(
        store, tid2, checklist=c2["checklist"], environment=env2,
        external_contact_scope=c2["external_contact_scope"],
        media_scope=c2["media_scope"])
    dec2 = apply_decision(
        store, tid2,
        fixture_payload(task_id=tid2, bound_digest=req2.bound_digest,
                        expires_at_ms=2000,
                        approver_id=cfg.human_approver_id,
                        source="human_card", nonce="reentry-2"),
        config=cfg, now_ms=1000)
    assert dec2.ok
    svc2 = _service(cfg, contract=c2)
    res2 = svc2.run(tid2)
    assert res2["status"] == "gate1_not_approved"
    assert res2["reason"] == "approval_expired"
    assert calls == []
    # 契约文件/配置漂移 → CONTRACT_CHANGED（不进执行）
    tid3 = _new_task(store, cfg, "契约漂移", approve=False)
    cf3 = CF.write_task_contract(store, cfg, tid3)
    c3 = cf3["contract"]
    store.task_path(tid3, "state", "contract.json").write_bytes(
        store.task_path(tid3, "state", "contract.json").read_bytes() + b" ")
    with pytest.raises(ProductError) as ei:
        _service(cfg, contract=c3).run(tid3)
    assert ei.value.code == "CONTRACT_CHANGED"


def test_b_heartbeat_silent_session_keeps_lease(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, extra={"lease_ttl_s": 1.0})
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "静默心跳")
    task = store.get_task(tid)
    svc = _service(cfg)
    leased = store.acquire_execution_slot(tid, svc.owner, 1.0)
    assert leased is not None
    gen = int(leased["lease_generation"])
    ws = tmp_path / "ws"
    ws.mkdir()

    def slow_live(spec):
        time.sleep(1.6)
        return LX.LiveSessionResult(
            session_id=spec.session_id, task_id=spec.task_id,
            phase=spec.phase, ok=True, rc=0, timed_out=False,
            elapsed_s=1.6, stdout_path="", stderr_path="",
            transcript="done", watchdog={}, proxy_stats={},
            cleanup={"container_down": True, "proxy_stopped": True, "container_absent_after": True},
            error="")

    monkeypatch.setattr(LS, "run_live_session", slow_live)
    st = svc._load_state(tid)
    t0 = time.time()
    out = svc._run_session(
        tid, st, phase="solve-1", session_id="solve-1", workspace=ws,
        prompt="p", input_files={}, timeout_s=100, task=task,
        owner=svc.owner, generation=gen)
    assert time.time() - t0 >= 1.5
    assert out["ok"] is True
    cur = store.get_task(tid)
    assert cur["lease_owner"] == svc.owner
    assert int(cur["lease_generation"]) == gen
    assert cur["lease_expires_ms"] > int(time.time() * 1000)


def test_b_side_effect_gate1_card_kb_publish_and_unknown(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    # 1) Gate1 卡台账：同卡第二次调用不重发；未决副作用停对账
    tid = _new_task(store, cfg, "Gate1卡台账", approve=False)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    r1 = LC.send_gate1_and_wait(
        cfg=cfg, store=store, task_id=tid,
        checklist=list(CONTRACT["checklist"]), contract=CONTRACT,
        evidence_dir=ev, timeout_s=0)
    assert r1["status"] == "waiting_gate1_callback"
    assert len([c for c in gw.cards if c["card_kind"] == "gate1"]) == 1
    effs = {e["kind"]: e for e in store.list_effects(tid)}
    assert effs["gate1_card"]["state"] == "confirmed"
    r2 = LC.send_gate1_and_wait(
        cfg=cfg, store=store, task_id=tid,
        checklist=list(CONTRACT["checklist"]), contract=CONTRACT,
        evidence_dir=ev, timeout_s=0)
    assert r2["status"] == "waiting_gate1_callback"
    assert len([c for c in gw.cards if c["card_kind"] == "gate1"]) == 1
    tid_b = _new_task(store, cfg, "Gate1未决", approve=False)
    req_b = create_gate1_request(
        store, tid_b, checklist=list(CONTRACT["checklist"]),
        environment=dict(CONTRACT["environment"]),
        external_contact_scope=["provider only"], media_scope=["report"])
    key_b = store.effect_key(tid_b, 1, "gate1_card", req_b.bound_digest)
    store.reserve_effect(tid_b, key_b, "gate1_card", payload={})
    store.mark_effect_unknown(tid_b, key_b, detail={"lost": True})
    r3 = LC.send_gate1_and_wait(
        cfg=cfg, store=store, task_id=tid_b,
        checklist=list(CONTRACT["checklist"]), contract=CONTRACT,
        evidence_dir=ev, timeout_s=0, bound_digest=req_b.bound_digest)
    assert r3["status"] == "gate1_effect_reconcile_required"
    assert len([c for c in gw.cards if c["task_id"] == tid_b]) == 0
    # 2) KB 写台账：同一候选第二次走 skip 不新增版本；unknown 停对账
    data = tmp_path / "data"
    prod = data / "product"
    prod.mkdir(parents=True, exist_ok=True)
    kb = tmp_path / "kb"
    seed_ad = ProductionWriterAdapter(
        str(prod), private_kb_root=str(data), kb_source=str(kb))
    seed = {"id": "S1", "title": "seed", "problem": "p", "approach": "a",
            "applicable_conditions": "c", "failed_attempts": "无",
            "limitations": "l", "content": "# seed\n\nseed_unique\n",
            "entry": None, "files": [],
            "candidate_version_digest": "a" * 64}
    seed_ad.deliver(seed, {
        "schema": "simpraxis.product.kb_approval.v1",
        "kb_state": "已签收，待入库", "candidate_digest": "a" * 64,
        "target_scope": "private_kb", "approver_id": "ou_owner",
        "decision_id": "seed-cb",
        "signoff_receipt": {
            "schema": "simpraxis.product.signoff_receipt.v1",
            "decision_id": "seed-cb", "approver_id": "ou_owner",
            "candidate_digest": "a" * 64,
            "candidate_summary_digest": candidate_summary_digest(seed),
            "purpose": "private_kb_signoff",
            "visibility_scope": "private"}})
    tid_k = _new_task(store, cfg, "KB写台账")
    store.queue_task(tid_k)
    lease_k = store.acquire_execution_slot(tid_k, "kb-owner", 60)
    assert lease_k is not None
    store.fenced_publish(tid_k, "kb-owner",
                         int(lease_k["lease_generation"]),
                         {"schema": "simpraxis.product.live_result.v1",
                          "task_id": tid_k, "status": "accepted"},
                         "success", release_slot=False)
    df_k = store.delivery_fence(tid_k)
    assert df_k is not None
    fence_k = ("delivery", "kb-owner", int(df_k["generation"]))
    task_k = store.get_task(tid_k)
    svc = _service(cfg, contract={**CONTRACT, "signoff_required": True})
    cand = {"id": "C1", "title": "c1", "problem": "p", "approach": "a",
            "applicable_conditions": "cond", "failed_attempts": "无",
            "limitations": "l", "content": "# c1\n\nuniq\n", "entry": None,
            "files": [], "candidate_version_digest": "b" * 64}
    decs = {"C1": {"operator_open_id": "ou_owner", "callback_id": "cb-1"}}
    res1 = svc._write_candidates_to_kb(tid_k, task_k, [cand], decs,
                                       fence=fence_k)
    assert res1["receipts"][0]["version"] == "v0002"
    res2 = svc._write_candidates_to_kb(tid_k, task_k, [cand], decs,
                                       fence=fence_k)
    assert res2["new_receipt_ids"] == []
    assert res2["receipts"][0]["version"] == "v0002"
    versions = sorted(p.name for p in (prod / "versions").iterdir()
                      if p.is_dir())
    assert versions == ["v0001", "v0002"]
    store.release_execution(tid_k, "kb-owner",
                            int(lease_k["lease_generation"]), requeue=False)
    tid_u = _new_task(store, cfg, "KB写未决")
    store.queue_task(tid_u)
    lease_u = store.acquire_execution_slot(tid_u, "kb-owner-u", 60)
    assert lease_u is not None
    store.fenced_publish(tid_u, "kb-owner-u",
                         int(lease_u["lease_generation"]),
                         {"schema": "simpraxis.product.live_result.v1",
                          "task_id": tid_u, "status": "accepted"},
                         "success", release_slot=False)
    df_u = store.delivery_fence(tid_u)
    assert df_u is not None
    fence_u = ("delivery", "kb-owner-u", int(df_u["generation"]))
    task_u = store.get_task(tid_u)
    cand_u = dict(cand, id="C2", candidate_version_digest="c" * 64)
    key_u = store.effect_key(tid_u, 1, "kb_write", "c" * 64)
    store.reserve_effect(tid_u, key_u, "kb_write", payload={})
    store.mark_effect_unknown(tid_u, key_u, detail={"lost": True})
    with pytest.raises(ProductError) as ei:
        svc._write_candidates_to_kb(
            tid_u, task_u, [cand_u],
            {"C2": {"operator_open_id": "ou_owner",
                    "callback_id": "cb-2"}}, fence=fence_u)
    assert ei.value.code == "EFFECT_RECONCILIATION_REQUIRED"
    cstore.close()


def test_b_fault_relookup_after_error_once_and_generic_failure_copy(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, max_repair_rounds=1)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "故障后再查 KB")
    _frozen_design(store, tid)
    calls: list[tuple[str, str]] = []
    search_calls: list[str] = []

    class FakeIdx:
        def __init__(self, kb_root, *, signed_root=None,
                     semantic_index_dir=False):
            pass

        def search(self, query, *, top_k=10, phase="startup", log_path=None):
            calls.append((phase, str(query)))
            if log_path is not None:
                search_calls.append(phase)
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"phase": phase, "query": query}) +
                             "\n")
            return {"status": "ok", "mode": "lexical_fallback", "hits": []}

    from orchestrator.product import retrieval as RT
    monkeypatch.setattr(RT, "RetrievalIndex", FakeIdx)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    n = {"i": 0}

    def fake_session(self, tid_, st, *, phase, **kw):
        n["i"] += 1
        return {"ok": False, "error": f"RuntimeError: 实际故障-{n['i']}",
                "rc": 1, "elapsed_s": 0.01, "timed_out": False}

    monkeypatch.setattr(LS.LiveProductionService, "_run_session",
                        fake_session)
    svc = _service(cfg)
    out = svc.run(tid)
    assert out["status"] == "not_accepted"
    st = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    lookups = st.get("lookups") or []
    assert [r["phase"] for r in lookups] == ["startup", "after_error"]
    assert lookups[1]["fault_id"] == "solve-1"
    assert len(lookups[1]["fault_error_digest"]) == 64
    assert search_calls == ["startup", "after_error"]
    assert any(phase == "after_error" and "实际故障-1" in q
               for phase, q in calls)
    doc = store.read_result(tid)
    assert doc["status"] == "not_accepted"
    assert "A2 不开" not in json.dumps(doc, ensure_ascii=False)
    assert "未自动写入私有库或外发" in doc["limits"][0]
    cstore.close()


def test_b_session_timeout_policy_and_health_mapping(tmp_path, monkeypatch):
    contract = {**CONTRACT, "environment": {
        "image": "synthetic:1",
        "timeouts": {"design_timeout_s": 888, "solve_timeout_s": 1234,
                     "gate1_timeout_s": 10, "signoff_timeout_s": 10}}}
    cfg = _cfg(tmp_path, extra={"lease_ttl_s": 120})
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "超时与健康")
    task = store.get_task(tid)
    svc = _service(cfg, contract=contract)
    assert svc._resolve_timeout("design_timeout_s", 2400) == 888
    assert svc._resolve_timeout("solve_timeout_s", 2700) == 1234
    svc.cfg.max_active_seconds = 1000
    assert svc._session_timeout_s(20.0, 1234) == 920
    svc.cfg.max_active_seconds = 5400
    assert svc._session_timeout_s(20.0, 1234) == 1234
    ws = tmp_path / "ws"
    ws.mkdir()
    results = [
        LX.LiveSessionResult(
            session_id="s1", task_id=tid, phase="solve-1", ok=True, rc=0,
            timed_out=False, elapsed_s=1.0, stdout_path="", stderr_path="",
            transcript="ok", watchdog={"run_watched_rc": 0,
                                       "watch_loop_rc": 4, "exit_code": 0},
            proxy_stats={},
            cleanup={"container_down": True, "proxy_stopped": True, "container_absent_after": True}, error=""),
        LX.LiveSessionResult(
            session_id="s2", task_id=tid, phase="solve-2", ok=False, rc=9,
            timed_out=False, elapsed_s=1.0, stdout_path="", stderr_path="",
            transcript="", watchdog={"run_watched_rc": 0,
                                     "watch_loop_rc": 3, "exit_code": 9},
            proxy_stats={},
            cleanup={"container_down": True, "proxy_stopped": True, "container_absent_after": True}, error=""),
    ]

    def fake_live(spec):
        return results.pop(0)

    monkeypatch.setattr(LS, "run_live_session", fake_live)
    cur_t = store.get_task(tid)
    if cur_t["state"] == "awaiting_confirmation":
        store.confirm_task(tid)
    if store.get_task(tid)["state"] == "awaiting_authorization":
        store.queue_task(tid)
    lease_h = store.acquire_execution_slot(tid, "health-owner", 60)
    assert lease_h is not None
    gen_h = int(lease_h["lease_generation"])
    st = svc._load_state(tid)
    svc._run_session(tid, st, phase="solve-1", session_id="s1",
                     workspace=ws, prompt="p", input_files={},
                     timeout_s=1234, task=task,
                     owner="health-owner", generation=gen_h)
    assert st["sessions"][-1]["health"]["state"] == "alive_silent_stdout"
    svc._run_session(tid, st, phase="solve-2", session_id="s2",
                     workspace=ws, prompt="p", input_files={},
                     timeout_s=1234, task=task,
                     owner="health-owner", generation=gen_h)
    assert st["sessions"][-1]["health"]["state"] == "dead"


def test_b_session_effect_unknown_stops_reconcile(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "会话副作用未决")
    task = store.get_task(tid)
    svc = _service(cfg)
    ws = tmp_path / "ws"
    ws.mkdir()
    calls = {"n": 0}

    def boom(spec):
        calls["n"] += 1
        raise RuntimeError("container crashed")

    monkeypatch.setattr(LS, "run_live_session", boom)
    cur_t = store.get_task(tid)
    if cur_t["state"] == "awaiting_confirmation":
        store.confirm_task(tid)
    if store.get_task(tid)["state"] == "awaiting_authorization":
        store.queue_task(tid)
    lease_e = store.acquire_execution_slot(tid, "eff-owner", 60)
    assert lease_e is not None
    gen_e = int(lease_e["lease_generation"])
    st = svc._load_state(tid)
    with pytest.raises(RuntimeError):
        svc._run_session(tid, st, phase="solve-1", session_id="solve-1",
                         workspace=ws, prompt="same-prompt", input_files={},
                         timeout_s=100, task=task,
                         owner="eff-owner", generation=gen_e)
    effs = [e for e in store.list_effects(tid)
            if e["kind"] == "session_budget"]
    assert len(effs) == 1 and effs[0]["state"] == "unknown"
    # 未知副作用停下对账：同输入重放不自动再跑会话
    with pytest.raises(ProductError) as ei:
        svc._run_session(tid, st, phase="solve-1", session_id="solve-1",
                         workspace=ws, prompt="same-prompt", input_files={},
                         timeout_s=100, task=task,
                         owner="eff-owner", generation=gen_e)
    assert ei.value.code == "EFFECT_RECONCILIATION_REQUIRED"
    assert calls["n"] == 1


def _poll_fenced(svc, store, tid, **kw):
    """测试专用：签发 fresh delivery fence 后调用 poll_signoff，结束后释放。"""
    owner = "test-delivery-fence"
    leased = store.acquire_delivery_fence(tid, owner, 60)
    assert leased is not None, "test delivery fence acquisition failed"
    gen = int(leased["lease_generation"])
    try:
        return svc.poll_signoff(tid, fence=("delivery", owner, gen), **kw)
    finally:
        store.release_delivery_fence(tid, owner, gen)


def _signoff_setup(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _new_task(store, cfg, "发布后签收")
    _frozen_design(store, tid)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    data = tmp_path / "data"
    prod = data / "product"
    prod.mkdir(parents=True, exist_ok=True)
    kb = tmp_path / "kb"
    seed_ad = ProductionWriterAdapter(
        str(prod), private_kb_root=str(data), kb_source=str(kb))
    seed = {"id": "S1", "title": "seed", "problem": "p", "approach": "a",
            "applicable_conditions": "c", "failed_attempts": "无",
            "limitations": "l", "content": "# seed\n\nseed_unique\n",
            "entry": None, "files": [],
            "candidate_version_digest": "a" * 64}
    seed_ad.deliver(seed, {
        "schema": "simpraxis.product.kb_approval.v1",
        "kb_state": "已签收，待入库", "candidate_digest": "a" * 64,
        "target_scope": "private_kb", "approver_id": "ou_owner",
        "decision_id": "seed-cb",
        "signoff_receipt": {
            "schema": "simpraxis.product.signoff_receipt.v1",
            "decision_id": "seed-cb", "approver_id": "ou_owner",
            "candidate_digest": "a" * 64,
            "candidate_summary_digest": candidate_summary_digest(seed),
            "purpose": "private_kb_signoff",
            "visibility_scope": "private"}})
    cand = {"id": "C1", "title": "候选一", "problem": "p", "approach": "a",
            "applicable_conditions": "cond", "failed_attempts": "无",
            "limitations": "l", "content": "# c1\n\nuniq\n", "entry": None,
            "files": [], "candidate_version_digest": "b" * 64}
    ws = tmp_path / "ws_accept"
    ws.mkdir()
    sp = ws / "result_summary.json"
    sp.write_text("{}\n", encoding="utf-8")
    svc = _service(cfg)
    st = svc._load_state(tid)
    st["accepted_result"] = {
        "workspace": str(ws), "attempt": 1,
        "verify": {"accepted": True, "verdict": "success"},
        "verify_report": {"accepted": True, "verdict": "success"},
        "result": {
            "summary": {"answer": "合成答案", "headline": "合成",
                        "key_values": {}, "checks": [{"ok": True}],
                        "limits": [], "unknowns": [],
                        "rerun_entry": "echo ok", "kb_usage": []},
            "media": [], "candidates": [cand],
            "summary_path": str(sp),
            "summary_sha256": hashlib.sha256(sp.read_bytes()).hexdigest()},
        "summary_path": str(sp)}
    sp_state = store.task_path(tid, "state", "live_service_state.json")
    sp_state.write_text(json.dumps(st, ensure_ascii=False, indent=2,
                                   sort_keys=True) + "\n", encoding="utf-8")
    sp_state.chmod(0o600)
    monkeypatch.setattr(
        LS.LiveProductionService, "_kb_lookup",
        lambda self, tid_, task_, *, query, phase: {
            "query": query, "phase": phase, "status": {}, "hits": [],
            "log": ""})
    return cfg, store, tid, cand, ev, gw, cstore, svc


def _register_signoff_callbacks(gw, cstore, cfg, cand, action,
                                callback_id):
    rec = next(c for c in gw.cards if c["card_kind"] == "t6_item")
    dig = rec.get("expected", {}).get("candidate_version_digest",
                                      cand["candidate_version_digest"])
    out = cstore.handle_callback(
        {"product": PRODUCT_MARKER, "card_kind": "t6_item",
         "task_id": rec["task_id"], "card_version": 1,
         "candidate_id": cand["id"], "candidate_version_digest": dig,
         "action": action, "callback_id": callback_id,
         "expires_at_ms": 10**15},
        "", cfg.human_approver_id, rec["message_id"], "oc",
        expected_operator=cfg.human_approver_id, now_ms=2000)
    assert out["ok"]


def test_b_signoff_publishes_first_then_polls_after_restart(
        tmp_path, monkeypatch):
    cfg, store, tid, cand, ev, gw, cstore, svc = _signoff_setup(
        tmp_path, monkeypatch)
    out = svc.run(tid)
    assert out["status"] == "accepted_signoff_pending", out
    cur = store.get_task(tid)
    assert cur["state"] == "delivered"
    assert cur["result_status"] == "success"
    slot = store.global_slot()
    assert slot["task_id"] is None
    doc0 = store.read_result(tid)
    assert doc0["signoff"]["required"] is True
    assert doc0["signoff"]["status"] == "pending"
    assert "decisions" not in doc0["signoff"]
    result_bytes = store.task_path(tid, "result", "result.json").read_bytes()
    assert len([c for c in gw.cards if c["card_kind"] == "t6_item"]) == 1
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"]) == 1
    state0 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert state0["status"] == "pending"
    versions0 = sorted(p.name for p in (
        tmp_path / "data" / "product" / "versions").iterdir())
    assert versions0 == ["v0001"]
    # 重启：新服务实例只轮询签收，不重发卡、不写库、不改结果
    svc2 = _service(cfg)
    p1 = _poll_fenced(svc2, store, tid, timeout_s=0)
    assert p1["status"] == "waiting_signoff_callback"
    assert len([c for c in gw.cards if c["card_kind"] == "t6_item"]) == 1
    assert sorted(p.name for p in (
        tmp_path / "data" / "product" / "versions").iterdir()) == ["v0001"]
    assert store.task_path(tid, "result", "result.json").read_bytes() == \
        result_bytes
    # 回调到达后重启续办：写库一次并单独落签收记录
    _register_signoff_callbacks(gw, cstore, cfg, cand, "approve_kb_item",
                                "cb-sign-1")
    svc3 = _service(cfg)
    p2 = _poll_fenced(svc3, store, tid, timeout_s=0)
    assert p2["status"] == "accepted_signoff_done", p2
    assert "error" not in p2["kb_write"]
    assert p2["kb_write"]["receipts"][0]["version"] == "v0002"
    state1 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert state1["status"] == "completed"
    assert state1["decisions"]["C1"]["approved"] is True
    assert "error" not in state1["kb_write"]
    assert state1["kb_write"]["approved"] == ["C1"]
    assert store.task_path(tid, "result", "result.json").read_bytes() == \
        result_bytes
    versions1 = sorted(p.name for p in (
        tmp_path / "data" / "product" / "versions").iterdir())
    assert versions1 == ["v0001", "v0002"]
    cards_after = len(gw.cards)
    # 再次重启：不重发卡、不重复写库
    svc4 = _service(cfg)
    p3 = _poll_fenced(svc4, store, tid, timeout_s=0)
    assert p3["status"] == "signoff_completed" and p3["already"] is True
    assert len(gw.cards) == cards_after
    assert sorted(p.name for p in (
        tmp_path / "data" / "product" / "versions").iterdir()) == \
        ["v0001", "v0002"]
    # 直接重放写库也由副作用台账 skip（不新增版本）
    task = store.get_task(tid)
    decs = {k: v for k, v in state1["decisions"].items()}
    pub_cand = store.read_result(tid)["candidates"][0]
    leased_again = store.acquire_delivery_fence(tid, "test-kb-fence", 60)
    assert leased_again is not None
    gen_again = int(leased_again["lease_generation"])
    fence_again = ("delivery", "test-kb-fence", gen_again)
    try:
        again = svc4._write_candidates_to_kb(tid, task, [pub_cand], decs,
                                             fence=fence_again)
    finally:
        store.release_delivery_fence(tid, "test-kb-fence", gen_again)
    assert again["new_receipt_ids"] == []
    assert again["receipts"][0]["version"] == "v0002"
    assert "error" not in again
    assert sorted(p.name for p in (
        tmp_path / "data" / "product" / "versions").iterdir()) == \
        ["v0001", "v0002"]
    kinds = {e["kind"]: e for e in store.list_effects(tid)}
    assert kinds["result_card"]["state"] == "confirmed"
    assert kinds["publish"]["state"] == "confirmed"
    assert kinds["kb_write"]["state"] == "confirmed"
    assert kinds["signoff_card"]["state"] == "confirmed"
    cstore.close()


def test_b_signoff_declined_no_write_and_pending_stays(
        tmp_path, monkeypatch):
    cfg, store, tid, cand, ev, gw, cstore, svc = _signoff_setup(
        tmp_path, monkeypatch)
    out = svc.run(tid)
    assert out["status"] == "accepted_signoff_pending"
    result_bytes = store.task_path(tid, "result", "result.json").read_bytes()
    _register_signoff_callbacks(gw, cstore, cfg, cand, "decline_kb_item",
                                "cb-sign-decline")
    svc2 = _service(cfg)
    p = _poll_fenced(svc2, store, tid, timeout_s=0)
    assert p["status"] == "accepted_signoff_done"
    assert p["signoff"]["C1"]["approved"] is False
    assert "error" not in p["kb_write"]
    assert p["kb_write"]["approved"] == [] and p["kb_write"]["declined"] == [
        "C1"]
    assert sorted(p.name for p in (
        tmp_path / "data" / "product" / "versions").iterdir()) == ["v0001"]
    assert store.task_path(tid, "result", "result.json").read_bytes() == \
        result_bytes
    state = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert state["status"] == "completed" and state["approved"] == []
    assert state["declined"] == ["C1"]
    cstore.close()
