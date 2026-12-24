"""Core B3：worker-prod 单一入口（循环/--once、兼容门、值班不饿死、重启续签收）。"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from orchestrator.product import contract_form as CF
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product.cli import main as cli_main
from orchestrator.product.config import ProductConfig
from orchestrator.product.feishu_live import PRODUCT_MARKER, CallbackStore
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload)
from orchestrator.product.production import ProductionWorker
from orchestrator.product.task_store import TaskStore
from orchestrator.product.writer_core import (
    ProductionWriterAdapter, candidate_summary_digest)

TIMEOUTS = {"design_timeout_s": 600, "solve_timeout_s": 600,
            "gate1_timeout_s": 10, "signoff_timeout_s": 10}


def _cfg(tmp_path: Path, *, execution_enabled: bool = False,
         executor: bool = True, extra_extra=None) -> ProductConfig:
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"
    b1.write_text("Track 1: tools\n1. mujoco\nmu\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"
    b2.write_text("Track 2: q\n1. q\n", encoding="utf-8")
    extra = {
        "data_root": str(tmp_path / "data"),
        "kb_root": str(tmp_path / "kb"),
        "data_product_root": str(tmp_path / "data" / "product"),
        "lease_ttl_s": 60, "worker_poll_s": 0.05,
        "platforms": {
            "mujoco": {"image": "synthetic:1", "timeouts": dict(TIMEOUTS)},
            "research_box": {"image": "synthetic:1",
                             "timeouts": dict(TIMEOUTS)},
        },
        "default_research_platform": "research_box",
    }
    if executor:
        extra["executor"] = {"kind": "container", "image": "synthetic:1"}
    if execution_enabled:
        extra["execution_enabled"] = True
    if extra_extra:
        extra.update(extra_extra)
    return ProductConfig(
        root=tmp_path / "prod", track1_bank=b1, track2_bank=b2,
        run_mode="production", human_approver_id="human:owner",
        external_contact_scope=["provider only"], max_sessions=4,
        max_repair_rounds=1, max_active_seconds=5400, min_free_bytes=1,
        extra=extra)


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


def _raw_task(store: TaskStore, cfg: ProductConfig, text: str, *,
              track: int = 1, toolchain: str | None = "mujoco"):
    task, _ = store.create_task(
        submission_key="k-" + hashlib.sha256(
            (text + str(time.time_ns())).encode()).hexdigest()[:12],
        statement=text, track=track, question_no=1, toolchain=toolchain,
        title="合成", question_snapshot=None, budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production"},
        external_contact_scope=["provider only"], media_scope=["report"])
    return task["task_id"]


def _cf_task(store: TaskStore, cfg: ProductConfig, text: str, *,
             approve: bool = False, track: int = 1,
             toolchain: str | None = "mujoco"):
    tid = _raw_task(store, cfg, text, track=track, toolchain=toolchain)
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
    if approve:
        dec = apply_decision(
            store, tid,
            fixture_payload(task_id=tid, bound_digest=req.bound_digest,
                            expires_at_ms=10**15,
                            approver_id=cfg.human_approver_id,
                            source="human_card", nonce="n-" + tid[:8]),
            config=cfg, now_ms=1000)
        assert dec.ok, dec.to_dict()
    return tid, contract


def _frozen(store: TaskStore, tid: str, digest: str = "f" * 64):
    frozen = store.task_path(tid, "state", "l3_frozen")
    frozen.mkdir(parents=True, exist_ok=True)
    (frozen / "freeze.json").write_text(json.dumps({
        "schema": "simpraxis.product.l3_freeze.v1", "task_id": tid,
        "freeze_digest": digest, "controls_passed": True}), encoding="utf-8")
    (frozen / "public_contract.json").write_text(json.dumps({
        "schema": "simpraxis.product.public_contract.v1", "task_id": tid,
        "public_contract": {}, "criteria": []}), encoding="utf-8")


def _preload_accepted(tmp_path: Path, store: TaskStore, tid: str,
                      cand: dict | None = None):
    _frozen(store, tid)
    ws = tmp_path / f"ws_{tid}"
    ws.mkdir(parents=True, exist_ok=True)
    sp = ws / "result_summary.json"
    sp.write_text("{}\n", encoding="utf-8")
    cands = [cand] if cand else []
    st = {
        "schema": "simpraxis.product.live_service_state.v1",
        "task_id": tid, "engine_version": "test", "sessions": [],
        "solve_attempts": 0, "repairs_used": 0, "active_seconds": 0.0,
        "start_task_bytes": 0,
        "accepted_result": {
            "workspace": str(ws), "attempt": 1,
            "verify": {"accepted": True, "verdict": "success"},
            "verify_report": {"accepted": True, "verdict": "success"},
            "result": {
                "summary": {"answer": "合成答案", "headline": "合成",
                            "key_values": {}, "checks": [{"ok": True}],
                            "limits": [], "unknowns": [],
                            "rerun_entry": "echo ok", "kb_usage": []},
                "media": [], "candidates": cands,
                "summary_path": str(sp),
                "summary_sha256": hashlib.sha256(sp.read_bytes()).hexdigest()},
            "summary_path": str(sp)}}
    store.task_path(tid, "state", "live_service_state.json").write_text(
        json.dumps(st, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")


def _seed_kb(tmp_path: Path):
    data = tmp_path / "data"
    prod = data / "product"
    prod.mkdir(parents=True, exist_ok=True)
    kb = tmp_path / "kb"
    ad = ProductionWriterAdapter(str(prod), private_kb_root=str(data),
                                 kb_source=str(kb))
    seed = {"id": "S1", "title": "seed", "problem": "p", "approach": "a",
            "applicable_conditions": "c", "failed_attempts": "无",
            "limitations": "l", "content": "# seed\n\nseed_unique\n",
            "entry": None, "files": [],
            "candidate_version_digest": "a" * 64}
    ad.deliver(seed, {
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


def _cand():
    return {"id": "C1", "title": "候选一", "problem": "p", "approach": "a",
            "applicable_conditions": "cond", "failed_attempts": "无",
            "limitations": "l", "content": "# c1\n\nuniq\n", "entry": None,
            "files": [], "candidate_version_digest": "b" * 64}


def test_b_worker_prod_compat_gate_and_capability_guard(
        tmp_path, monkeypatch, capsys):
    # 1) 未显式启用 → 只读检查，不执行（即使能力齐备）
    cfg = _cfg(tmp_path / "c1", execution_enabled=False, executor=True)
    cfgp = tmp_path / "c1" / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    assert cli_main(["--config", str(cfgp), "run",
                     "使用纸浅，帮我做一个 mujoco 的稳定输出验证"]) == 0
    first = json.loads(capsys.readouterr().out)
    tid = first["task_id"]
    assert cli_main(["--config", str(cfgp), "worker-prod", "--once"]) == 0
    off = json.loads(capsys.readouterr().out)
    assert off["status"] == "ready_check" and off["started"] == 0
    assert off["fallback"] == "none"
    assert TaskStore(cfg.root).get_task(tid)["state"] == "awaiting_confirmation"
    # 2) 启用但能力不足（无 executor）→ 阻塞说明原因，不回退 toy
    cfg2 = _cfg(tmp_path / "c2", execution_enabled=True, executor=False)
    cfgp2 = tmp_path / "c2" / "cfg.json"
    cfgp2.write_text(json.dumps(cfg2.to_dict(), ensure_ascii=False),
                     encoding="utf-8")
    assert cli_main(["--config", str(cfgp2), "worker-prod", "--once"]) == 0
    blk = json.loads(capsys.readouterr().out)
    assert blk["status"] == "blocked" and blk["started"] == 0
    assert "NO_REAL_EXECUTION_CAPABILITY" in blk["code"]
    assert blk["fallback"] == "none"


def test_b_worker_prod_once_selection_order_no_starvation(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    # A：待确认→待授权（未发卡），应由值班推进但不占执行配额
    tid_a = _raw_task(store, cfg, "待批任务A")
    # S：已发布但签收 pending，值班 poll_signoff 不应阻塞后续任务
    tid_s, contract_s = _cf_task(store, cfg, "待签任务S", approve=True)
    _preload_accepted(tmp_path, store, tid_s, cand=_cand())
    svc_s = LS.LiveProductionService(cfg, contract=contract_s,
                                     evidence_root=ev)
    out_s = svc_s.run(tid_s)
    assert out_s["status"] == "accepted_signoff_pending"
    result_s_bytes = store.task_path(tid_s, "result", "result.json").read_bytes()
    # B：已批准 queued，必须在本 tick 真正执行（不被 A/S 饿死）
    tid_b, _ = _cf_task(store, cfg, "已批准任务B", approve=True)
    _preload_accepted(tmp_path, store, tid_b)
    worker = ProductionWorker(cfg, store=store)
    tick = worker.run_prod_tick()
    assert tick["started"] == 1
    assert store.get_task(tid_b)["state"] == "delivered"
    assert store.get_task(tid_b)["result_status"] == "success"
    # A 已由值班发卡/推进；S 仍 pending 且结果字节未改
    assert store.get_task(tid_a)["state"] == "awaiting_authorization"
    gate1_a = [c for c in gw.cards
               if c["card_kind"] == "gate1" and c["task_id"] == tid_a]
    assert len(gate1_a) == 1
    assert any(x.get("task_id") == tid_a and
               x.get("status") == "waiting_gate1_callback"
               for x in tick["housekeeping"]["gate1"])
    assert any(x.get("task_id") == tid_s for x in tick["housekeeping"]["signoff"])
    assert store.task_path(tid_s, "result", "result.json").read_bytes() == \
        result_s_bytes
    assert store.get_task(tid_s)["state"] == "delivered"
    cstore.close()


def test_b_worker_prod_once_at_most_one_execution_fifo(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    tids = []
    for i in (1, 2):
        tid, _ = _cf_task(store, cfg, f"队列任务{i}", approve=True)
        _preload_accepted(tmp_path, store, tid)
        tids.append(tid)
    worker = ProductionWorker(cfg, store=store)
    t1 = worker.run_prod_tick()
    assert t1["started"] == 1
    states1 = [store.get_task(t)["state"] for t in tids]
    assert states1.count("delivered") == 1
    assert states1.count("queued") == 1
    t2 = worker.run_prod_tick()
    assert t2["started"] == 1
    states2 = [store.get_task(t)["state"] for t in tids]
    assert states2 == ["delivered", "delivered"]
    # 第三次无队列任务：不再执行
    t3 = worker.run_prod_tick()
    assert t3["started"] == 0 and t3["results"] == []
    cstore.close()


def test_b_worker_reconcile_first_alive_not_touched(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    tid_e, _ = _cf_task(store, cfg, "原进程仍活任务E", approve=True)
    old = store.acquire_execution_slot(tid_e, "worker-old", 1, now_ms=1)
    assert old is not None
    tid_f, _ = _cf_task(store, cfg, "已批准任务F", approve=True)
    _preload_accepted(tmp_path, store, tid_f)
    worker = ProductionWorker(
        cfg, store=store,
        probe_fn=lambda task: {"process_alive": True,
                               "container_running": False})
    tick = worker.run_prod_tick()
    assert any(r.get("task_id") == tid_e and
               r.get("action") == "wait_alive" for r in tick["reconciled"])
    cur_e = store.get_task(tid_e)
    assert cur_e["state"] == "running"
    assert cur_e["lease_owner"] == "worker-old"
    # 原进程活着的任务不接管；其过期槽仍保守挡住新执行（单槽不双跑）
    assert tick["started"] == 0
    assert store.get_task(tid_f)["state"] == "queued"
    assert any(r.get("task_id") == tid_f and not r.get("started")
               and r.get("reason") == "global_slot_busy_or_lease"
               for r in tick["results"])
    cstore.close()


def test_b_worker_loop_drives_pending_signoff_across_restart(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    _seed_kb(tmp_path)
    cand = _cand()
    tid, contract = _cf_task(store, cfg, "发布后由循环续签收", approve=True)
    _preload_accepted(tmp_path, store, tid, cand=cand)
    svc = LS.LiveProductionService(cfg, contract=contract, evidence_root=ev)
    out = svc.run(tid)
    assert out["status"] == "accepted_signoff_pending"
    result_bytes = store.task_path(tid, "result", "result.json").read_bytes()
    signoff_card_n = len([c for c in gw.cards if c["card_kind"] == "t6_item"])
    assert signoff_card_n == 1
    # 回调到达后“重启”：新 worker 实例的循环 tick 自动续办签收
    rec = next(c for c in gw.cards if c["card_kind"] == "t6_item")
    pub_cand = store.read_result(tid)["candidates"][0]
    res_cb = cstore.handle_callback(
        {"product": PRODUCT_MARKER, "card_kind": "t6_item",
         "task_id": rec["task_id"], "card_version": 1,
         "candidate_id": pub_cand["id"],
         "candidate_version_digest": pub_cand["candidate_version_digest"],
         "action": "approve_kb_item", "callback_id": "cb-loop-sign",
         "expires_at_ms": 10**15},
        "", cfg.human_approver_id, rec["message_id"], "oc",
        expected_operator=cfg.human_approver_id, now_ms=2000)
    assert res_cb["ok"]
    worker2 = ProductionWorker(cfg)  # 新进程语义：独立 store/owner
    summary = worker2.run_prod_loop(max_ticks=2, poll_s=0.01)
    assert summary["ticks"] == 2
    state = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert state["status"] == "completed"
    assert "error" not in state["kb_write"]
    assert state["kb_write"]["approved"] == ["C1"]
    versions = sorted(p.name for p in (
        tmp_path / "data" / "product" / "versions").iterdir())
    assert versions == ["v0001", "v0002"]
    assert store.task_path(tid, "result", "result.json").read_bytes() == \
        result_bytes
    assert len([c for c in gw.cards if c["card_kind"] == "t6_item"]) == \
        signoff_card_n
    # 再次“重启”循环：不重发卡、不重复写库
    worker3 = ProductionWorker(cfg)
    worker3.run_prod_tick()
    assert sorted(p.name for p in (
        tmp_path / "data" / "product" / "versions").iterdir()) == \
        ["v0001", "v0002"]
    assert len([c for c in gw.cards if c["card_kind"] == "t6_item"]) == \
        signoff_card_n
    cstore.close()


def test_b_worker_prod_cli_once_and_revision_and_no_live_main(
        tmp_path, monkeypatch, capsys):
    assert not hasattr(LS, "main")
    cfg = _cfg(tmp_path, execution_enabled=True, executor=True)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    tid, _ = _cf_task(store, cfg, "后台一次性执行", approve=True)
    _preload_accepted(tmp_path, store, tid, cand=_cand())
    assert cli_main(["--config", str(cfgp), "worker-prod", "--once"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "worker_once" and out["started"] == 1
    assert out["execution_enabled"] is True
    assert store.get_task(tid)["state"] == "delivered"
    # P1：cli revision 已停用，对 delivered 任务 fail-closed 拒绝且不改状态；
    # 恢复路径改为 cli retry 显式关联新任务（见 W1/W6 回归）。
    assert cli_main(["--config", str(cfgp), "revision", tid,
                     "--reason", "test-rev"]) == 2
    rev = json.loads(capsys.readouterr().out)
    assert rev["error"] == "REVISION_DISABLED_USE_RETRY"
    assert "cli retry" in rev["detail"]
    assert store.get_task(tid)["state"] == "delivered"
    cstore.close()


def _tick_click_signoff(cstore, cfg, card, cb_id):
    exp = card["expected"]
    out = cstore.handle_callback(
        {"product": PRODUCT_MARKER, "card_kind": "t6_item",
         "task_id": card["task_id"], "card_version": 1,
         "candidate_id": exp["candidate_id"],
         "candidate_version_digest": exp["candidate_version_digest"],
         "action": "approve_kb_item", "callback_id": cb_id,
         "expires_at_ms": 10**15},
        "", cfg.human_approver_id, card["message_id"], "oc",
        expected_operator=cfg.human_approver_id, now_ms=2000)
    assert out["ok"], out


def test_b_worker_tick_revision_sends_v2_signoff_card_and_writes(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    _seed_kb(tmp_path)
    tid, _ = _cf_task(store, cfg, "值班 revision 签收", approve=True)
    _preload_accepted(tmp_path, store, tid, cand=_cand())
    worker = ProductionWorker(cfg, store=store)
    t1 = worker.run_prod_tick()
    assert t1["started"] == 1
    t6 = [c for c in gw.cards if c["card_kind"] == "t6_item"]
    assert len(t6) == 1
    _tick_click_signoff(cstore, cfg, t6[0], "cb-v1-a")
    worker.run_prod_tick()
    st1 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert st1["status"] == "completed"
    versions_dir = tmp_path / "data" / "product" / "versions"
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    ack1 = len([c for c in gw.cards if c["card_kind"] == "result_ack"])
    # revision → 新结果 v2
    LS.open_task_revision(cfg, tid, evidence_root=ev, reason="rev-v2")
    cand2 = _cand()
    cand2["content"] = "# c1\n\nv2 body unique\n"
    cand2["candidate_version_digest"] = "c" * 64
    _preload_accepted(tmp_path, store, tid, cand=cand2)
    t3 = worker.run_prod_tick()
    assert t3["started"] == 1, t3
    t6_all = [c for c in gw.cards if c["card_kind"] == "t6_item"]
    assert len(t6_all) == 2, "revision 后必须发 v2 签收卡"
    assert len([c for c in gw.cards
                if c["card_kind"] == "result_ack"]) == ack1 + 1
    _tick_click_signoff(cstore, cfg, t6_all[-1], "cb-v2-a")
    t4 = worker.run_prod_tick()
    assert t4["started"] == 0
    st2 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert st2["status"] == "completed", st2
    assert "error" not in st2["kb_write"], st2["kb_write"]
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002", "v0003"]
    cstore.close()


def test_b_worker_tick_retries_write_failed_signoff(tmp_path, monkeypatch):
    from orchestrator.product.errors import ProductError
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    _seed_kb(tmp_path)
    tid, _ = _cf_task(store, cfg, "值班补写签收失败", approve=True)
    _preload_accepted(tmp_path, store, tid, cand=_cand())
    worker = ProductionWorker(cfg, store=store)
    assert worker.run_prod_tick()["started"] == 1
    t6 = [c for c in gw.cards if c["card_kind"] == "t6_item"]
    assert len(t6) == 1
    _tick_click_signoff(cstore, cfg, t6[0], "cb-fail-a")
    real = LS.LiveProductionService._write_candidates_to_kb
    calls = {"n": 0}

    def flaky(self, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProductError("TRANSIENT_WRITE", "tick injected")
        return real(self, *a, **kw)

    monkeypatch.setattr(LS.LiveProductionService,
                        "_write_candidates_to_kb", flaky)
    t2 = worker.run_prod_tick()
    assert t2["started"] == 0
    st1 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert st1["status"] == "write_failed" and \
        st1["last_error"]["code"] == "TRANSIENT_WRITE"
    assert len([c for c in gw.cards if c["card_kind"] == "t6_item"]) == 1
    t3 = worker.run_prod_tick()
    assert t3["started"] == 0
    st2 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert st2["status"] == "completed", st2
    assert "error" not in st2["kb_write"]
    versions_dir = tmp_path / "data" / "product" / "versions"
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    assert len([c for c in gw.cards if c["card_kind"] == "t6_item"]) == 1
    cstore.close()


def test_b_worker_tick_stale_completed_signoff_state_still_sends_v2_cards(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    _seed_kb(tmp_path)
    tid, _ = _cf_task(store, cfg, "旧 completed 状态不短路 v2", approve=True)
    _preload_accepted(tmp_path, store, tid, cand=_cand())
    worker = ProductionWorker(cfg, store=store)
    assert worker.run_prod_tick()["started"] == 1
    t6 = [c for c in gw.cards if c["card_kind"] == "t6_item"]
    _tick_click_signoff(cstore, cfg, t6[0], "cb-v1-b")
    worker.run_prod_tick()
    st1 = json.loads(store.task_path(
        tid, "state", "signoff_state.json").read_text(encoding="utf-8"))
    assert st1["status"] == "completed"
    ack1 = len([c for c in gw.cards if c["card_kind"] == "result_ack"])
    # 模拟 revision 后新结果已发布但尚未发 v2 卡（旧完成状态仍在）
    LS.open_task_revision(cfg, tid, evidence_root=ev, reason="stale-state")
    cand = _cand()
    cand["content"] = "# c1\n\nv3 body\n"
    cand["qualification"] = "合成限定"
    cand["candidate_version_digest"] = "e" * 64
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "delivery_format_version": 2, "status": "accepted",
           "answer": "v2答案", "qualification": "合成限定",
           "candidates": [cand],
           "media": [], "signoff": {"required": True, "status": "pending"}}
    slot = store.acquire_execution_slot(tid, "w", 60)
    store.fenced_publish(tid, "w", int(slot["lease_generation"]), doc,
                         "success")
    tick = worker.run_prod_tick()
    assert len([c for c in gw.cards if c["card_kind"] == "t6_item"]) == 2
    assert len([c for c in gw.cards
                if c["card_kind"] == "result_ack"]) == ack1 + 1, tick
    cstore.close()


def _old_main_result_doc(tid, *, signoff_required=True, answer="旧答案"):
    cand = {"id": "C1", "kind": "doc", "title": "旧候选", "problem": "p",
            "approach": "a", "applicable_conditions": "cond",
            "failed_attempts": "无", "limitations": "l",
            "content": "# c1\n\nold main body\n", "entry": "", "files": [],
            "evidence_refs": [], "candidate_version_digest": "b" * 64}
    return {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
            "engine_version": "main-81db72c", "status": "accepted",
            "answer": answer, "headline": "旧结论", "key_values": {},
            "checks": [], "limits": [], "unknowns": [], "rerun_entry": "",
            "media": [], "candidates": [cand], "kb_usage": [],
            "signoff": {"required": bool(signoff_required),
                        "status": "pending"},
            "finalized_utc": "2026-12-23T00:00:00Z"}


def _publish_old_delivered(store, tid, doc):
    slot = store.acquire_execution_slot(tid, "w", 60)
    store.fenced_publish(tid, "w", int(slot["lease_generation"]), doc,
                         "success")


def _old_result_key(store, tid, doc):
    digest = LS._sha_text(LS._canon({
        "task_id": tid, "status": doc.get("status"),
        "answer": doc.get("answer", ""),
        "candidates": [c.get("id") for c in (doc.get("candidates") or [])],
        "media": [m.get("sha256") for m in (doc.get("media") or [])]}))
    task = store.get_task(tid)
    ekey = TaskStore.effect_key(tid, int(task.get("version", 1)),
                                "result_card-attempt-1", digest)
    return ekey, digest


def _old_completed_state(tid, *, digest="b" * 64, include_digest=True):
    dec = {"callback_id": "cb-old-sign", "action": "approve_kb_item",
           "approved": True, "kb_state": "已签收，待入库",
           "operator_open_id": "human:owner", "human_notes": "",
           "received_at_ms": 1000}
    if include_digest:
        dec["candidate_version_digest"] = digest
    return {"schema": "simpraxis.product.signoff_state.v1", "task_id": tid,
            "required": True, "status": "completed", "decisions": {"C1": dec},
            "approved": ["C1"], "declined": [],
            "kb_write": {"approved": ["C1"], "declined": [],
                         "receipts": [{"version": "v0002"}]},
            "updated_utc": "2026-12-23T00:00:00Z"}


def _write_live_state(store, tid, result_card_status):
    p = store.task_path(tid, "state", "live_service_state.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "schema": "simpraxis.product.live_service_state.v1",
        "task_id": tid, "result_card_sent": {"status": result_card_status}},
        ensure_ascii=False), encoding="utf-8")


def test_b_worker_upgrade_old_sent_result_and_completed_signoff_no_resend(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    _seed_kb(tmp_path)
    tid, _ = _cf_task(store, cfg, "旧版已发结果与已完成签收", approve=True)
    doc = _old_main_result_doc(tid)
    ekey, _ = _old_result_key(store, tid, doc)
    store.reserve_effect(tid, ekey, "result_card",
                         payload={"attempt": 1})
    store.confirm_effect(tid, ekey, detail={
        "outcome": "sent", "attempt": 1,
        "result": {"status": "sent", "attempt": 1,
                   "card_sent": {"ok": True}, "images_uploaded": 0,
                   "video_send": None, "expires_at_ms": 10**15}})
    _write_live_state(store, tid, "sent")
    _publish_old_delivered(store, tid, doc)
    store.task_path(tid, "state", "signoff_state.json").write_text(
        json.dumps(_old_completed_state(tid), ensure_ascii=False),
        encoding="utf-8")
    versions_dir = tmp_path / "data" / "product" / "versions"
    worker = ProductionWorker(cfg, store=store)
    for _ in range(2):
        tick = worker.run_prod_tick()
        assert tick["started"] == 0
        assert not [x for x in tick["housekeeping"]["notify"]
                    if x.get("task_id") == tid], tick["housekeeping"]
    assert [c for c in gw.cards if c["card_kind"] == "result_ack"] == []
    assert [c for c in gw.cards if c["card_kind"] == "t6_item"] == []
    assert sorted(p.name for p in versions_dir.iterdir()) == ["v0001"]
    assert not store.task_path(
        tid, "state", "signoff_archives").exists()
    # 直接调用也不能按新公式重发旧结果卡（需显式 delivery fence）
    svc = worker._live_service_for_task(store.get_task(tid))
    leased = store.acquire_delivery_fence(tid, "test-direct-notify", 60)
    assert leased is not None
    gen_n = int(leased["lease_generation"])
    try:
        res = svc.notify_result(tid, fence=("delivery", "test-direct-notify", gen_n))
    finally:
        store.release_delivery_fence(tid, "test-direct-notify", gen_n)
    assert res.get("skipped") is True, res
    assert [c for c in gw.cards if c["card_kind"] == "result_ack"] == []
    cstore.close()


def test_b_worker_upgrade_old_completed_no_digest_treated_completed(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    _seed_kb(tmp_path)
    tid, _ = _cf_task(store, cfg, "旧版完成但无摘要", approve=True)
    doc = _old_main_result_doc(tid)
    ekey, _ = _old_result_key(store, tid, doc)
    store.reserve_effect(tid, ekey, "result_card", payload={"attempt": 1})
    store.confirm_effect(tid, ekey, detail={
        "outcome": "sent", "attempt": 1,
        "result": {"status": "sent", "attempt": 1,
                   "card_sent": {"ok": True}, "images_uploaded": 0,
                   "video_send": None, "expires_at_ms": 10**15}})
    _write_live_state(store, tid, "sent")
    _publish_old_delivered(store, tid, doc)
    st = _old_completed_state(tid, include_digest=False)
    st["decisions"] = {}
    store.task_path(tid, "state", "signoff_state.json").write_text(
        json.dumps(st, ensure_ascii=False), encoding="utf-8")
    worker = ProductionWorker(cfg, store=store)
    for _ in range(2):
        tick = worker.run_prod_tick()
        assert tick["started"] == 0
    assert gw.cards == []
    assert not store.task_path(
        tid, "state", "signoff_archives").exists()
    cstore.close()


def test_b_worker_upgrade_old_failed_notify_still_retried(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    _seed_kb(tmp_path)
    tid, _ = _cf_task(store, cfg, "旧版失败结果卡补发", approve=True)
    doc = _old_main_result_doc(tid, signoff_required=False)
    ekey, _ = _old_result_key(store, tid, doc)
    store.reserve_effect(tid, ekey, "result_card", payload={"attempt": 1})
    store.confirm_effect(tid, ekey, detail={
        "outcome": "failed", "attempt": 1, "error": "SEND_FAILED",
        "result": {"status": "failed", "attempt": 1, "error": "SEND_FAILED",
                   "card_sent": {"ok": False, "error": "SEND_FAILED"}}})
    _write_live_state(store, tid, "failed")
    _publish_old_delivered(store, tid, doc)
    worker = ProductionWorker(cfg, store=store)
    tick = worker.run_prod_tick()
    assert tick["started"] == 0
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"]) == 1
    assert [x for x in tick["housekeeping"]["notify"]
            if x.get("task_id") == tid]
    st = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert st["result_card_sent"]["status"] == "sent"
    cstore.close()


def test_b_worker_upgrade_old_pending_signoff_card_not_resent(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    _seed_kb(tmp_path)
    tid, _ = _cf_task(store, cfg, "旧版待签卡不重发", approve=True)
    doc = _old_main_result_doc(tid)
    ekey, _ = _old_result_key(store, tid, doc)
    store.reserve_effect(tid, ekey, "result_card", payload={"attempt": 1})
    store.confirm_effect(tid, ekey, detail={
        "outcome": "sent", "attempt": 1,
        "result": {"status": "sent", "attempt": 1,
                   "card_sent": {"ok": True}, "images_uploaded": 0,
                   "video_send": None, "expires_at_ms": 10**15}})
    _write_live_state(store, tid, "sent")
    _publish_old_delivered(store, tid, doc)
    store.task_path(tid, "state", "signoff_state.json").write_text(
        json.dumps({"schema": "simpraxis.product.signoff_state.v1",
                    "task_id": tid, "required": True, "status": "pending",
                    "decisions": {}, "approved": [], "declined": [],
                    "updated_utc": "2026-12-23T00:00:00Z"},
                   ensure_ascii=False), encoding="utf-8")
    mp = store.task_path(tid, "evidence", "signoff_cards.json")
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(json.dumps({"C1": {
        "card_task_id": f"signoff-{tid}-C1",
        "candidate_version_digest": "b" * 64,
        "sent": {"message_id": "old-main-msg"},
        "expires_at_ms": 10**15}}, ensure_ascii=False), encoding="utf-8")
    versions_dir = tmp_path / "data" / "product" / "versions"
    worker = ProductionWorker(cfg, store=store)
    for _ in range(2):
        tick = worker.run_prod_tick()
        assert tick["started"] == 0
    assert gw.cards == []
    assert sorted(p.name for p in versions_dir.iterdir()) == ["v0001"]
    assert not store.task_path(
        tid, "state", "signoff_archives").exists()
    cstore.close()
