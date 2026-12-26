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
    lease_cas = store.acquire_execution_slot(tid, "cas-owner", 60)
    assert lease_cas is not None
    st = svc._load_state(tid)
    svc._run_session(tid, st, phase="design", session_id="design-1",
                     workspace=ws, prompt="p", input_files={},
                     timeout_s=100, task=task, owner="cas-owner",
                     generation=int(lease_cas["lease_generation"]))
    assert seen["effect_states"] == ["starting"]
    assert seen["ledger_started"] == ["design-1"]
    effs = [e for e in store.list_effects(tid)
            if e["kind"] == "session_budget"]
    assert len(effs) == 1 and effs[0]["state"] == "confirmed"


def _write_live_state(store: TaskStore, tid: str, sessions: list[dict]):
    p = store.task_path(tid, "state", "live_service_state.json")
    p.write_text(json.dumps({
        "schema": "simpraxis.product.live_service_state.v1",
        "task_id": tid, "engine_version": "test", "sessions": sessions,
        "solve_attempts": 0, "repairs_used": 0, "active_seconds": 0.0,
        "start_task_bytes": 0}, ensure_ascii=False, indent=2,
        sort_keys=True) + "\n", encoding="utf-8")
    p.chmod(0o600)


def _write_empty_trusted_ledger(store: TaskStore, tid: str):
    p = store.task_path(tid, "state", "sessions.jsonl")
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    p.write_text("", encoding="utf-8")
    p.chmod(0o600)
    hp = p.with_name(p.name + ".head.json")
    hp.write_text(json.dumps({"count": 0, "head_sha256": "0" * 64}) + "\n",
                  encoding="utf-8")
    hp.chmod(0o600)


def _write_proxy_fixture(store: TaskStore, tid: str, *, lines: list[dict] | None = None):
    pdir = store.task_path(tid, "evidence",
                           "live_sessions/sessions/proxy_logs")
    pdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if lines is None:
        lines = [{"decision": "allow", "method": "POST",
                  "path": "/v1/messages", "status": 200,
                  "ts_utc": "1970-01-01T00:00:00Z"}]
    (pdir / "proxy_logs_auth_proxy.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines),
        encoding="utf-8")


def _seed_reserved(store: TaskStore, tid: str, sid: str = "design-new",
                   reserved_ms: int = 1000):
    dig = hashlib.sha256(f"{sid}:{reserved_ms}".encode()).hexdigest()
    ekey = TaskStore.effect_key(tid, 1, "session-design", dig)
    store.reserve_effect(tid, ekey, "session_budget",
                         payload={"session_id": sid, "phase": "design"},
                         now_ms=reserved_ms)
    return ekey


def _fake_live_result(spec, **over):
    from orchestrator.product.live_session import LiveSessionResult
    base = dict(
        session_id=spec.session_id, task_id=spec.task_id,
        phase=spec.phase, ok=True, rc=0, timed_out=False,
        elapsed_s=1.0, stdout_path="", stderr_path="", transcript="ok",
        cleanup={"container_down": True, "proxy_stopped": True,
                 "container_absent_after": True}, error="")
    base.update(over)
    return LiveSessionResult(**base)


def _session_budget_effects(store, tid):
    return [e for e in store.list_effects(tid)
            if e["kind"] == "session_budget"]


@pytest.mark.parametrize("over", [
    {"timed_out": True, "ok": False, "rc": None, "error": "timeout"},
    {"ok": False, "rc": 1, "error": "boom"},
    {"ok": True, "rc": None},
    {"ok": False, "rc": 0, "cleanup": {
        "container_down": False, "proxy_stopped": True,
        "container_absent_after": True}},
    {"ok": False, "rc": 0, "cleanup": {
        "container_down": True, "proxy_stopped": False,
        "container_absent_after": True}},
    {"ok": False, "rc": 0, "cleanup": {
        "container_down": True, "proxy_stopped": True,
        "container_absent_after": None}},
])
def test_w4_run_session_timeout_error_or_untrusted_keeps_unknown(
        tmp_path, monkeypatch, over):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W4 不可信不 confirm")
    task = store.get_task(tid)
    svc = LS.LiveProductionService(cfg, contract=contract)
    ws = tmp_path / "ws"; ws.mkdir()

    def fake_live(spec):
        return _fake_live_result(spec, **over)

    monkeypatch.setattr(LS, "run_live_session", fake_live)
    lease_w4 = store.acquire_execution_slot(tid, "w4-owner", 60)
    assert lease_w4 is not None
    gen_w4 = int(lease_w4["lease_generation"])
    st = svc._load_state(tid)
    svc._run_session(tid, st, phase="solve-1", session_id="solve-1",
                     workspace=ws, prompt="p", input_files={},
                     timeout_s=100, task=task, owner="w4-owner",
                     generation=gen_w4)
    effs = _session_budget_effects(store, tid)
    assert len(effs) == 1 and effs[0]["state"] == "unknown", (over, effs)
    # 账已记录 start/end（finish 仍执行），但副作用保持 unknown
    from orchestrator.rsi_bridge.session_ledger import SessionLedger
    led = SessionLedger(store.task_path(tid, "state", "sessions.jsonl"),
                        hard_cap_sessions=6)
    assert [r["session_id"] for r in led.started()] == ["solve-1"]
    assert [r["session_id"] for r in led.finished()] == ["solve-1"]


