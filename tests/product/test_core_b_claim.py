"""Core B 验收十类行为与行为表映射（全部走同一 worker-prod 领取入口）。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from orchestrator.product import contract_form as CF
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product.cli import main as cli_main
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.feishu_live import PRODUCT_MARKER, CallbackStore
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload)
from orchestrator.product.modes import (
    assert_production_task, claim_root_mode)
from orchestrator.product.production import ProductionWorker
from orchestrator.product.task_store import TaskStore
from tests.product.test_core_b_worker import (
    _FakeGateway, _cand, _cf_task, _cfg, _fake_channel, _frozen,
    _preload_accepted, _raw_task, _seed_kb)


def _approve_card(cstore, cfg, gw, tid, *, action="approve",
                  bound_override=None, callback_id=None, now_ms=None,
                  feedback="同意"):
    rec = next(c for c in gw.cards
               if c["card_kind"] == "gate1" and c["task_id"] == tid)
    card = cstore.card(tid, "gate1")
    digest = (bound_override if bound_override is not None
              else rec["expected"]["bound_digest"])
    return cstore.handle_callback(
        {"product": PRODUCT_MARKER, "card_kind": "gate1",
         "task_id": tid, "card_version": card["card_version"],
         "bound_digest": digest, "action": action,
         "callback_id": callback_id or f"cb-{tid}",
         "expires_at_ms": card["expires_at_ms"]},
        feedback, cfg.human_approver_id, rec["message_id"], "oc",
        expected_operator=cfg.human_approver_id, now_ms=now_ms)


def test_b_modes_roots_and_admission_guards(tmp_path):
    cfg = _cfg(tmp_path)
    assert claim_root_mode(cfg.root, "production") == "production"
    with pytest.raises(ProductError) as ei:
        claim_root_mode(cfg.root, "demo")
    assert ei.value.code == "ROOT_MODE_CONFLICT"
    with pytest.raises(ProductError) as e2:
        ProductConfig(root=tmp_path / "p2", track1_bank=cfg.track1_bank,
                      track2_bank=cfg.track2_bank, run_mode="production",
                      bank_mode="sample").validate()
    assert e2.value.code == "PRODUCTION_REJECTS_SAMPLE_BANK"
    store = TaskStore(cfg.root)
    tid = _raw_task(store, cfg, "模式准入测试")
    store.confirm_task(tid)
    req = create_gate1_request(
        store, tid, checklist=["清单"], environment={"mode": "production"},
        external_contact_scope=["provider only"], media_scope=["report"])
    r = apply_decision(
        store, tid,
        fixture_payload(task_id=tid, bound_digest=req.bound_digest,
                        expires_at_ms=10**15,
                        approver_id=cfg.human_approver_id,
                        source="fixture_human", nonce="fx-1"),
        config=cfg, now_ms=1000)
    assert not r.ok and r.code == "PRODUCTION_FIXTURE_APPROVAL_FORBIDDEN"
    assert store.get_task(tid)["state"] == "awaiting_authorization"
    toy = {"task_id": "pt-000000000000",
           "environment": {"mode": "toy"}, "title": "toy",
           "statement": "toy task 平方和", "submission_key": "toy:1"}
    with pytest.raises(ProductError) as e3:
        assert_production_task(toy)
    assert e3.value.code == "PRODUCTION_REJECTS_TOY"


def test_b_cli_submit_idempotent_and_mode_separation(tmp_path, capsys):
    cfg = _cfg(tmp_path, executor=True)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    goal = "使用纸浅，帮我做一个 mujoco 的稳定输出验证"
    assert cli_main(["--config", str(cfgp), "run", goal, "--clause", "条款一：可测", "--clause", "条款二：真实证据", "--clause", "条款三：可复跑"]) == 0
    o1 = json.loads(capsys.readouterr().out)
    assert o1["status"] == "accepted" and o1["run_mode"] == "production"
    assert cli_main(["--config", str(cfgp), "run", goal, "--clause", "条款一：可测", "--clause", "条款二：真实证据", "--clause", "条款三：可复跑"]) == 0
    o2 = json.loads(capsys.readouterr().out)
    assert o2["task_id"] == o1["task_id"] and o2["created"] is False
    # 未启用执行：worker-prod 只读检查，不改变任务状态
    assert cli_main(["--config", str(cfgp), "worker-prod", "--once"]) == 0
    blocked = json.loads(capsys.readouterr().out)
    assert blocked["status"] == "ready_check" and blocked["started"] == 0
    assert blocked["fallback"] == "none"
    store = TaskStore(cfg.root)
    assert store.get_task(o1["task_id"])["state"] == "awaiting_confirmation"
    # 生产配置不得走演示 worker / toy-e2e
    assert cli_main(["--config", str(cfgp), "worker", "--once"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "RUN_MODE_MISMATCH"
    assert cli_main(["--config", str(cfgp), "toy-e2e",
                     "--sandbox", str(tmp_path / "sb")]) == 2
    capsys.readouterr()
    # 演示配置不得升格 worker-prod
    demo = ProductConfig(root=tmp_path / "demo_root", track1_bank=cfg.track1_bank,
                         track2_bank=cfg.track2_bank)
    dp = tmp_path / "demo.json"
    dp.write_text(json.dumps(demo.to_dict(), ensure_ascii=False),
                  encoding="utf-8")
    assert cli_main(["--config", str(dp), "worker-prod", "--once"]) == 2
    err2 = json.loads(capsys.readouterr().out)
    assert err2["error"] == "PRODUCTION_CONFIG_REQUIRED"


def test_b_gate1_rejection_codes(tmp_path):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    codes = []
    for i in range(6):
        tid = _raw_task(store, cfg, f"Gate1拒码{i}")
        store.confirm_task(tid)
        req = create_gate1_request(
            store, tid, checklist=["清单"],
            environment={"mode": "production"},
            external_contact_scope=["provider only"],
            media_scope=["report"])
        payload = fixture_payload(
            task_id=tid, bound_digest=req.bound_digest,
            expires_at_ms=10**15, approver_id=cfg.human_approver_id,
            source="human_card", nonce=f"n-{i}")
        if i == 0:
            payload.pop("task_id")
        elif i == 1:
            payload["task_id"] = "pt-000000000000"
        elif i == 2:
            payload["approver_id"] = "human:other"
        elif i == 3:
            payload["expires_at_ms"] = 999
        elif i == 4:
            payload["bound_digest"] = "0" * 64
        else:
            payload = "批准"
        r = apply_decision(store, tid, payload, config=cfg, now_ms=1000)
        assert not r.ok
        codes.append(r.code)
    assert codes == ["TASK_MISMATCH", "TASK_MISMATCH",
                     "UNAUTHORIZED_APPROVER", "APPROVAL_EXPIRED",
                     "BINDING_DIGEST_MISMATCH", "BAD_PAYLOAD"]


def test_b_accept_01_ready_unauthorized_zero_boundary_calls(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    tid = _raw_task(store, cfg, "就绪未授权")
    calls = []
    monkeypatch.setattr(
        LS.LiveProductionService, "run",
        lambda self, task_id, **kw: calls.append(("run", task_id)) or
        {"status": "should_not_run"})
    worker = ProductionWorker(cfg, store=store)
    tick = worker.run_prod_tick()
    assert tick["started"] == 0
    assert calls == []
    assert store.get_task(tid)["state"] == "awaiting_authorization"
    assert len([c for c in gw.cards
                if c["card_kind"] == "gate1" and c["task_id"] == tid]) == 1
    cstore.close()


def test_b_accept_02_gate1_callback_protocol(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    calls = []
    monkeypatch.setattr(
        LS.LiveProductionService, "run",
        lambda self, task_id, **kw: calls.append(task_id) or
        {"status": "stub_started"})
    worker = ProductionWorker(cfg, store=store)
    # 三个待批任务：拒绝缺理由 / 摘要不符 / 过期均零执行
    tids = []
    for i, bad in enumerate(("reject", "digest", "expired")):
        tid = _raw_task(store, cfg, f"待批回调{i}")
        tids.append(tid)
    worker.run_prod_tick()
    for i, tid in enumerate(tids):
        kind = ("reject", "digest", "expired")[i]
        if kind == "reject":
            r = _approve_card(cstore, cfg, gw, tid, action="reject",
                              feedback="")
            assert not r["ok"] and r["code"] == "REJECT_NOTES_REQUIRED"
        elif kind == "digest":
            r = _approve_card(cstore, cfg, gw, tid,
                              bound_override="0" * 64)
            assert not r["ok"] and r["code"] == "BINDING_DIGEST_MISMATCH"
        else:
            card = cstore.card(tid, "gate1")
            r = _approve_card(cstore, cfg, gw, tid,
                              now_ms=card["expires_at_ms"] + 1)
            assert not r["ok"] and r["code"] == "CALLBACK_EXPIRED"
        assert store.get_task(tid)["state"] == "awaiting_authorization"
    worker.run_prod_tick()
    assert calls == []
    # 真人批准回调后，下一 tick 才进入执行边界
    r_ok = _approve_card(cstore, cfg, gw, tids[0], callback_id="cb-ok")
    assert r_ok["ok"] and r_ok["action"] == "approve"
    tick = worker.run_prod_tick()
    assert tick["started"] == 1 and calls == [tids[0]]
    cstore.close()


def test_b_accept_03_single_claim_order(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    tid = _raw_task(store, cfg, "单次领取顺序", track=2, toolchain=None)
    worker = ProductionWorker(cfg, store=store)
    worker.run_prod_tick()  # 确认+写契约+发 Gate1 卡
    r = _approve_card(cstore, cfg, gw, tid, callback_id="cb-order")
    assert r["ok"]
    order: list[str] = []

    def fake_checks(self, tid_, dout):
        return ({"schema": "simpraxis.product.l3_acceptance_design.v1",
                 "public_contract": {"requirements": []}, "criteria": [],
                 "hidden_inputs": {}}, {})

    def fake_freeze(self, tid_, st_, dout, plan):
        frozen = self.store.task_path(tid_, "state", "l3_frozen")
        frozen.mkdir(parents=True, exist_ok=True)
        (frozen / "public_contract.json").write_text(json.dumps({
            "schema": "simpraxis.product.public_contract.v1",
            "task_id": tid_, "public_contract": {
                "episode_plan": {"no_episodes": True,
                                 "reason": "synthetic claim order test"}},
            "criteria": []}), encoding="utf-8")
        return {"schema": "simpraxis.product.l3_freeze.v1",
                "task_id": tid_, "freeze_digest": "f" * 64,
                "controls_passed": True}

    def fake_session(self, tid_, st_, *, phase, workspace, **kw):
        if phase == "design":
            order.append("design")
            return {"ok": True, "rc": 0, "timed_out": False,
                    "elapsed_s": 0.1, "watchdog": {}, "proxy_stats": {},
                    "cleanup": {}, "error": "", "transcript": "d"}
        order.append("solve")
        ws = Path(workspace)
        (ws / "records").mkdir(parents=True, exist_ok=True)
        (ws / "records" / "episodes.jsonl").write_text("", encoding="utf-8")
        (ws / "records" / "NO_EPISODES.md").write_text(
            "synthetic\n", encoding="utf-8")
        (ws / "result_summary.json").write_text(json.dumps({
            "schema": "simpraxis.product.result_summary.v2",
            "answer": "合成答案", "limits": [], "unknowns": [],
            "rerun_entry": "echo ok", "media": [], "candidates": [],
            "kb_usage": [], "claims": []}, ensure_ascii=False),
            encoding="utf-8")
        return {"ok": True, "rc": 0, "timed_out": False, "elapsed_s": 0.1,
                "watchdog": {}, "proxy_stats": {}, "cleanup": {},
                "error": "", "transcript": "s"}

    def fake_verify(**kw):
        order.append("verify")
        return {"accepted": True, "verdict": "success", "checks": []}

    orig_publish = LS.LiveProductionService._publish

    def rec_publish(self, *a, **kw):
        order.append("publish")
        return orig_publish(self, *a, **kw)

    monkeypatch.setattr(LS.LiveProductionService, "_design_schema_checks",
                        fake_checks)
    monkeypatch.setattr(LS.LiveProductionService, "_freeze_design",
                        fake_freeze)
    monkeypatch.setattr(LS.LiveProductionService, "_run_session",
                        fake_session)
    monkeypatch.setattr(LS, "run_verifier_container", fake_verify)
    monkeypatch.setattr(LS.LiveProductionService, "_publish", rec_publish)
    tick = worker.run_prod_tick()
    assert tick["started"] == 1
    assert order == ["design", "solve", "verify", "publish"]
    t = store.get_task(tid)
    assert t["state"] == "delivered" and t["result_status"] == "success"
    assert store.read_result(tid)["answer"] == "合成答案"
    cstore.close()


def _run_driver(tmp_path: Path, cfg: ProductConfig, driver: str,
                args: list[str], timeout: int = 60):
    env = dict(os.environ)
    env.pop("http_proxy", None)
    env.pop("https_proxy", None)
    env.pop("HTTP_PROXY", None)
    env.pop("HTTPS_PROXY", None)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["SIMPRAXIS_USE_PROXY"] = "0"
    return subprocess.Popen(
        [sys.executable, "-c", driver, *args], cwd=env["PYTHONPATH"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)


def test_b_accept_04_concurrent_claim_two_processes(tmp_path):
    cfg = _cfg(tmp_path)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    store = TaskStore(cfg.root)
    tid, _ = _cf_task(store, cfg, "并发抢占任务", approve=True, track=2,
                      toolchain=None)
    _preload_accepted(tmp_path, store, tid)
    store.close()
    driver = r'''
import json, sys, time
from orchestrator.product.config import ProductConfig
from orchestrator.product.production import ProductionWorker
from orchestrator.product import live_service as LS
_orig = LS.LiveProductionService._publish
def slow(self, *a, **kw):
    time.sleep(1.0)
    return _orig(self, *a, **kw)
LS.LiveProductionService._publish = slow
cfg = ProductConfig.from_file(sys.argv[1])
w = ProductionWorker(cfg, owner=sys.argv[2])
out = w.run_prod_tick()
print(json.dumps({"started": out["started"]}))
'''
    p1 = _run_driver(tmp_path, cfg, driver,
                     [str(cfgp), f"prod-{os.getpid()}-race-a"])
    p2 = _run_driver(tmp_path, cfg, driver,
                     [str(cfgp), f"prod-{os.getpid()}-race-b"])
    outs = []
    for p in (p1, p2):
        so, se = p.communicate(timeout=60)
        assert p.returncode == 0, se[-800:]
        outs.append(json.loads(so.strip().splitlines()[-1]))
        p.wait(timeout=10)
    assert sum(o["started"] for o in outs) == 1
    st = TaskStore(cfg.root)
    assert st.get_task(tid)["state"] == "delivered"
    assert st.get_task(tid)["result_status"] == "success"
    st.close()


def test_b_accept_05_foreground_exit_background_continues(tmp_path):
    cfg = _cfg(tmp_path)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    store = TaskStore(cfg.root)
    tid, _ = _cf_task(store, cfg, "前台退出后台续跑", approve=True, track=2,
                      toolchain=None)
    _preload_accepted(tmp_path, store, tid)
    store.close()  # 模拟前台提交终端退出
    driver = r'''
import json, sys
from orchestrator.product.config import ProductConfig
from orchestrator.product.production import ProductionWorker
cfg = ProductConfig.from_file(sys.argv[1])
w = ProductionWorker(cfg, owner=sys.argv[2])
out = w.run_prod_tick()
print(json.dumps({"started": out["started"]}))
'''
    p = _run_driver(tmp_path, cfg, driver,
                    [str(cfgp), f"prod-{os.getpid()}-bg"])
    so, se = p.communicate(timeout=60)
    assert p.returncode == 0, se[-800:]
    p.wait(timeout=10)
    assert json.loads(so.strip().splitlines()[-1])["started"] == 1
    st = TaskStore(cfg.root)
    assert st.get_task(tid)["state"] == "delivered"
    assert st.get_task(tid)["result_status"] == "success"
    st.close()


def test_b_accept_06_cancel_no_new_session(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    calls = []
    monkeypatch.setattr(
        LS.LiveProductionService, "run",
        lambda self, task_id, **kw: calls.append(task_id) or {"status": "x"})
    tid1, _ = _cf_task(store, cfg, "取消已排队任务", approve=True)
    store.cancel_task(tid1, "用户取消")
    assert store.get_task(tid1)["state"] == "cancelled"
    assert store.get_task(tid1)["result_status"] == "user_cancelled"
    # 运行中取消：槽/租约回收，不再开新会话
    tid2, _ = _cf_task(store, cfg, "取消运行中任务", approve=True)
    old = store.acquire_execution_slot(tid2, "worker-old", 60, now_ms=1)
    assert old is not None
    store.cancel_task(tid2, "用户取消")
    assert store.get_task(tid2)["state"] == "cancelled"
    assert store.global_slot()["task_id"] is None
    worker = ProductionWorker(cfg, store=store)
    tick = worker.run_prod_tick()
    assert tick["started"] == 0
    assert calls == []
    assert store.get_task(tid1)["state"] == "cancelled"
    assert store.get_task(tid2)["state"] == "cancelled"
    cstore.close()


def test_b_accept_07_process_death_takeover_no_duplicate(tmp_path):
    cfg = _cfg(tmp_path)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    store = TaskStore(cfg.root)
    tid, _ = _cf_task(store, cfg, "进程死亡接管", approve=True)
    old = store.acquire_execution_slot(tid, "worker-old", 1, now_ms=1)
    gen_old = int(old["lease_generation"])
    store.start_verifying(tid, now_ms=1100)
    pending = store.task_path(tid, "state", "pending_result.json")
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "接管续发布答案"}
    pending.write_text(json.dumps({
        "schema": "simpraxis.product.pending_result.v1",
        "result_status": "success", "detail": {},
        "doc": doc}, ensure_ascii=False) + "\n", encoding="utf-8")
    store.close()
    driver = r'''
import json, sys
from orchestrator.product.config import ProductConfig
from orchestrator.product.production import ProductionWorker
cfg = ProductConfig.from_file(sys.argv[1])
w = ProductionWorker(
    cfg, owner=sys.argv[2],
    probe_fn=lambda task: {"process_alive": False,
                           "container_running": False,
                           "result_ready": True, "result_published": False})
out = w.run_prod_tick()
print(json.dumps({"started": out["started"],
                  "reconciled": [r.get("action") for r in out["reconciled"]]}))
'''
    p = _run_driver(tmp_path, cfg, driver,
                    [str(cfgp), f"prod-{os.getpid()}-take"])
    so, se = p.communicate(timeout=60)
    assert p.returncode == 0, se[-800:]
    p.wait(timeout=10)
    res = json.loads(so.strip().splitlines()[-1])
    assert "take_over_no_new_session" in res["reconciled"]
    st = TaskStore(cfg.root)
    cur = st.get_task(tid)
    assert cur["state"] == "delivered" and cur["result_status"] == "success"
    assert st.read_result(tid)["answer"] == "接管续发布答案"
    assert int(cur["lease_generation"] or 0) > gen_old
    with pytest.raises(ProductError) as ei:
        st.fenced_publish(tid, "worker-old", gen_old, {"x": 1}, "success")
    assert ei.value.code == "FENCED_OUT"
    # 无会话新开（事件里没有新的 session 启动记录）
    assert not any("session" in e["kind"] for e in st.events(tid))
    st.close()


def test_b_accept_08_long_silence_with_progress_not_taken_over(tmp_path):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = _cf_task(store, cfg, "长静默有进展", approve=True)
    owner = f"prod-{os.getpid()}-live"
    old = store.acquire_execution_slot(tid, owner, 1, now_ms=1)
    assert old is not None
    # 租约到期但原进程仍活着 → wait_alive，不接管不重开
    worker = ProductionWorker(cfg, store=store)
    rec = worker.reconcile_task(tid)
    assert rec["action"] == "wait_alive"
    cur = store.get_task(tid)
    assert cur["state"] == "running" and cur["lease_owner"] == owner
    cstore = None
    assert cstore is None


def test_b_accept_09_budget_exhausted_deterministic_closeout(
        tmp_path, monkeypatch):
    # 会话帽耗尽 → 确定性 blocked/resource_exhausted 原因可读
    cfg = _cfg(tmp_path)
    cfg.max_sessions = 1
    store = TaskStore(cfg.root)
    ev, gw, cstore = _fake_channel(monkeypatch, cfg)
    tid, _ = _cf_task(store, cfg, "预算耗尽结案", approve=True, track=2,
                      toolchain=None)
    _frozen(store, tid)
    st_path = store.task_path(tid, "state", "live_service_state.json")
    st_path.write_text(json.dumps({
        "schema": "simpraxis.product.live_service_state.v1",
        "task_id": tid, "engine_version": "t", "sessions": [],
        "solve_attempts": 1, "repairs_used": 0, "active_seconds": 0.0,
        "start_task_bytes": 0}, ensure_ascii=False), encoding="utf-8")
    worker = ProductionWorker(cfg, store=store)
    tick = worker.run_prod_tick()
    assert tick["started"] == 1
    cur = store.get_task(tid)
    assert cur["state"] == "blocked"
    assert cur["result_status"] == "resource_exhausted"
    doc = store.read_result(tid)
    assert doc["status"] == "resource_exhausted"
    assert "SESSION_CAP" in doc["detail"]
    # 磁盘不足 → 同样预算停止（DISK_LOW），不起会话
    cfg2 = _cfg(tmp_path / "d2")
    cfg2.min_free_bytes = 10**15
    store2 = TaskStore(cfg2.root)
    ev2, gw2, cstore2 = _fake_channel(monkeypatch, cfg2)
    tid2, _ = _cf_task(store2, cfg2, "磁盘低结案", approve=True, track=2,
                       toolchain=None)
    _frozen(store2, tid2)
    worker2 = ProductionWorker(cfg2, store=store2)
    tick2 = worker2.run_prod_tick()
    assert tick2["started"] == 1
    doc2 = store2.read_result(tid2)
    assert doc2["status"] == "resource_exhausted"
    assert "DISK_LOW" in doc2["detail"]
    assert store2.get_task(tid2)["state"] == "blocked"
    cstore.close()
    cstore2.close()


class _FlakyGateway(_FakeGateway):
    def __init__(self, cstore, cfg):
        super().__init__(cstore, cfg)
        self.mode = "fail"

    def send_product_card(self, card, **kw):
        if kw.get("card_kind") == "result_ack":
            if self.mode == "fail":
                return {"ok": False, "error": "transport_down"}
            if self.mode == "raise":
                raise RuntimeError("transport crashed")
        return super().send_product_card(card, **kw)


def test_b_accept_10_notify_failure_recovery_only_notify(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    ev = Path(cfg.root) / "evidence"
    ev.mkdir(parents=True, exist_ok=True)
    cstore = CallbackStore(ev / "feishu_state" / "callback_state.sqlite")
    gw = _FlakyGateway(cstore, cfg)
    monkeypatch.setattr(LC, "open_card_channel",
                        lambda evidence_dir: (gw, cstore))
    tid, _ = _cf_task(store, cfg, "通知失败只补通知", approve=True)
    _preload_accepted(tmp_path, store, tid, cand=_cand())
    worker = ProductionWorker(cfg, store=store)
    tick = worker.run_prod_tick()
    assert tick["started"] == 1
    cur = store.get_task(tid)
    assert cur["state"] == "delivered"
    result_bytes = store.task_path(tid, "result", "result.json").read_bytes()
    state = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert state["result_card_sent"]["status"] == "failed"
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"]) == 0
    # 恢复：下一 tick 只补发结果卡，不重跑任务、不改结果
    gw.mode = "ok"
    tick2 = worker.run_prod_tick()
    assert any(x.get("task_id") == tid and x.get("status") == "sent"
               for x in tick2["housekeeping"]["notify"])
    state2 = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert state2["result_card_sent"]["status"] == "sent"
    assert len([c for c in gw.cards if c["card_kind"] == "result_ack"]) == 1
    assert store.task_path(tid, "result", "result.json").read_bytes() == \
        result_bytes
    assert store.get_task(tid)["state"] == "delivered"
    assert len([e for e in store.list_effects(tid)
                if e["kind"] == "result_card" and e["state"] == "confirmed"]) == 2
    # 通知结果未知：停在待对账，不自动重发
    tid2, _ = _cf_task(store, cfg, "通知未知不重发", approve=True, track=2,
                       toolchain=None)
    _preload_accepted(tmp_path, store, tid2)
    gw.mode = "raise"
    worker.run_prod_tick()
    cards_before = len([c for c in gw.cards
                        if c["card_kind"] == "result_ack" and
                        c["task_id"] == tid2])
    state3 = json.loads(store.task_path(
        tid2, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert state3["result_card_sent"]["status"] == "unknown"
    gw.mode = "ok"
    tick4 = worker.run_prod_tick()
    assert any(x.get("task_id") == tid2 and
               x.get("status") == "reconcile_required"
               for x in tick4["housekeeping"]["notify"])
    assert len([c for c in gw.cards
                if c["card_kind"] == "result_ack" and
                c["task_id"] == tid2]) == cards_before
    assert store.get_task(tid2)["state"] == "delivered"
    cstore.close()


def test_b_side_effect_unique_keys_and_three_states(tmp_path):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid = _raw_task(store, cfg, "副作用三态唯一键")
    k1 = TaskStore.effect_key(tid, 1, "gate1_card", "a" * 64)
    k2 = TaskStore.effect_key(tid, 1, "gate1_card", "b" * 64)
    k3 = TaskStore.effect_key(tid, 2, "gate1_card", "a" * 64)
    k4 = TaskStore.effect_key(tid, 1, "kb_write", "a" * 64)
    assert len({k1, k2, k3, k4}) == 4
    r1 = store.reserve_effect(tid, k1, "gate1_card", payload={"p": 1})
    assert r1["action"] == "proceed" and r1["state"] == "reserved"
    r2 = store.reserve_effect(tid, k1, "gate1_card", payload={"p": 1})
    assert r2["action"] == "reconcile" and r2["state"] == "reserved"
    store.mark_effect_unknown(tid, k1, detail={"outcome": "lost"})
    r3 = store.reserve_effect(tid, k1, "gate1_card", payload={"p": 1})
    assert r3["action"] == "reconcile" and r3["state"] == "unknown"
    assert [e["effect_key"] for e in store.unresolved_effects(tid)] == [k1]
    r4 = store.reserve_effect(tid, k4, "kb_write", payload={"x": 2})
    assert r4["action"] == "proceed"
    store.confirm_effect(tid, k4, detail={"receipt": "r-1"})
    r5 = store.reserve_effect(tid, k4, "kb_write", payload={"x": 2})
    assert r5["action"] == "skip" and r5["state"] == "confirmed"


def test_b_two_tasks_same_candidate_id_isolated_evidence_and_shared_channel(
        tmp_path, monkeypatch):
    """缺陷回归：两单同候选 id 交错推进，证据按任务分开、通道只建一次。"""
    from orchestrator.product import feishu_live as FL
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    channel_root = Path(cfg.root) / "evidence"
    channel_root.mkdir(parents=True, exist_ok=True)
    created = []

    def fake_gateway(**kw):
        gw = _FakeGateway(kw["callback_store"], cfg)
        created.append(gw)
        return gw

    monkeypatch.setattr(FL, "gateway_from_product_env", fake_gateway)
    monkeypatch.setattr(LC.time, "sleep", lambda _s: None)
    LC.close_card_channels()
    LC._CHANNELS.clear()
    try:
        _seed_kb(tmp_path)
        tid_a = _raw_task(store, cfg, "交错签收甲")
        tid_b = _raw_task(store, cfg, "交错签收乙")
        _preload_accepted(tmp_path, store, tid_a, cand=_cand())
        _preload_accepted(tmp_path, store, tid_b, cand=_cand())
        worker = ProductionWorker(cfg, store=store)
        worker.run_prod_tick()  # 确认 + 写契约 + 发 Gate1 卡（两单）
        assert len(created) == 1, "回调通道应进程内单一共享"
        gw = created[0]
        for tid in (tid_a, tid_b):
            assert (store.task_path(tid, "evidence") /
                    "gate1_card_sent.json").is_file(), tid
            assert not (channel_root / "gate1_card_sent.json").exists()
            r = _approve_card(gw.cstore, cfg, gw, tid,
                              callback_id=f"cb-{tid}")
            assert r["ok"]
        worker.run_prod_tick()  # 甲执行（发布+发卡，待签收）
        assert store.get_task(tid_a)["state"] == "delivered"
        assert store.get_task(tid_b)["state"] == "queued"
        worker.run_prod_tick()  # 甲待签轮询；乙执行
        assert store.get_task(tid_b)["state"] == "delivered"
        # 记录按任务分开；共享根无固定名映射/回执文件
        map_a = store.task_path(tid_a, "evidence", "signoff_cards.json")
        map_b = store.task_path(tid_b, "evidence", "signoff_cards.json")
        assert map_a.is_file() and map_b.is_file()
        ma = json.loads(map_a.read_text(encoding="utf-8"))["C1"]
        mb = json.loads(map_b.read_text(encoding="utf-8"))["C1"]
        assert ma["card_task_id"].startswith(
            f"signoff-{ma['candidate_version_digest'][:16]}-{tid_a}-")
        assert mb["card_task_id"].startswith(
            f"signoff-{mb['candidate_version_digest'][:16]}-{tid_b}-")
        assert not (channel_root / "signoff_cards.json").exists()
        assert not (channel_root / "result_card_sent.json").exists()
        assert (store.task_path(tid_a, "evidence") /
                "result_card_sent.json").is_file()
        assert (store.task_path(tid_b, "evidence") /
                "result_card_sent.json").is_file()
        assert len(created) == 1, "通道只建一次"
        # 甲签收回调到达：乙的映射/卡不得影响甲，乙仍 pending
        ctask_a = ma["card_task_id"]
        ctask_b = mb["card_task_id"]
        cb_a = next(c for c in gw.cards if c["card_kind"] == "t6_item"
                    and c["task_id"] == ctask_a)
        dig_a = store.read_result(tid_a)["candidates"][0][
            "candidate_version_digest"]
        res_a = gw.cstore.handle_callback(
            {"product": PRODUCT_MARKER, "card_kind": "t6_item",
             "task_id": cb_a["task_id"], "card_version": 1,
             "candidate_id": "C1", "candidate_version_digest": dig_a,
             "action": "approve_kb_item", "callback_id": "cb-sign-a",
             "expires_at_ms": 10**15},
            "", cfg.human_approver_id, cb_a["message_id"], "oc",
            expected_operator=cfg.human_approver_id, now_ms=2000)
        assert res_a["ok"]
        worker.run_prod_tick()
        sa = json.loads(store.task_path(
            tid_a, "state", "signoff_state.json").read_text(encoding="utf-8"))
        sb = json.loads(store.task_path(
            tid_b, "state", "signoff_state.json").read_text(encoding="utf-8"))
        assert sa["status"] == "completed" and sa["approved"] == ["C1"]
        assert "error" not in sa["kb_write"]
        assert sb["status"] == "pending" and sb.get("approved") == []
        versions = sorted(p.name for p in (
            tmp_path / "data" / "product" / "versions").iterdir())
        assert versions == ["v0001", "v0002"]
        cards_a = len([c for c in gw.cards
                       if c["card_kind"] == "t6_item"
                       and c["task_id"] == ctask_a])
        cards_b = len([c for c in gw.cards
                       if c["card_kind"] == "t6_item"
                       and c["task_id"] == ctask_b])
        assert cards_a == 1 and cards_b == 1
        # 乙签收回调到达：各自决定/回执正确、不重发
        cb_b = next(c for c in gw.cards if c["card_kind"] == "t6_item"
                    and c["task_id"] == ctask_b)
        dig_b = store.read_result(tid_b)["candidates"][0][
            "candidate_version_digest"]
        res_b = gw.cstore.handle_callback(
            {"product": PRODUCT_MARKER, "card_kind": "t6_item",
             "task_id": cb_b["task_id"], "card_version": 1,
             "candidate_id": "C1", "candidate_version_digest": dig_b,
             "action": "approve_kb_item", "callback_id": "cb-sign-b",
             "expires_at_ms": 10**15},
            "", cfg.human_approver_id, cb_b["message_id"], "oc",
            expected_operator=cfg.human_approver_id, now_ms=3000)
        assert res_b["ok"]
        worker.run_prod_tick()
        sb2 = json.loads(store.task_path(
            tid_b, "state", "signoff_state.json").read_text(encoding="utf-8"))
        assert sb2["status"] == "completed" and sb2["approved"] == ["C1"]
        assert "error" not in sb2["kb_write"]
        assert sb2["decisions"]["C1"]["callback_id"] == "cb-sign-b"
        assert sa["decisions"]["C1"]["callback_id"] == "cb-sign-a"
        versions2 = sorted(p.name for p in (
            tmp_path / "data" / "product" / "versions").iterdir())
        assert versions2 == ["v0001", "v0002", "v0003"]
        assert len([c for c in gw.cards if c["card_kind"] == "t6_item"]) == 2
        assert len(created) == 1
    finally:
        LC.close_card_channels()
        LC._CHANNELS.clear()
