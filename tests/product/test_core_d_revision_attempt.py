"""D 批 revision 重开与未启动会话副作用结案回归（离线替身，无网络/无容器/无 skip）。"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from orchestrator.product import contract_form as CF
from orchestrator.product import live_service as LS
from orchestrator.product import live_session as LX
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload)
from orchestrator.product.session_meter import SessionMeter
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
        environment={"mode": "production", "run_mode": "production"},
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


def _seed_trusted_empty_baseline(store: TaskStore, tid: str):
    """W3：正向结案先建立可信 genesis/head、live state 与代理日志基线。"""
    _write_state(store, tid, [])
    p = store.task_path(tid, "state", "sessions.jsonl")
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    p.write_text("", encoding="utf-8")
    p.chmod(0o600)
    hp = p.with_name(p.name + ".head.json")
    hp.write_text(json.dumps({"count": 0, "head_sha256": "0" * 64}) + "\n",
                  encoding="utf-8")
    hp.chmod(0o600)
    _write_proxy_baseline(store, tid)


def _write_proxy_baseline(store: TaskStore, tid: str):
    pdir = store.task_path(tid, "evidence",
                           "live_sessions/sessions/proxy_logs")
    pdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    (pdir / "proxy_logs_auth_proxy.jsonl").write_text(
        json.dumps({"decision": "allow", "method": "POST",
                    "path": "/v1/messages", "status": 200,
                    "ts_utc": "1970-01-01T00:00:00Z"}) + "\n",
        encoding="utf-8")


def _ledger_start(store: TaskStore, tid: str, session_id: str):
    m = SessionMeter(store.task_path(tid, "state", "sessions.jsonl"),
                     hard_cap_sessions=6)
    m.start_session(session_id=session_id, model="mock",
                    touchpoint="b:design")


def _ledger_start_end(store: TaskStore, tid: str, session_id: str):
    m = SessionMeter(store.task_path(tid, "state", "sessions.jsonl"),
                     hard_cap_sessions=6)
    m.start_session(session_id=session_id, model="mock",
                    touchpoint="b:design")
    m.finish_session(session_id=session_id, usage=None, exit_status="ERROR")


def test_revision_reopens_design_with_unique_session_id(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = _approved_task(store, cfg, "revision 后设计重跑")
    _ledger_start_end(store, tid, "design-1")
    _write_state(store, tid, [{
        "session_id": "design-1", "phase": "design", "ok": False,
        "rc": None, "timed_out": True, "elapsed_s": 10.0,
        "error": "timeout"}], active=10.0)
    _deliver_blocked(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    rev = LS.open_task_revision(cfg, tid, reason="reopen design")
    assert rev["task"]["state"] == "queued"

    seen: list[str] = []

    def fake_live(spec):
        seen.append(spec.session_id)
        return LX.LiveSessionResult(
            session_id=spec.session_id, task_id=spec.task_id,
            phase=spec.phase, ok=False, rc=1, timed_out=False,
            elapsed_s=1.25, stdout_path="", stderr_path="", transcript="",
            error="injected design failure")

    monkeypatch.setattr(LS, "run_live_session", fake_live)
    monkeypatch.setattr(
        LS.LiveProductionService, "_kb_lookup",
        lambda self, tid_, task_, *, query, phase: {
            "query": query, "phase": phase, "status": {}, "hits": [],
            "log": ""})
    monkeypatch.setattr(
        LS.LiveProductionService, "_stage_kb_assets",
        lambda self, tid_, hits, stage_dir: [])
    svc = LS.LiveProductionService(cfg, contract=contract)
    out = svc.run(tid)
    assert seen == ["design-r2-1"], (seen, out)
    assert out.get("status") != "already_delivered"
    result = store.read_result(tid)
    assert result["error_code"] == "DESIGN_SESSION_FAILED"
    assert "DUPLICATE_START" not in json.dumps(result, ensure_ascii=False)
    assert "DUPLICATE_START" not in json.dumps(
        store.events(tid), ensure_ascii=False)
    started = [r["session_id"] for r in SessionMeter(
        store.task_path(tid, "state", "sessions.jsonl"),
        hard_cap_sessions=6).ledger.started()]
    assert started == ["design-1", "design-r2-1"]


def test_duplicate_start_same_attempt_still_rejected(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = _approved_task(store, cfg, "同一 attempt 重复 start")
    _ledger_start_end(store, tid, "design-1")
    # 旧 attempt 的 session_id 再 start 仍由会话账拒绝
    with pytest.raises(ProductError) as ei:
        _ledger_start(store, tid, "design-1")
    assert ei.value.code == "DUPLICATE_START"

    ws = tmp_path / "ws"
    ws.mkdir()
    task = store.get_task(tid)
    svc = LS.LiveProductionService(cfg, contract=contract)
    calls = {"n": 0}

    def fake_live(spec):
        calls["n"] += 1
        return LX.LiveSessionResult(
            session_id=spec.session_id, task_id=spec.task_id,
            phase=spec.phase, ok=True, rc=0, timed_out=False,
            elapsed_s=1.0, stdout_path="", stderr_path="", transcript="",
            cleanup={"container_down": True, "proxy_stopped": True, "container_absent_after": True})

    monkeypatch.setattr(LS, "run_live_session", fake_live)
    lease_dup = store.acquire_execution_slot(tid, "dup-owner", 60)
    assert lease_dup is not None
    st = svc._load_state(tid)
    kw = dict(phase="design", session_id="design-r2-1", workspace=ws,
              prompt="same prompt", input_files={}, timeout_s=100,
              task=task, owner="dup-owner",
              generation=int(lease_dup["lease_generation"]))
    svc._run_session(tid, st, **kw)
    with pytest.raises(ProductError) as ei2:
        svc._run_session(tid, st, **kw)
    assert ei2.value.code == "EFFECT_ALREADY_CONFIRMED"
    assert calls["n"] == 1
    with pytest.raises(ProductError) as ei3:
        _ledger_start(store, tid, "design-r2-1")
    assert ei3.value.code == "DUPLICATE_START"


def test_reserved_session_budget_closed_only_with_no_start_evidence(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    store = TaskStore(cfg.root)
    tid, _ = _approved_task(store, cfg, "未启动副作用结案")
    _seed_trusted_empty_baseline(store, tid)
    ekey = TaskStore.effect_key(tid, 1, "session-design", "d" * 64)
    reserved_ms = 1798093850268
    r = store.reserve_effect(
        tid, ekey, "session_budget",
        payload={"session_id": "design-1", "phase": "design"},
        now_ms=reserved_ms)
    assert r["action"] == "proceed"
    before = store.effect(tid, ekey)
    rows_before = len(store.list_effects(tid))
    out = LS.reconcile_unstarted_session_budget_effect(
        store, tid, ekey, now_ms=reserved_ms + 5000)
    assert out["state"] == "aborted_before_start"
    eff = store.effect(tid, ekey)
    assert eff["state"] == "aborted_before_start"
    assert len(store.list_effects(tid)) == rows_before
    assert eff["payload_sha256"] == before["payload_sha256"]
    assert eff["detail"]["session_id"] == "design-1"
    assert eff["detail"]["phase"] == "design"
    ev = eff["detail"]["closure"]["evidence"]
    assert ev["verdict"] == "no_session_started"
    assert ev["session_start_absent"] is True
    assert ev["container_absent"] is True
    assert ev["proxy_absent"] is True
    assert ev["details"]["containers"]["count"] == 0
    assert ev["details"]["session_ledger"]["rows_at_or_after_reserved"] == 0
    assert not store.unresolved_effects(tid)
    assert any(e["kind"] == "effect_aborted_before_start"
               for e in store.events(tid))


def test_reserved_closure_refuses_insufficient_or_start_evidence(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    store = TaskStore(cfg.root)

    # (c) 取证不可用（探针失败）→ 拒绝自动结案
    tid1, _ = _approved_task(store, cfg, "取证不足")
    _seed_trusted_empty_baseline(store, tid1)
    ekey1 = TaskStore.effect_key(tid1, 1, "session-design", "e" * 64)
    store.reserve_effect(tid1, ekey1, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"},
                         now_ms=1000)

    def bad_probe(_tid):
        raise ProductError("PROBE_DOWN", "docker unavailable")

    monkeypatch.setattr(LS, "_default_task_container_probe", bad_probe)
    with pytest.raises(ProductError) as ei:
        LS.reconcile_unstarted_session_budget_effect(store, tid1, ekey1)
    assert ei.value.code == "PROBE_DOWN"
    assert store.effect(tid1, ekey1)["state"] == "reserved"
    with pytest.raises(ProductError) as ei_empty:
        store._mark_effect_aborted_before_start(
            {"verdict": "no_session_started"})
    assert ei_empty.value.code == "EVIDENCE_INSUFFICIENT"
    assert store.effect(tid1, ekey1)["state"] == "reserved"
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])

    # (d) 有会话账 session_start 证据 → 拒绝
    tid2, _ = _approved_task(store, cfg, "有启动证据-账")
    ekey2 = TaskStore.effect_key(tid2, 1, "session-design", "f" * 64)
    store.reserve_effect(tid2, ekey2, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"},
                         now_ms=1000)
    _ledger_start(store, tid2, "design-1")
    _write_state(store, tid2, [{"session_id": "design-1"}])
    _write_proxy_baseline(store, tid2)
    with pytest.raises(ProductError) as ei2:
        LS.reconcile_unstarted_session_budget_effect(store, tid2, ekey2)
    assert ei2.value.code == "EVIDENCE_START_PRESENT"
    assert store.effect(tid2, ekey2)["state"] == "reserved"

    # (d) 有容器证据 → 拒绝
    tid3, _ = _approved_task(store, cfg, "有启动证据-容器")
    _seed_trusted_empty_baseline(store, tid3)
    ekey3 = TaskStore.effect_key(tid3, 1, "session-design", "g" * 64)
    store.reserve_effect(tid3, ekey3, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"},
                         now_ms=1000)
    monkeypatch.setattr(
        LS, "_default_task_container_probe",
        lambda _t: ["simpraxis-b-abcd1234-design-1"])
    with pytest.raises(ProductError) as ei3:
        LS.reconcile_unstarted_session_budget_effect(store, tid3, ekey3)
    assert ei3.value.code == "EVIDENCE_START_PRESENT"
    assert store.effect(tid3, ekey3)["state"] == "reserved"
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])

    # (d) 有代理记录（reserved 之后）→ 拒绝
    tid4, _ = _approved_task(store, cfg, "有启动证据-代理")
    _seed_trusted_empty_baseline(store, tid4)
    ekey4 = TaskStore.effect_key(tid4, 1, "session-design", "h" * 64)
    store.reserve_effect(tid4, ekey4, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"},
                         now_ms=1000)
    pdir = store.task_path(tid4, "evidence",
                           "live_sessions/sessions/proxy_logs")
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "proxy_logs_auth_proxy.jsonl").write_text(
        json.dumps({"decision": "allow", "ts_utc": "2026-12-24T05:38:11Z"}) +
        "\n", encoding="utf-8")
    with pytest.raises(ProductError) as ei4:
        LS.reconcile_unstarted_session_budget_effect(store, tid4, ekey4)
    assert ei4.value.code == "EVIDENCE_START_PRESENT"
    assert store.effect(tid4, ekey4)["state"] == "reserved"


def test_open_task_revision_reconciles_unstarted_effect_or_stops(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    store = TaskStore(cfg.root)
    # 安全：reserved 但无启动证据 → revision 前自动结案并进入 queued
    tid_ok, _ = _approved_task(store, cfg, "revision 结案未启动")
    _seed_trusted_empty_baseline(store, tid_ok)
    _deliver_blocked(store, tid_ok)
    ekey = TaskStore.effect_key(tid_ok, 1, "session-design", "i" * 64)
    store.reserve_effect(tid_ok, ekey, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"},
                         now_ms=1798093850268)
    out = LS.open_task_revision(cfg, tid_ok, reason="revision after unstarted")
    assert out["task"]["state"] == "queued"
    assert len(out["closed_unstarted_effects"]) == 1
    eff = store.effect(tid_ok, ekey)
    assert eff["state"] == "aborted_before_start"
    assert eff["detail"]["closure"]["evidence"]["verdict"] == "no_session_started"
    rec = json.loads(store.task_path(
        tid_ok, "evidence", "revisions/revision-2_opened.json").read_text())
    assert rec["closed_unstarted_effects"][0]["effect_key"] == ekey

    # 证据不足/有启动证据 → 拒绝重开且任务态不变
    tid_bad, _ = _approved_task(store, cfg, "revision 有启动证据")
    _write_state(store, tid_bad, [{"session_id": "design-1"}])
    _ledger_start(store, tid_bad, "design-1")
    _write_proxy_baseline(store, tid_bad)
    _deliver_blocked(store, tid_bad)
    ekey_bad = TaskStore.effect_key(tid_bad, 1, "session-design", "j" * 64)
    store.reserve_effect(tid_bad, ekey_bad, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"},
                         now_ms=1000)
    before_result = store.task_path(tid_bad, "result", "result.json").read_bytes()
    with pytest.raises(ProductError) as ei:
        LS.open_task_revision(cfg, tid_bad, reason="should stop")
    assert ei.value.code == "EVIDENCE_START_PRESENT"
    assert store.get_task(tid_bad)["state"] == "delivered"
    assert store.task_path(tid_bad, "result", "result.json").read_bytes() == \
        before_result
    assert store.effect(tid_bad, ekey_bad)["state"] == "reserved"
    assert not store.task_path(
        tid_bad, "evidence", "revisions/revision-2_opened.json").is_file()