def test_w4_run_session_exception_marks_unknown_and_trusted_confirms(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W4 异常与可信")
    task = store.get_task(tid)
    svc = LS.LiveProductionService(cfg, contract=contract)
    ws = tmp_path / "ws"; ws.mkdir()

    def boom(spec):
        raise RuntimeError("crashed")

    monkeypatch.setattr(LS, "run_live_session", boom)
    lease_ex = store.acquire_execution_slot(tid, "w4-ex-owner", 60)
    assert lease_ex is not None
    gen_ex = int(lease_ex["lease_generation"])
    st = svc._load_state(tid)
    with pytest.raises(RuntimeError):
        svc._run_session(tid, st, phase="solve-1", session_id="solve-1",
                         workspace=ws, prompt="p", input_files={},
                         timeout_s=100, task=task, owner="w4-ex-owner",
                         generation=gen_ex)
    effs = _session_budget_effects(store, tid)
    assert len(effs) == 1 and effs[0]["state"] == "unknown"

    # 可信正常结果（非超时、无 error、rc 整数、清理三项可信）→ confirmed
    cfg2 = RV._cfg(tmp_path / "c2")
    store2 = TaskStore(cfg2.root)
    tid2, contract2 = RV._approved_task(store2, cfg2, "W4 可信")
    task2 = store2.get_task(tid2)
    svc2 = LS.LiveProductionService(cfg2, contract=contract2)
    ws2 = tmp_path / "ws2"; ws2.mkdir()
    monkeypatch.setattr(LS, "run_live_session",
                        lambda spec: _fake_live_result(spec))
    lease_tr = store2.acquire_execution_slot(tid2, "w4-tr-owner", 60)
    assert lease_tr is not None
    st2 = svc2._load_state(tid2)
    svc2._run_session(tid2, st2, phase="design", session_id="design-1",
                      workspace=ws2, prompt="p", input_files={},
                      timeout_s=100, task=task2, owner="w4-tr-owner",
                      generation=int(lease_tr["lease_generation"]))
    effs2 = _session_budget_effects(store2, tid2)
    assert len(effs2) == 1 and effs2[0]["state"] == "confirmed"


def test_w4_worker_probe_failure_or_unknown_owner_not_dead(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from orchestrator.product.production import ProductionWorker
    from orchestrator.product.execution_health import assess_takeover_decision

    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W4 probe 不可信")
    # 造过期租约持有者（未知 owner 类型）
    leased = store.acquire_execution_slot(tid, "weird-owner", 1, now_ms=1)
    assert leased is not None
    worker = ProductionWorker(cfg, store=store, owner="prod-99999999-test")
    monkeypatch.setattr(worker, "_container_running", lambda _tid: None)
    probe = worker._probe(store.get_task(tid))
    assert probe.get("probe_trusted") is False
    holding = store.expired_holdings()[0]
    dec = assess_takeover_decision(holding=holding, probe=probe,
                                   unresolved_effects=[], now_ms=10**13)
    assert dec["action"] != "take_over_requeue"
    rec = worker.reconcile_task(tid, now_ms=10**13)
    assert rec["action"] in ("needs_reconciliation", "wait_alive")
    cur = store.get_task(tid)
    assert cur["state"] == "running" and cur["lease_owner"] == "weird-owner"

    # docker probe 失败的两种返回都为 None（非 dead）
    monkeypatch.setattr(
        "orchestrator.product.production.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="down"))
    assert worker._container_running(tid) is None

    def raise_os(*a, **k):
        raise OSError("docker missing")
    monkeypatch.setattr("orchestrator.product.production.subprocess.run",
                        raise_os)
    assert worker._container_running(tid) is None
    assert worker._owner_process_alive("not-prod-owner") is None
    assert worker._owner_process_alive("prod-bad") is None
    assert worker._owner_process_alive("prod-99999999-x") is False


def test_w4_stop_down_docker_rm_failure_and_log_oserror_and_lease_takeover(
        tmp_path, monkeypatch):
    from types import SimpleNamespace
    from orchestrator.product import session_launch as SL

    # ProductContainer.down：docker rm 失败必须抛错（调用方不得记 cleanup=true）
    monkeypatch.setattr(
        SL.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="rm failed"))
    c = SL.ProductContainer(name="simpraxis-b-x-s1", image="img",
                            workspace=tmp_path, network="net")
    with pytest.raises(ProductError) as ei:
        c.down()
    assert ei.value.code == "CONTAINER_DOWN_FAILED"
    # stop_auth_sidecar_proxy：docker rm 失败必须抛错
    with pytest.raises(ProductError) as ei2:
        SL.stop_auth_sidecar_proxy({"sidecar_name": "sidecar-x"})
    assert ei2.value.code == "PROXY_STOP_FAILED"

    # _log 不得吞掉 OSError；forward 路径同样传播
    proxy = SL.AuthInjectingProxy(
        upstream_base_url="https://provider.invalid",
        real_token="sk-fixture-not-real", log_path=None)
    proxy._log_path = tmp_path  # 目录 → open("a") 抛 IsADirectoryError(OSError)
    with pytest.raises(OSError):
        proxy._log({"decision": "allow"})
    with pytest.raises(OSError):
        proxy.forward("POST", "/v1/messages",
                      {"Authorization": "Bearer wrong"}, b"{}")

    # acquire_lease 的 takeover 名已修正：verifying 无 takeover 拒绝，有则允许
    cfg = RV._cfg(tmp_path / "lease")
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W4 acquire_lease takeover")
    store.queue_task(tid)
    l0 = store.acquire_lease(tid, "w0", 60, now_ms=1000)
    assert l0 is not None
    store.start_verifying(tid)
    assert store.acquire_lease(tid, "w1", 60, takeover=False,
                               now_ms=100_000) is None
    l1 = store.acquire_lease(tid, "w1", 60, takeover=True, now_ms=100_000)
    assert l1 is not None and l1["state"] == "verifying"
    assert l1["lease_owner"] == "w1"


# ------------------------------ W5 终结后代次 fencing ------------------------------
def test_w5_fenced_publish_holds_slot_until_explicit_release(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W5 hold slot")
    slot = store.acquire_execution_slot(tid, "old-owner", 60)
    gen = int(slot["lease_generation"])
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "hold-slot"}
    store.fenced_publish(tid, "old-owner", gen, doc, "success",
                         release_slot=False)
    cur = store.get_task(tid)
    assert cur["state"] == "delivered"
    assert cur["lease_owner"] == "old-owner"
    gs = store.global_slot()
    assert gs["task_id"] == tid and gs["owner"] == "old-owner"
    # 终结态写入使用 delivery fence（运行代次 fence 被拒）；释放后槽清空
    df = store.delivery_fence(tid)
    assert df is not None and df["owner"] == "old-owner"
    with pytest.raises(ProductError) as ei_runf:
        store.write_task_file_fenced(tid, "old-owner", gen, "state",
                                     "probe.json", "{}\n")
    assert ei_runf.value.code == "FENCED_OUT"
    store.write_task_file_fenced(tid, "old-owner", int(df["generation"]),
                                 "state", "probe.json", "{}\n",
                                 fence_kind="delivery")
    store.release_execution(tid, "old-owner", gen, requeue=False)
    gs2 = store.global_slot()
    assert gs2["task_id"] is None and gs2["owner"] is None
    assert store.get_task(tid)["lease_owner"] is None


def test_w5_run_keeps_slot_through_report_card_signoff_then_releases(
        tmp_path, monkeypatch):
    from tests.product import test_core_b_reliability as BR
    cfg, store, tid, cand, ev, gw, cstore, svc = BR._signoff_setup(
        tmp_path, monkeypatch)
    seen: list[tuple[str, str | None]] = []
    for name in ("_write_report", "notify_result", "poll_signoff"):
        orig = getattr(svc, name)

        def make(n, fn):
            def wrapper(*a, **kw):
                slot = store.global_slot()
                seen.append((n, slot.get("task_id") if slot else None))
                return fn(*a, **kw)
            return wrapper
        setattr(svc, name, make(name, orig))
    out = svc.run(tid)
    assert out["status"] == "accepted_signoff_pending", out
    assert [n for n, _ in seen] == ["_write_report", "notify_result",
                                    "poll_signoff"]
    assert all(t == tid for _, t in seen), seen
    # 报告、结果卡、签收处理全部结束后才释放 slot
    slot = store.global_slot()
    assert slot["task_id"] is None and slot["owner"] is None
    cstore.close()


def _write_retry_ledger(store: TaskStore, tid: str, sessions: list[dict],
                        *, write_head: bool = True):
    from orchestrator.rsi_bridge.session_ledger import (
        SESSION_SCHEMA, ZERO_HASH, _row_hash)
    rows = []
    prev = ZERO_HASH
    seq = 1
    for s in sessions:
        sid = s.get("session_id", "design-1")
        tp = s.get("touchpoint", "b:design")
        start = {"schema": SESSION_SCHEMA, "schema_version": 1, "seq": seq,
                 "kind": "session_start", "session_id": sid, "model": "mock",
                 "task": tp, "touchpoint": tp, "prev_sha256": prev,
                 "ts_iso": s.get("start_iso", "2026-12-24T01:00:00Z")}
        if "repair" in s:
            start["repair"] = bool(s["repair"])
        rows.append(start); prev = _row_hash(start); seq += 1
        end = {"schema": SESSION_SCHEMA, "schema_version": 1, "seq": seq,
               "kind": "session_end", "session_id": sid,
               "usage": {"status": "UNKNOWN"},
               "exit_status": s.get("exit_status", "OK"),
               "prev_sha256": prev,
               "ts_iso": s.get("end_iso", "2026-12-24T02:00:00Z")}
        if s.get("elapsed_s") is not None:
            end["elapsed_s"] = float(s["elapsed_s"])
        rows.append(end); prev = _row_hash(end); seq += 1
    p = store.task_path(tid, "state", "sessions.jsonl")
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    p.write_text("".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")) + "\n" for r in rows),
        encoding="utf-8")
    p.chmod(0o600)
    if write_head:
        hp = p.with_name(p.name + ".head.json")
        hp.write_text(json.dumps({
            "count": len(rows),
            "head_sha256": _row_hash(rows[-1]) if rows else ZERO_HASH
        }, sort_keys=True) + "\n", encoding="utf-8")
        hp.chmod(0o600)


def _write_retry_proxy(store: TaskStore, tid: str, n_allow: int = 25):
    pdir = store.task_path(tid, "evidence",
                           "live_sessions/sessions/proxy_logs")
    pdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    pf = pdir / "proxy_logs_auth_proxy.jsonl"
    pf.write_text("".join(json.dumps({
        "decision": "allow", "method": "POST", "path": "/v1/messages",
        "status": 200, "ts_utc": "2026-12-24T02:00:00Z"}) + "\n"
        for _ in range(n_allow)), encoding="utf-8")


def _retry_source(tmp_path: Path, name: str, *,
                  sessions: list[dict] | None = None,
                  make_ledger: bool = True, write_head: bool = True,
                  proxy_n: int = 25, state_sessions: list[dict] | None = None,
                  state_active: float = 0.0, state_repairs: int = 0):
    cfg = RV._cfg(tmp_path / name)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, f"W6 source {name}")
    if sessions is None:
        sessions = [{"session_id": "design-1", "elapsed_s": 2406.45,
                     "repair": False, "touchpoint": "b:design"}]
    if make_ledger:
        _write_retry_ledger(store, tid, sessions, write_head=write_head)
    if proxy_n > 0:
        _write_retry_proxy(store, tid, proxy_n)
    RV._write_state(store, tid,
                    state_sessions if state_sessions is not None
                    else [{"session_id": s.get("session_id", "design-1")}
                          for s in sessions],
                    active=state_active)
    if state_repairs:
        p = store.task_path(tid, "state", "live_service_state.json")
        d = json.loads(p.read_text(encoding="utf-8"))
        d["repairs_used"] = state_repairs
        p.write_text(json.dumps(d, ensure_ascii=False, indent=2, sort_keys=True)
                     + "\n", encoding="utf-8")
    RV._deliver_blocked(store, tid)
    return cfg, store, tid


def test_w5_housekeeping_requires_fresh_fence_and_blocks_without(
        tmp_path, monkeypatch):
    from tests.product import test_core_b_reliability as BR
    from orchestrator.product.production import ProductionWorker
    cfg, store, tid, cand, ev, gw, cstore, svc = BR._signoff_setup(
        tmp_path, monkeypatch)
    cfg.extra.update({
        "platforms": {"mujoco": {
            "image": "synthetic:1", "design_timeout_s": 600,
            "solve_timeout_s": 600, "gate1_timeout_s": 10,
            "signoff_timeout_s": 10}},
        "executor": {"kind": "container", "image": "synthetic:1"}})
    import orchestrator.product.contract_form as CF
    monkeypatch.setattr(CF, "verify_task_contract",
                        lambda st, c, t: BR.CONTRACT)
    out = svc.run(tid)
    assert out["status"] == "accepted_signoff_pending", out
    # 1) 无有效 fencing：其它持有者占着 delivery fence → housekeeping 阻塞，
    #    状态与 KB 均不变
    other = store.acquire_delivery_fence(tid, "other-holder", 60)
    assert other is not None
    gen_other = int(other["lease_generation"])
    signoff_path = store.task_path(tid, "state", "signoff_state.json")
    signoff_before = signoff_path.read_bytes()
    state_before = store.task_path(tid, "state",
                                   "live_service_state.json").read_bytes()
    versions_dir = tmp_path / "data" / "product" / "versions"
    versions_before = sorted(p.name for p in versions_dir.iterdir())
    # 直接无 fence poll_signoff 也必须拒绝且不写
    with pytest.raises(ProductError) as ei0:
        svc.poll_signoff(tid, timeout_s=0)
    assert ei0.value.code == "FENCED_OUT"
    assert signoff_path.read_bytes() == signoff_before
    # 注册签收回调；若 housekeeping 错误地在无 fence 下继续，会写库/改状态
    BR._register_signoff_callbacks(gw, cstore, cfg, cand, "approve_kb_item",
                                    "cb-house-no-fence")
    worker = ProductionWorker(cfg, store=store, owner="worker-house-fence")
    tick_blocked = worker.service_housekeeping()
    blocked = [x for x in tick_blocked["notify"]
               if x.get("task_id") == tid]
    assert blocked and blocked[0].get("status") == "fenced_out", tick_blocked
    assert tick_blocked["signoff"] == []
    assert signoff_path.read_bytes() == signoff_before
    assert store.task_path(tid, "state",
                           "live_service_state.json").read_bytes() == state_before
    assert sorted(p.name for p in versions_dir.iterdir()) == versions_before
    df_other = store.delivery_fence(tid)
    assert df_other is not None and df_other["owner"] == "other-holder"
    assert int(df_other["generation"]) == gen_other
    store.release_delivery_fence(tid, "other-holder", gen_other)

    # 2) 释放后 housekeeping 取得 fresh delivery generation → 写入成功且释放
    tick_ok = worker.service_housekeeping()
    assert any(x.get("task_id") == tid and
               x.get("status") == "accepted_signoff_done"
               for x in tick_ok["signoff"]), tick_ok
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    st1 = json.loads(signoff_path.read_text(encoding="utf-8"))
    assert st1["status"] == "completed"
    cur = store.get_task(tid)
    assert cur["lease_owner"] is None
    assert store.delivery_fence(tid) is None
    evs = [e for e in store.events(tid)
           if e["kind"] == "delivery_fence_acquired"]
    assert len(evs) >= 2
    assert any(int(e["detail"].get("generation") or 0) > gen_other
               for e in evs)
    assert any(e["kind"] == "delivery_fence_released"
               for e in store.events(tid))
    cstore.close()


def test_w5_signoff_card_always_receives_fence_check(tmp_path, monkeypatch):
    from tests.product import test_core_b_reliability as BR
    from orchestrator.product.production import ProductionWorker
    cfg, store, tid, cand, ev, gw, cstore, svc = BR._signoff_setup(
        tmp_path, monkeypatch)
    cfg.extra.update({
        "platforms": {"mujoco": {
            "image": "synthetic:1", "design_timeout_s": 600,
            "solve_timeout_s": 600, "gate1_timeout_s": 10,
            "signoff_timeout_s": 10}},
        "executor": {"kind": "container", "image": "synthetic:1"}})
    import orchestrator.product.contract_form as CF
    monkeypatch.setattr(CF, "verify_task_contract",
                        lambda st, c, t: BR.CONTRACT)
    out = svc.run(tid)
    assert out["status"] == "accepted_signoff_pending", out
    seen = {}

    def spy_send_signoff(**kw):
        fc = kw.get("fence_check")
        seen["fence_check"] = fc
        assert callable(fc)
        fc()  # 持有效 fence 时签收卡 fence_check 必须通过
        seen["active_ok"] = True
        return {"status": "waiting_signoff_callback",
                "decisions": {}, "cards": {}}

    monkeypatch.setattr(LS, "send_signoff_cards_and_wait", spy_send_signoff)
    worker = ProductionWorker(cfg, store=store, owner="worker-card-fence")
    tick = worker.service_housekeeping()
    assert seen.get("active_ok") is True
    assert callable(seen.get("fence_check"))
    assert any(x.get("task_id") == tid for x in tick["signoff"])
    # 写入结束后 fence 释放；同一 fence_check 复用时必须 FENCED_OUT（代次绑定）
    with pytest.raises(ProductError) as ei:
        seen["fence_check"]()
    assert ei.value.code == "FENCED_OUT"
    assert store.get_task(tid)["lease_owner"] is None
    cstore.close()


def test_w5_write_report_per_file_fence_rejects_second_file_after_takeover(
        tmp_path, monkeypatch):
    import time
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W5 报告逐文件 fencing")
    svc = LS.LiveProductionService(cfg, contract=contract, owner="old-owner")
    slot = store.acquire_execution_slot(tid, "old-owner", 60)
    gen_old = int(slot["lease_generation"])
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "old", "media": [],
           "candidates": [], "qualification": "q"}
    out = svc._publish(tid, "old-owner", gen_old, doc, "success",
                       hold_slot=True)
    assert out["published"] is True
    ext_path = store.task_path(tid, "result", "report_external.html")
    ext_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    ext_path.write_bytes(b"OLD-SECOND-FILE\n")
    ext_before = ext_path.read_bytes()
    orig_write = svc.store.write_task_file_fenced
    calls = {"n": 0}

    def wrapped(task_id, owner, generation, area, rel, data, **kw):
        res = orig_write(task_id, owner, generation, area, rel, data, **kw)
        if rel == "report.html" and calls["n"] == 0:
            calls["n"] += 1
            # 第二个文件写入前代次被替换
            now = int(time.time() * 1000)
            gen_new = int(generation) + 1
            with store._tx() as conn:  # noqa: SLF001
                conn.execute(
                    "UPDATE tasks SET lease_owner=?, lease_generation=?,"
                    " lease_expires_ms=? WHERE task_id=?",
                    ("new-owner", gen_new, now + 60_000, tid))
                conn.execute(
                    "UPDATE global_slot SET owner=?, generation=?,"
                    " expires_ms=? WHERE slot_id=1",
                    ("new-owner", gen_new, now + 60_000))
        return res

    monkeypatch.setattr(svc.store, "write_task_file_fenced", wrapped)
    with pytest.raises(ProductError) as ei:
        svc._write_report(tid, doc)
    assert ei.value.code == "FENCED_OUT"
    assert ext_path.read_bytes() == ext_before
    assert calls["n"] == 1


