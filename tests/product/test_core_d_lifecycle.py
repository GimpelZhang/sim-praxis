"""D 批重跑 Phase 1 生命周期收敛回归（W1–W6，离线替身，无网络/无容器/无 skip）。

覆盖计划 §3.1 与 §3.2 的 12 类回归：W1 封口原地重开、W2 启动/结案 CAS、
W3 可信证据与只读取证、W4 仅可信时结算、W5 发布后代次 fencing、
W6 linked retry 门槛。所有用例只使用临时目录与替身。
"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest

from orchestrator.product import cli as CLI
from orchestrator.product import live_service as LS
from orchestrator.product.errors import ProductError
from orchestrator.product.task_store import TaskStore
from tests.product import test_core_d_revision_attempt as RV


def _cli_revision(tmp_path: Path, cfg, capsys, tid: str):
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    rc = CLI.main(["--config", str(cfgp), "revision", tid,
                   "--reason", "phase1-refuse"])
    out = json.loads(capsys.readouterr().out)
    return rc, out


# ------------------------------ W1 封口原地重开 ------------------------------
def test_w1_cli_revision_refuses_delivered_and_blocked_without_mutation(
        tmp_path, capsys):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)

    # delivered / external_blocked
    tid_ext, _ = RV._approved_task(store, cfg, "W1 external_blocked")
    RV._deliver_blocked(store, tid_ext)
    ekey = TaskStore.effect_key(tid_ext, 1, "session-design", "1" * 64)
    store.reserve_effect(tid_ext, ekey, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"})
    before_task = store.get_task(tid_ext)
    before_result = (store.task_dir(tid_ext) / "result" / "result.json").read_bytes()
    before_effects = store.list_effects(tid_ext)
    rc, out = _cli_revision(tmp_path, cfg, capsys, tid_ext)
    assert rc == 2
    assert out["error"] == "REVISION_DISABLED_USE_RETRY"
    assert "cli retry" in out["detail"]
    assert store.get_task(tid_ext) == before_task
    assert (store.task_dir(tid_ext) / "result" / "result.json").read_bytes() == before_result
    assert store.list_effects(tid_ext) == before_effects
    assert not (store.task_dir(tid_ext) / "result" / "revisions").exists()

    # blocked（deterministic_closeout）
    tid_blk, _ = RV._approved_task(store, cfg, "W1 blocked")
    store.queue_task(tid_blk)
    doc = {"schema": "simpraxis.product.live_result.v1",
           "task_id": tid_blk, "status": "blocked", "detail": "budget"}
    store.deterministic_closeout(tid_blk, doc,
                                 result_status="resource_exhausted")
    before_task = store.get_task(tid_blk)
    rc2, out2 = _cli_revision(tmp_path, cfg, capsys, tid_blk)
    assert rc2 == 2 and out2["error"] == "REVISION_DISABLED_USE_RETRY"
    assert "cli retry" in out2["detail"]
    assert store.get_task(tid_blk) == before_task

    # delivered / success
    tid_ok, _ = RV._approved_task(store, cfg, "W1 delivered success")
    slot = store.acquire_execution_slot(tid_ok, "w1-owner", 60)
    store.fenced_publish(tid_ok, "w1-owner", int(slot["lease_generation"]),
                         {"schema": "x", "status": "accepted"}, "success")
    before_task = store.get_task(tid_ok)
    rc3, out3 = _cli_revision(tmp_path, cfg, capsys, tid_ok)
    assert rc3 == 2 and out3["error"] == "REVISION_DISABLED_USE_RETRY"
    assert store.get_task(tid_ok) == before_task


# ------------------------------ W2 启动/结案 CAS ------------------------------
def _valid_no_start_evidence():
    return {"verdict": "no_session_started", "session_start_absent": True,
            "container_absent": True, "proxy_absent": True}


def _session_effect_key(tid, task, phase, session_id, prompt, input_files):
    digest = LS._sha_text(
        session_id + "\n" + prompt +
        json.dumps(dict(input_files), ensure_ascii=False, sort_keys=True))
    return TaskStore.effect_key(
        tid, int(task.get("version", 1)), f"session-{phase}", digest)


def test_w2_session_start_cas_reserved_to_starting_before_ledger_and_launch(
        tmp_path, monkeypatch):
    from orchestrator.product.live_session import LiveSessionResult
    from orchestrator.rsi_bridge.session_ledger import SessionLedger

    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W2 CAS 时序")
    task = store.get_task(tid)
    svc = LS.LiveProductionService(cfg, contract=contract)
    ws = tmp_path / "ws"
    ws.mkdir()
    seen = {}

    def fake_live(spec):
        effs = [e for e in store.list_effects(tid)
                if e["kind"] == "session_budget"]
        seen["effect_states"] = [e["state"] for e in effs]
        led = SessionLedger(store.task_path(tid, "state", "sessions.jsonl"),
                            hard_cap_sessions=6)
        seen["ledger_started"] = [r["session_id"] for r in led.started()]
        return LiveSessionResult(
            session_id=spec.session_id, task_id=spec.task_id,
            phase=spec.phase, ok=True, rc=0, timed_out=False,
            elapsed_s=1.0, stdout_path="", stderr_path="", transcript="ok",
            cleanup={"container_down": True, "proxy_stopped": True,
                     "container_absent_after": True}, error="")

    monkeypatch.setattr(LS, "run_live_session", fake_live)
    st = svc._load_state(tid)
    svc._run_session(tid, st, phase="design", session_id="design-1",
                     workspace=ws, prompt="p", input_files={},
                     timeout_s=100, task=task)
    assert seen["effect_states"] == ["starting"]
    assert seen["ledger_started"] == ["design-1"]
    effs = [e for e in store.list_effects(tid)
            if e["kind"] == "session_budget"]
    assert len(effs) == 1 and effs[0]["state"] == "confirmed"


def test_w2_reserve_abort_start_blocked_and_cas_conflict(tmp_path, monkeypatch):
    from orchestrator.product.live_session import LiveSessionResult

    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W2 reserve-abort-start")
    task = store.get_task(tid)
    svc = LS.LiveProductionService(cfg, contract=contract)
    ws = tmp_path / "ws"
    ws.mkdir()
    calls = {"n": 0}

    def fake_live(spec):
        calls["n"] += 1
        return LiveSessionResult(
            session_id=spec.session_id, task_id=spec.task_id,
            phase=spec.phase, ok=True, rc=0, timed_out=False,
            elapsed_s=1.0, stdout_path="", stderr_path="", transcript="ok",
            cleanup={"container_down": True, "proxy_stopped": True,
                     "container_absent_after": True}, error="")

    monkeypatch.setattr(LS, "run_live_session", fake_live)
    ekey = _session_effect_key(tid, task, "design", "design-1", "p", {})
    r = store.reserve_effect(tid, ekey, "session_budget",
                             payload={"session_id": "design-1",
                                      "phase": "design"})
    assert r["action"] == "proceed"
    store.mark_effect_aborted_before_start(
        tid, ekey, evidence=_valid_no_start_evidence())
    # reserve→abort→start：CAS 不能从 aborted_before_start 转 starting
    with pytest.raises(ProductError) as ei:
        store.begin_effect(tid, ekey)
    assert ei.value.code == "EFFECT_STATE_CONFLICT"
    # 经 _run_session 同样被阻断，且启动次数 0、无新 session_start
    st = svc._load_state(tid)
    with pytest.raises(ProductError) as ei2:
        svc._run_session(tid, st, phase="design", session_id="design-1",
                         workspace=ws, prompt="p", input_files={},
                         timeout_s=100, task=task)
    assert ei2.value.code == "EFFECT_RECONCILIATION_REQUIRED"
    assert calls["n"] == 0
    assert not store.task_path(tid, "state", "sessions.jsonl").exists()
    assert store.effect(tid, ekey)["state"] == "aborted_before_start"


def test_w2_abort_only_from_reserved_and_terminal_rejects_with_event(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W2 abort 状态机")
    # starting 不得结案
    k1 = TaskStore.effect_key(tid, 1, "session-design", "a" * 64)
    store.reserve_effect(tid, k1, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"})
    store.begin_effect(tid, k1)
    with pytest.raises(ProductError) as ei:
        store.mark_effect_aborted_before_start(
            tid, k1, evidence=_valid_no_start_evidence())
    assert ei.value.code == "EFFECT_STATE_INVALID"
    assert store.effect(tid, k1)["state"] == "starting"

    # reserved 可结案；结案后 confirm/unknown 一律拒绝且同事务写事件
    k2 = TaskStore.effect_key(tid, 1, "session-design", "b" * 64)
    store.reserve_effect(tid, k2, "session_budget",
                         payload={"session_id": "design-2", "phase": "design"})
    store.mark_effect_aborted_before_start(
        tid, k2, evidence=_valid_no_start_evidence())
    assert store.effect(tid, k2)["state"] == "aborted_before_start"
    ev_before = len(store.events(tid))
    with pytest.raises(ProductError) as ei2:
        store.confirm_effect(tid, k2, detail={"late": True})
    assert ei2.value.code == "EFFECT_TERMINAL"
    with pytest.raises(ProductError) as ei3:
        store.mark_effect_unknown(tid, k2, detail={"late": True})
    assert ei3.value.code == "EFFECT_TERMINAL"
    eff = store.effect(tid, k2)
    assert eff["state"] == "aborted_before_start"
    assert not (eff["detail"].get("late"))
    evs = store.events(tid)
    assert len(evs) == ev_before + 2
    rej = [e for e in evs if e["kind"] == "effect_transition_rejected"
           and e["detail"].get("effect_key") == k2]
    assert len(rej) == 2
    assert all(e["detail"]["effect_key"] == k2 for e in rej)
    assert {e["detail"]["attempt"] for e in rej} == {"confirm", "unknown"}


def test_w2_abort_and_start_concurrent_barrier_single_winner(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W2 并发 abort/start")
    from concurrent.futures import ThreadPoolExecutor

    for i in range(12):
        key = TaskStore.effect_key(tid, 1, "session-design",
                                   f"{i:064x}")
        store.reserve_effect(tid, key, "session_budget",
                             payload={"session_id": f"design-{i}",
                                      "phase": "design"})
        barrier = threading.Barrier(2)

        def do_abort():
            s = TaskStore(cfg.root)
            barrier.wait(timeout=10)
            try:
                s.mark_effect_aborted_before_start(
                    tid, key, evidence=_valid_no_start_evidence())
                return "abort"
            except ProductError:
                return "error"
            finally:
                s.close()

        def do_start():
            s = TaskStore(cfg.root)
            barrier.wait(timeout=10)
            try:
                s.begin_effect(tid, key)
                return "start"
            except ProductError:
                return "error"
            finally:
                s.close()

        with ThreadPoolExecutor(max_workers=2) as ex:
            fa = ex.submit(do_abort)
            fs = ex.submit(do_start)
            ra, rs = fa.result(timeout=20), fs.result(timeout=20)
        wins = [x for x in (ra, rs) if x != "error"]
        assert len(wins) == 1, (i, ra, rs)
        final_state = store.effect(tid, key)["state"]
        assert final_state == ("aborted_before_start" if wins[0] == "abort"
                               else "starting")
    store.close()
