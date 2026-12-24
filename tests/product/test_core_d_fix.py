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


# ---------------- F2：所有终态写结果、结案、结果卡一次；旧结果不重发 ----------------
def _f2_env(tmp_path, monkeypatch):
    from tests.product import test_core_b_worker as BW
    cfg = BW._cfg(tmp_path)
    ev, gw, cstore = BW._fake_channel(monkeypatch, cfg)
    store = TaskStore(cfg.root)
    return BW, cfg, store, ev, gw, cstore


def test_f2_terminal_states_all_send_result_card_once(tmp_path, monkeypatch):
    from orchestrator.product import live_service as LS
    from orchestrator.product import live_cards as LC
    from orchestrator.product.production import ProductionWorker
    BW, cfg, store, ev, gw, cstore = _f2_env(tmp_path, monkeypatch)
    worker = ProductionWorker(cfg, store=store)

    # 1) delivered/accepted：结果卡随执行发出一次；重复 tick 不重发；卡含失败类别/预算/证据
    tid_del, contract_del = BW._cf_task(store, cfg, "F2 delivered", approve=True)
    BW._preload_accepted(tmp_path, store, tid_del, cand=BW._cand())
    t1 = worker.run_prod_tick()
    assert t1["started"] == 1
    assert store.get_task(tid_del)["state"] == "delivered"
    cards = [c for c in gw.cards if c["card_kind"] == "result_ack"]
    assert len([c for c in cards if c["task_id"] == tid_del]) == 1
    card = next(c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid_del)
    worker.run_prod_tick()
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid_del]) == 1

    # 2) external_blocked：_publish_error 写结果、结案并立即发卡一次
    tid_ext, contract_ext = BW._cf_task(store, cfg, "F2 external_blocked", approve=True)
    slot = store.acquire_execution_slot(tid_ext, "f2-owner", 60)
    svc = LS.LiveProductionService(cfg, contract=contract_ext, evidence_root=ev)
    out = svc._publish_error(tid_ext, "f2-owner", int(slot["lease_generation"]),
                             {}, "DESIGN_SESSION_FAILED", "timeout")
    assert out["status"] == "blocked"
    assert out["result_card"]["status"] == "sent"
    assert store.get_task(tid_ext)["state"] == "delivered"
    assert store.get_task(tid_ext)["result_status"] == "external_blocked"
    assert store.read_result(tid_ext)["error_code"] == "DESIGN_SESSION_FAILED"
    worker.run_prod_tick()
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid_ext]) == 1

    # 3) blocked：deterministic_closeout 写结果/结案；值班补发且仅一次
    tid_blk, contract_blk = BW._cf_task(store, cfg, "F2 blocked", approve=True,
                                        track=2, toolchain=None)
    svc_blk = LS.LiveProductionService(cfg, contract=contract_blk, evidence_root=ev)
    close = svc_blk._deterministic_closeout(
        tid_blk, {"sessions": [], "active_seconds": 12.5, "repairs_used": 0},
        {"schema": "simpraxis.product.live_result.v1", "task_id": tid_blk,
         "status": "resource_exhausted", "detail": "SESSION_CAP"},
        "resource_exhausted", detail={"code": "BUDGET_STOP", "detail": "SESSION_CAP"})
    assert close["state"] == "blocked"
    assert store.read_result(tid_blk)["status"] == "resource_exhausted"
    worker.run_prod_tick()
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid_blk]) == 1
    worker.run_prod_tick()
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid_blk]) == 1

    # 4) failed（旧格式结果无卡）：终态仍发卡一次，重复不重发
    tid_fail, _ = BW._cf_task(store, cfg, "F2 failed", approve=True,
                              track=2, toolchain=None)
    doc_fail = {"schema": "simpraxis.product.live_result.v1",
                "task_id": tid_fail, "status": "failed",
                "error_code": "SESSION_FAILED", "detail": "boom",
                "answer": "", "candidates": [], "media": [],
                "sessions": [], "active_seconds": 3.0}
    slot_f = store.acquire_execution_slot(tid_fail, "f2-owner", 60)
    store.fenced_publish(tid_fail, "f2-owner", int(slot_f["lease_generation"]),
                         doc_fail, "negative")
    worker.run_prod_tick()
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid_fail]) == 1
    worker.run_prod_tick()
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid_fail]) == 1
    cstore.close()