def test_w5_run_session_state_fenced_rejects_taken_over_lease(
        tmp_path, monkeypatch):
    from orchestrator.product.live_session import LiveSessionResult
    import time
    cfg = RV._cfg(tmp_path)
    cfg.extra["lease_ttl_s"] = 0.05
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W5 会话 state fencing")
    task = store.get_task(tid)
    leased = store.acquire_execution_slot(tid, "old-owner", 60)
    gen_old = int(leased["lease_generation"])
    svc_old = LS.LiveProductionService(cfg, contract=contract,
                                       owner="old-owner")
    svc_new = LS.LiveProductionService(cfg, contract=contract,
                                       owner="new-owner")
    ws = tmp_path / "ws"; ws.mkdir()
    state_path = store.task_path(tid, "state", "live_service_state.json")
    seen = {}

    def fake_live(spec):
        now = int(time.time() * 1000)
        gen_new = gen_old + 1
        with store._tx() as conn:  # noqa: SLF001
            conn.execute(
                "UPDATE tasks SET lease_owner=?, lease_generation=?,"
                " lease_expires_ms=?, state='running' WHERE task_id=?",
                ("new-owner", gen_new, now + 60_000, tid))
            conn.execute(
                "UPDATE global_slot SET owner=?, generation=?, expires_ms=?"
                " WHERE slot_id=1", ("new-owner", gen_new, now + 60_000))
        svc_new._save_state(
            tid, {"schema": "simpraxis.product.live_service_state.v1",
                  "task_id": tid, "marker": "new-generation",
                  "sessions": [], "active_seconds": 0.0, "repairs_used": 0},
            fence=("new-owner", gen_new))
        seen["new_state"] = state_path.read_bytes()
        # 让旧心跳线程至少一次续约失败（hb_lost），但 state 不得被旧代写入
        time.sleep(0.15)
        return LiveSessionResult(
            session_id=spec.session_id, task_id=spec.task_id,
            phase=spec.phase, ok=True, rc=0, timed_out=False,
            elapsed_s=0.2, stdout_path="", stderr_path="",
            transcript="ok",
            cleanup={"container_down": True, "proxy_stopped": True,
                     "container_absent_after": True}, error="")

    monkeypatch.setattr(LS, "run_live_session", fake_live)
    st = svc_old._load_state(tid)
    with pytest.raises(ProductError) as ei:
        svc_old._run_session(tid, st, phase="solve-1",
                             session_id="solve-1", workspace=ws,
                             prompt="p", input_files={}, timeout_s=100,
                             task=task, owner="old-owner",
                             generation=gen_old)
    assert ei.value.code == "FENCED_OUT"
    assert state_path.read_bytes() == seen["new_state"]
    assert json.loads(state_path.read_text())["marker"] == "new-generation"


def test_w5_housekeeping_waits_for_active_run_slot(tmp_path, monkeypatch):
    from tests.product import test_core_b_reliability as BR
    from orchestrator.product.production import ProductionWorker
    import time
    cfg, store, tid, cand, ev, gw, cstore, svc = BR._signoff_setup(
        tmp_path, monkeypatch)
    cfg.extra.update({
        "platforms": {"mujoco": {
            "image": "synthetic:1", "design_timeout_s": 600,
            "solve_timeout_s": 600, "gate1_timeout_s": 10,
            "signoff_timeout_s": 10}},
        "executor": {"kind": "container", "image": "synthetic:1"}})
    import orchestrator.product.contract_form as CF
    monkeypatch.setattr(CF, "verify_task_contract",
                        lambda st, c, t: BR.CONTRACT)
    out = svc.run(tid)
    assert out["status"] == "accepted_signoff_pending", out
    BR._register_signoff_callbacks(gw, cstore, cfg, cand, "approve_kb_item",
                                    "cb-slot-active")
    # 模拟同任务仍有活动 run holder（hold_slot=True）：task lease + global_slot
    # 仍属于 run 代次
    now = int(time.time() * 1000)
    cur = store.get_task(tid)
    run_gen = int(cur["lease_generation"] or 0) + 1
    with store._tx() as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE tasks SET lease_owner=?, lease_generation=?,"
            " lease_expires_ms=? WHERE task_id=?",
            ("run-holder", run_gen, now + 60_000, tid))
        conn.execute(
            "INSERT INTO global_slot(slot_id, task_id, owner, generation,"
            " acquired_ms, expires_ms, heartbeat_ms, progress_ms)"
            " VALUES(1,?,?,?,?,?,?,NULL) ON CONFLICT(slot_id) DO UPDATE SET"
            " task_id=excluded.task_id, owner=excluded.owner,"
            " generation=excluded.generation, acquired_ms=excluded.acquired_ms,"
            " expires_ms=excluded.expires_ms, heartbeat_ms=excluded.heartbeat_ms",
            (tid, "run-holder", run_gen, now, now + 60_000, now))
    signoff_path = store.task_path(tid, "state", "signoff_state.json")
    signoff_before = signoff_path.read_bytes()
    versions_dir = tmp_path / "data" / "product" / "versions"
    versions_before = sorted(p.name for p in versions_dir.iterdir())
    assert store.acquire_delivery_fence(tid, "worker-x", 60) is None
    worker = ProductionWorker(cfg, store=store, owner="worker-slot-wait")
    tick = worker.service_housekeeping()
    blocked = [x for x in tick["notify"] if x.get("task_id") == tid]
    assert blocked and blocked[0].get("status") == "fenced_out", tick
    assert tick["signoff"] == []
    assert signoff_path.read_bytes() == signoff_before
    assert sorted(p.name for p in versions_dir.iterdir()) == versions_before
    assert store.get_task(tid)["lease_owner"] == "run-holder"
    # run holder 释放后 housekeeping 取 fresh generation 完成签收
    with store._tx() as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE tasks SET lease_owner=NULL, lease_expires_ms=NULL"
            " WHERE task_id=?", (tid,))
        conn.execute(
            "UPDATE global_slot SET task_id=NULL, owner=NULL,"
            " expires_ms=NULL, heartbeat_ms=NULL, progress_ms=NULL"
            " WHERE slot_id=1")
    tick2 = worker.service_housekeeping()
    assert any(x.get("task_id") == tid and
               x.get("status") == "accepted_signoff_done"
               for x in tick2["signoff"]), tick2
    assert sorted(p.name for p in versions_dir.iterdir()) == \
        ["v0001", "v0002"]
    assert store.get_task(tid)["lease_owner"] is None
    cstore.close()