def test_f2_result_card_text_has_failure_budget_evidence_and_old_no_resend(
        tmp_path, monkeypatch):
    from orchestrator.product import live_cards as LC
    from orchestrator.product.production import ProductionWorker
    from orchestrator.product.feishu_live import CallbackStore
    BW, cfg, store, ev, gw, cstore = _f2_env(tmp_path, monkeypatch)
    task = {"task_id": "t-f2", "version": 1, "statement": "合成"}
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": "t-f2",
           "status": "blocked", "error_code": "DESIGN_SESSION_FAILED",
           "detail": "timeout", "answer": "", "candidates": [], "media": [],
           "sessions": [{"session_id": "design-1"}], "active_seconds": 2406.45,
           "repairs_used": 0, "solve_attempts": 0}
    class _GW:
        def __init__(self):
            self.cards = []
        def send_product_card(self, card, **kw):
            self.cards.append(card); return {"message_id": "m", "chat_id": "c", "schema": "2.0"}
        def upload_image_file(self, p): return "k"
        def send_video_native(self, *a, **kw): return {"ok": True}
        def stop_ws(self): pass
        def close(self): pass
    gw2 = _GW()
    cb = CallbackStore(tmp_path / "f2cb.sqlite")
    evf2 = tmp_path / "evf2"; evf2.mkdir()
    LC.send_result_card(gw=gw2, cstore=cb, task=task, result_doc=doc,
                        image_paths=[], evidence_dir=evf2)
    text = json.dumps(gw2.cards[-1], ensure_ascii=False)
    assert "失败类别/终态" in text and "blocked" in text
    assert "DESIGN_SESSION_FAILED" in text and "timeout" in text
    assert "已花预算" in text and "2406.45" in text
    assert "证据位置" in text and "evidence/" in text and "/mnt/" not in text
    # 旧版已发结果：沿用旧摘要/不重发（C 批规则在 always-notify 下仍成立）
    tid_old, _ = BW._cf_task(store, cfg, "F2 old sent", approve=True)
    old_doc = BW._old_main_result_doc(tid_old)
    ekey, _ = BW._old_result_key(store, tid_old, old_doc)
    store.reserve_effect(tid_old, ekey, "result_card", payload={"attempt": 1})
    store.confirm_effect(tid_old, ekey, detail={
        "outcome": "sent", "attempt": 1,
        "result": {"status": "sent", "attempt": 1, "card_sent": {"ok": True},
                   "images_uploaded": 0, "video_send": None,
                   "expires_at_ms": 10**15}})
    BW._write_live_state(store, tid_old, "sent")
    BW._publish_old_delivered(store, tid_old, old_doc)
    worker = ProductionWorker(cfg, store=store)
    before = len([c for c in gw.cards if c["card_kind"] == "result_ack"
                  and c["task_id"] == tid_old])
    for _ in range(2):
        worker.run_prod_tick()
        assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                    and c["task_id"] == tid_old]) == before == 0
    cstore.close(); cb.close()


def test_f2_blocked_missing_result_synthesized_and_card_sent_once(
        tmp_path, monkeypatch):
    from orchestrator.product.production import ProductionWorker
    BW, cfg, store, ev, gw, cstore = _f2_env(tmp_path, monkeypatch)
    tid, _ = BW._cf_task(store, cfg, "F2 missing result blocked", approve=True,
                         track=2, toolchain=None)
    # 模拟历史 blocked 无 result 的终态（如旧版在途阻断）
    store._transition(tid, "blocked", kind="test_blocked",
                      detail={"code": "TRANSIENT_BLOCK", "detail": "legacy"},
                      allowed_from=("queued",))
    assert store.read_result(tid) is None
    worker = ProductionWorker(cfg, store=store)
    worker.run_prod_tick()
    doc = store.read_result(tid)
    assert doc is not None and doc["status"] == "blocked"
    assert doc["error_code"] == "TRANSIENT_BLOCK"
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid]) == 1
    worker.run_prod_tick()
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"
                and c["task_id"] == tid]) == 1
    cstore.close()