# ------------------------------ W6 家族递归预算 ------------------------------
def test_w5_delivery_and_run_fences_are_distinct(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W5 fence 类型区分")
    svc = LS.LiveProductionService(cfg, contract=contract, owner="run-owner")
    slot = store.acquire_execution_slot(tid, "run-owner", 60)
    gen_run = int(slot["lease_generation"])
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "a", "media": [],
           "candidates": [], "qualification": "q"}
    svc._publish(tid, "run-owner", gen_run, doc, "success", hold_slot=True)
    assert svc._write_fence and svc._write_fence[0] == "delivery"
    df = store.delivery_fence(tid)
    assert df is not None and df["owner"] == "run-owner"
    run_token = ("run-owner", gen_run)
    delivery_token = ("delivery", "run-owner", int(df["generation"]))
    # 运行代次 fence（即使 owner/gen 与 run lease 完全一致且在 TTL 内）
    # 不得用于任何终态写入路径
    with pytest.raises(ProductError) as e1:
        svc._save_state(tid, {"x": 1}, fence=run_token)
    assert e1.value.code == "FENCED_OUT"
    with pytest.raises(ProductError) as e2:
        svc._write_report(tid, doc, fence=run_token)
    assert e2.value.code == "FENCED_OUT"
    with pytest.raises(ProductError) as e3:
        svc.notify_result(tid, fence=run_token)
    assert e3.value.code == "FENCED_OUT"
    with pytest.raises(ProductError) as e4:
        store.write_task_file_fenced(tid, "run-owner", gen_run,
                                     "state", "x.json", "{}\n")
    assert e4.value.code == "FENCED_OUT"
    # delivery fence 可用于终态写入
    svc._save_state(tid, {"x": 2}, fence=delivery_token)
    store.write_task_file_fenced(
        tid, "run-owner", int(df["generation"]), "state", "x.json", "{}\n",
        fence_kind="delivery")


def test_w5_deterministic_closeout_requires_valid_owner_generation(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W5 closeout 校验")
    store.queue_task(tid)
    leased = store.acquire_execution_slot(tid, "closeout-owner", 60)
    gen = int(leased["lease_generation"])
    svc = LS.LiveProductionService(cfg, contract=contract,
                                   owner="closeout-owner")
    st = svc._load_state(tid)
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "resource_exhausted", "detail": "cap"}
    # 错误 owner/gen 拒绝且不清槽、不写结果
    with pytest.raises(ProductError) as ei:
        svc._deterministic_closeout(tid, st, doc, "resource_exhausted",
                                    owner="wrong-owner", generation=gen)
    assert ei.value.code == "FENCED_OUT"
    with pytest.raises(ProductError) as ei2:
        store.deterministic_closeout(tid, doc, owner="closeout-owner",
                                     generation=gen + 99)
    assert ei2.value.code == "FENCED_OUT"
    cur = store.get_task(tid)
    assert cur["state"] == "running" and cur["lease_owner"] == "closeout-owner"
    assert store.global_slot()["task_id"] == tid
    assert store.read_result(tid) is None
    # 正确 owner/gen 成功并清自己的槽
    out = svc._deterministic_closeout(tid, st, doc, "resource_exhausted",
                                      owner="closeout-owner", generation=gen)
    assert out["state"] == "blocked"
    assert store.global_slot()["task_id"] is None
    ev = [e for e in store.events(tid)
          if e["kind"] == "task_closeout_blocked"][-1]
    assert ev["detail"]["fenced"] is True
    assert ev["detail"]["owner"] == "closeout-owner"
    assert ev["detail"]["generation"] == gen

    # 槽被其它持有者占用时，closeout 只清自己持有的槽（不清他方）
    tid2, contract2 = RV._approved_task(store, cfg, "W5 closeout 槽归属")
    store.queue_task(tid2)
    leased2 = store.acquire_execution_slot(tid2, "owner-A", 60)
    gen2 = int(leased2["lease_generation"])
    import time
    now = int(time.time() * 1000)
    with store._tx() as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE global_slot SET owner=?, generation=?, expires_ms=?"
            " WHERE slot_id=1", ("other-owner", gen2 + 7, now + 60_000))
    store.deterministic_closeout(
        tid2, {"schema": "simpraxis.product.live_result.v1",
               "task_id": tid2, "status": "resource_exhausted"},
        owner="owner-A", generation=gen2)
    slot_now = store.global_slot()
    assert slot_now["task_id"] == tid2
    assert slot_now["owner"] == "other-owner"
    assert int(slot_now["generation"]) == gen2 + 7


def test_w5_run_fenced_out_does_not_closeout(tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W5 FENCED_OUT 不结案")
    svc = LS.LiveProductionService(cfg, contract=contract, owner="run-owner")
    slot = store.acquire_execution_slot(tid, "run-owner", 60)
    gen = int(slot["lease_generation"])

    def boom(*a, **k):
        raise ProductError("FENCED_OUT", "lease lost")

    monkeypatch.setattr(svc, "_check_budget", boom)
    monkeypatch.setattr(svc, "_budget_exhausted", lambda *a, **k: True)
    with pytest.raises(ProductError) as ei:
        svc.run(tid, preclaimed_owner="run-owner",
                preclaimed_generation=gen)
    assert ei.value.code == "FENCED_OUT"
    assert store.get_task(tid)["state"] == "running"
    assert store.read_result(tid) is None
    assert store.global_slot()["task_id"] == tid


def test_p0_terminal_slot_reclaimed_after_publish_crash(tmp_path):
    import time
    from orchestrator.product.production import ProductionWorker
    cfg = RV._cfg(tmp_path)
    cfg.extra["lease_ttl_s"] = 0.05
    store = TaskStore(cfg.root)
    tid_a, contract_a = RV._approved_task(store, cfg, "P0 发布后崩溃")
    svc_old = LS.LiveProductionService(cfg, contract=contract_a,
                                       owner="old-pub-owner")
    slot = store.acquire_execution_slot(tid_a, "old-pub-owner", 0.05)
    gen_old = int(slot["lease_generation"])
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid_a,
           "status": "accepted", "answer": "a", "media": [],
           "candidates": [], "qualification": "q"}
    svc_old._publish(tid_a, "old-pub-owner", gen_old, doc, "success",
                     hold_slot=True)
    df_old = store.delivery_fence(tid_a)
    assert df_old is not None
    old_token = ("delivery", "old-pub-owner", int(df_old["generation"]))
    # 模拟进程在发布后、release_execution 前崩溃：不释放；到期后由恢复路径回收
    future = int(time.time() * 1000) + 200
    worker = ProductionWorker(cfg, store=store, owner="recover-worker")
    recs = worker.reconcile_stale(now_ms=future)
    assert any(r.get("action") == "terminal_slot_reclaimed" and
               r.get("task_id") == tid_a for r in recs), recs
    cur = store.get_task(tid_a)
    assert cur["state"] == "delivered" and cur["lease_owner"] is None
    slot_now = store.global_slot()
    assert slot_now["task_id"] is None and slot_now["owner"] is None
    assert store.delivery_fence(tid_a) is None
    assert any(e["kind"] == "terminal_slot_reclaimed"
               for e in store.events(tid_a))
    # 旧持有者不能再写入
    with pytest.raises(ProductError) as ei:
        svc_old._save_state(tid_a, {"late": True}, fence=old_token)
    assert ei.value.code == "FENCED_OUT"
    with pytest.raises(ProductError) as ei2:
        store.write_task_file_fenced(
            tid_a, "old-pub-owner", int(df_old["generation"]), "state",
            "late.json", "{}\n", fence_kind="delivery")
    assert ei2.value.code == "FENCED_OUT"
    # 新任务可正常取得全局槽
    tid_b, _ = RV._approved_task(store, cfg, "P0 新任务接管")
    now_ms = int(time.time() * 1000)
    leased_b = store.acquire_execution_slot(tid_b, "new-worker", 60,
                                            now_ms=now_ms)
    assert leased_b is not None
    assert leased_b["state"] == "running"
    assert store.global_slot()["task_id"] == tid_b


def test_p1_publish_error_propagates_fenced_out_without_state_write(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "P1 publish_error 失权")
    svc = LS.LiveProductionService(cfg, contract=contract, owner="old-owner")
    slot = store.acquire_execution_slot(tid, "old-owner", 60)
    gen = int(slot["lease_generation"])
    state_path = store.task_path(tid, "state", "live_service_state.json")
    svc._load_state(tid)
    before = state_path.read_bytes()

    def fake_publish(*a, **k):
        raise ProductError("FENCED_OUT", "lease lost")

    monkeypatch.setattr(svc, "_publish", fake_publish)
    with pytest.raises(ProductError) as ei:
        svc._publish_error(tid, "old-owner", gen, {}, "DESIGN_SESSION_FAILED",
                           "timeout")
    assert ei.value.code == "FENCED_OUT"
    assert state_path.read_bytes() == before
    cur = store.get_task(tid)
    assert cur["state"] == "running" and cur["lease_owner"] == "old-owner"
    assert store.read_result(tid) is None


def test_p2_run_session_compensates_ledger_when_fenced_out(tmp_path, monkeypatch):
    """失权/崩溃时 state 不写，但账本以 state_uncommitted 补偿标记结案。"""
    from orchestrator.product.live_session import LiveSessionResult
    from orchestrator.rsi_bridge.session_ledger import SessionLedger
    import time
    cfg = RV._cfg(tmp_path)
    cfg.extra["lease_ttl_s"] = 0.05
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "P2 账本补偿")
    task = store.get_task(tid)
    leased = store.acquire_execution_slot(tid, "old-owner", 60)
    gen_old = int(leased["lease_generation"])
    svc_old = LS.LiveProductionService(cfg, contract=contract,
                                       owner="old-owner")
    svc_new = LS.LiveProductionService(cfg, contract=contract,
                                       owner="new-owner")
    ws = tmp_path / "ws"; ws.mkdir()
    state_path = store.task_path(tid, "state", "live_service_state.json")
    seen = {}

    def fake_live(spec):
        now = int(time.time() * 1000)
        gen_new = gen_old + 1
        with store._tx() as conn:  # noqa: SLF001
            conn.execute(
                "UPDATE tasks SET lease_owner=?, lease_generation=?,"
                " lease_expires_ms=?, state='running' WHERE task_id=?",
                ("new-owner", gen_new, now + 60_000, tid))
            conn.execute(
                "UPDATE global_slot SET owner=?, generation=?, expires_ms=?"
                " WHERE slot_id=1", ("new-owner", gen_new, now + 60_000))
        svc_new._save_state(
            tid, {"schema": "simpraxis.product.live_service_state.v1",
                  "task_id": tid, "marker": "new-generation",
                  "sessions": [], "active_seconds": 0.0, "repairs_used": 0},
            fence=("new-owner", gen_new))
        seen["new_state"] = state_path.read_bytes()
        time.sleep(0.15)
        return LiveSessionResult(
            session_id=spec.session_id, task_id=spec.task_id,
            phase=spec.phase, ok=True, rc=0, timed_out=False,
            elapsed_s=0.2, stdout_path="", stderr_path="",
            transcript="ok",
            cleanup={"container_down": True, "proxy_stopped": True,
                     "container_absent_after": True}, error="")

    monkeypatch.setattr(LS, "run_live_session", fake_live)
    st = svc_old._load_state(tid)
    with pytest.raises(ProductError) as ei:
        svc_old._run_session(tid, st, phase="solve-1",
                             session_id="solve-1", workspace=ws,
                             prompt="p", input_files={}, timeout_s=100,
                             task=task, owner="old-owner",
                             generation=gen_old)
    assert ei.value.code == "FENCED_OUT"
    assert state_path.read_bytes() == seen["new_state"]
    led = SessionLedger(store.task_path(tid, "state", "sessions.jsonl"),
                        hard_cap_sessions=6, read_only=True)
    starts = led.started()
    ends = led.finished()
    assert len(starts) == 1 and len(ends) == 1
    assert ends[0].get("state_uncommitted") is True
    assert ends[0].get("compensation") == "fence_lost_before_state_write"
    new_state = json.loads(state_path.read_text())
    comp_n = sum(1 for e in ends if e.get("state_uncommitted") is True)
    assert len(starts) == len(new_state.get("sessions") or []) + comp_n


def test_p2_notify_cancelled_delivery_fence_consistent(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "P2 cancelled fence")
    store.cancel_task(tid, "test cancel")
    # 运行代次 fence 不能写 cancelled 终态
    with pytest.raises(ProductError) as ei:
        store.write_task_file_fenced(tid, "run-owner", 1, "state", "x.json",
                                     "{}\n")
    assert ei.value.code == "FENCED_OUT"
    leased = store.acquire_delivery_fence(tid, "cancel-owner", 60)
    assert leased is not None
    gen = int(leased["lease_generation"])
    store.write_task_file_fenced(
        tid, "cancel-owner", gen, "state", "x.json", "{}\n",
        fence_kind="delivery")
    assert store.release_delivery_fence(tid, "cancel-owner", gen) is True


def test_p2_write_report_error_does_not_mask_original_exception(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "P2 report 异常不掩盖")
    svc = LS.LiveProductionService(cfg, contract=contract, owner="old-owner")
    slot = store.acquire_execution_slot(tid, "old-owner", 60)
    gen = int(slot["lease_generation"])
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "a", "media": [],
           "candidates": [], "qualification": "q"}
    svc._publish(tid, "old-owner", gen, doc, "success", hold_slot=True)

    def boom_report(*a, **k):
        raise ValueError("render boom")

    orig_w = svc.store.write_task_file_fenced

    def failing_evidence(task_id, owner, generation, area, rel, data, **kw):
        if rel == "report_error.json":
            raise ProductError("FENCED_OUT", "fence gone")
        return orig_w(task_id, owner, generation, area, rel, data, **kw)

    monkeypatch.setattr(LS.RR, "write_report", boom_report)
    monkeypatch.setattr(svc.store, "write_task_file_fenced",
                        failing_evidence)
    out = svc._write_report(tid, doc)
    assert "error" in out
    assert "ValueError: render boom" in out["error"]["error"]
    assert out["error"].get("evidence_write_error") == "FENCED_OUT"


def test_p2_save_state_requires_explicit_fence(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "P2 strict state fence")
    svc = LS.LiveProductionService(cfg, contract=contract, owner="owner-x")
    state_path = store.task_path(tid, "state", "live_service_state.json")
    before = state_path.read_bytes() if state_path.is_file() else None
    with pytest.raises(ProductError) as ei:
        svc._save_state(tid, {"x": 1})
    assert ei.value.code == "FENCED_OUT"
    after = state_path.read_bytes() if state_path.is_file() else None
    assert after == before


def test_h2_result_card_evidence_fenced_no_write_after_takeover(
        tmp_path, monkeypatch):
    from types import SimpleNamespace
    from orchestrator.product import live_cards as LC
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "H2 结果卡证据 fencing")
    svc = LS.LiveProductionService(cfg, contract=contract, owner="old-owner")
    slot = store.acquire_execution_slot(tid, "old-owner", 60)
    gen_old = int(slot["lease_generation"])
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "ans", "media": [],
           "candidates": [], "qualification": "q"}
    svc._publish(tid, "old-owner", gen_old, doc, "success", hold_slot=True)
    old_token = svc._write_fence
    assert old_token and old_token[0] == "delivery"
    ev_dir = svc._task_evidence(tid)
    new_ev_bytes = b'{"new_generation": true}\n'
    taken = {"done": False}

    def send_product_card(card, **kw):
        if not taken["done"]:
            taken["done"] = True
            # fence_check 已通过；发送卡后、证据写入前发生 takeover/失权
            store.release_execution(tid, "old-owner", gen_old,
                                    requeue=False)
            leased_new = store.acquire_delivery_fence(
                tid, "new-gen-owner", 60)
            assert leased_new is not None
            store.write_task_file_fenced(
                tid, "new-gen-owner",
                int(leased_new["lease_generation"]), "evidence",
                "result_card_sent.json", new_ev_bytes.decode(),
                mode=0o600, fence_kind="delivery")
        return {"message_id": "m", "chat_id": "c", "schema": "2.0"}

    gw = SimpleNamespace(send_product_card=send_product_card,
                         upload_image_file=lambda p: "k",
                         send_video_native=lambda *a, **k: {"ok": True},
                         stop_ws=lambda: None, close=lambda: None)
    monkeypatch.setattr(LC, "open_card_channel",
                        lambda _ev: (gw, SimpleNamespace()))
    task = store.get_task(tid)
    with pytest.raises(ProductError) as ei:
        svc._deliver_result_card(tid, task, doc, [], None, None, ev_dir,
                                 fence=old_token)
    assert ei.value.code == "FENCED_OUT"
    assert (ev_dir / "result_card_sent.json").read_bytes() == new_ev_bytes
    effs = [e for e in store.list_effects(tid)
            if e["kind"] == "result_card"]
    assert effs and all(e["state"] != "confirmed" for e in effs)
    # confirm_effect_fenced 在失权后同样拒绝且不覆盖 effect
    with pytest.raises(ProductError) as eic:
        store.confirm_effect_fenced(
            tid, effs[0]["effect_key"], str(old_token[1]),
            int(old_token[2]), fence_kind="delivery", detail={"late": True})
    assert eic.value.code == "FENCED_OUT"
    assert store.effect(tid, effs[0]["effect_key"])["state"] != "confirmed"


def test_h2_signoff_cards_evidence_fenced_no_write_after_takeover(
        tmp_path, monkeypatch):
    from types import SimpleNamespace
    from orchestrator.product import live_cards as LC
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "H2 签收证据 fencing")
    svc = LS.LiveProductionService(cfg, contract=contract, owner="old-owner")
    slot = store.acquire_execution_slot(tid, "old-owner", 60)
    gen_old = int(slot["lease_generation"])
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "ans", "media": [],
           "candidates": [], "qualification": "q"}
    svc._publish(tid, "old-owner", gen_old, doc, "success", hold_slot=True)
    old_token = svc._write_fence
    assert old_token and old_token[0] == "delivery"
    ev_dir = svc._task_evidence(tid)
    cand = {"id": "C1", "candidate_version_digest": "d" * 64}
    new_mapping = b'{"C1": {"new_generation": true}}\n'
    taken = {"done": False}

    def send_product_card(card, **kw):
        return {"message_id": "m", "chat_id": "c", "schema": "2.0"}

    gw = SimpleNamespace(send_product_card=send_product_card,
                         upload_image_file=lambda p: "k",
                         send_video_native=lambda *a, **k: {"ok": True},
                         stop_ws=lambda: None, close=lambda: None)
    monkeypatch.setattr(LC, "open_card_channel",
                        lambda _ev: (gw, SimpleNamespace()))
    kind, fowner, fgen = svc._fence_parts(old_token)

    def fence_check():
        svc._verify_write_fence(tid, old_token)

    def evidence_writer(path, text):
        name = Path(path).name
        assert name == "signoff_cards.json"
        store.write_task_file_fenced(
            tid, fowner, fgen, "evidence", name, text, mode=0o600,
            fence_kind=kind)

    def effect_confirm(ekey, detail):
        # 旧 fence 有效时确认成功；随后（映射写入前）新代次接管并写新文件
        store.confirm_effect_fenced(tid, ekey, fowner, fgen,
                                    fence_kind=kind, detail=detail)
        if not taken["done"]:
            taken["done"] = True
            store.release_execution(tid, "old-owner", gen_old,
                                    requeue=False)
            leased_new = store.acquire_delivery_fence(tid, "new-gen-owner",
                                                      60)
            assert leased_new is not None
            store.write_task_file_fenced(
                tid, "new-gen-owner",
                int(leased_new["lease_generation"]), "evidence",
                "signoff_cards.json", new_mapping.decode(), mode=0o600,
                fence_kind="delivery")

    task = store.get_task(tid)
    with pytest.raises(ProductError) as ei:
        LC.send_signoff_cards_and_wait(
            task=task, candidates=[cand], evidence_dir=ev_dir,
            timeout_s=0, store=store, channel_dir=ev_dir,
            fence_check=fence_check, evidence_writer=evidence_writer,
            effect_confirm=effect_confirm)
    assert ei.value.code == "FENCED_OUT"
    assert (ev_dir / "signoff_cards.json").read_bytes() == new_mapping
