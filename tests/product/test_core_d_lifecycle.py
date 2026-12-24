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
    lease_blk = store.acquire_execution_slot(tid_blk, "w1-owner", 60)
    assert lease_blk is not None
    store.deterministic_closeout(
        tid_blk, doc, result_status="resource_exhausted",
        owner="w1-owner", generation=int(lease_blk["lease_generation"]))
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
    _write_live_state(store, tid, [])
    _write_empty_trusted_ledger(store, tid)
    _write_proxy_fixture(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    ekey = _session_effect_key(tid, task, "design", "design-1", "p", {})
    r = store.reserve_effect(tid, ekey, "session_budget",
                             payload={"session_id": "design-1",
                                      "phase": "design"})
    assert r["action"] == "proceed"
    LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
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
    from orchestrator.rsi_bridge.session_ledger import SessionLedger
    led = SessionLedger(store.task_path(tid, "state", "sessions.jsonl"),
                        hard_cap_sessions=6, read_only=True)
    assert led.started() == [] and led.read() == []
    assert store.effect(tid, ekey)["state"] == "aborted_before_start"


def test_w2_abort_only_from_reserved_and_terminal_rejects_with_event(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W2 abort 状态机")
    _write_live_state(store, tid, [])
    _write_empty_trusted_ledger(store, tid)
    _write_proxy_fixture(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    # starting 不得结案
    k1 = TaskStore.effect_key(tid, 1, "session-design", "a" * 64)
    store.reserve_effect(tid, k1, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"})
    store.begin_effect(tid, k1)
    with pytest.raises(ProductError) as ei:
        LS.reconcile_unstarted_session_budget_effect(store, tid, k1)
    assert ei.value.code == "EFFECT_STATE_INVALID"
    assert store.effect(tid, k1)["state"] == "starting"

    # reserved 可经 collector 证明结案；结案后 confirm/unknown 一律拒绝且同事务写事件
    k2 = TaskStore.effect_key(tid, 1, "session-design", "b" * 64)
    store.reserve_effect(tid, k2, "session_budget",
                         payload={"session_id": "design-2", "phase": "design"})
    out = LS.reconcile_unstarted_session_budget_effect(store, tid, k2)
    assert out["state"] == "aborted_before_start"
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

def test_w2_abort_and_start_concurrent_barrier_single_winner(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W2 并发 abort/start")
    _write_live_state(store, tid, [])
    _write_empty_trusted_ledger(store, tid)
    _write_proxy_fixture(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    from concurrent.futures import ThreadPoolExecutor

    for i in range(12):
        key = TaskStore.effect_key(tid, 1, "session-design",
                                   f"{i:064x}")
        store.reserve_effect(tid, key, "session_budget",
                             payload={"session_id": f"design-{i}",
                                      "phase": "design"})
        eff = store.effect(tid, key)
        proof_doc = LS.collect_unstarted_session_evidence(store, tid, eff)
        assert proof_doc["verdict"] == "no_session_started"
        proof = proof_doc["verified_proof"]
        barrier = threading.Barrier(2)

        def do_abort():
            s = TaskStore(cfg.root)
            barrier.wait(timeout=10)
            try:
                s._mark_effect_aborted_before_start(proof)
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


# ------------------------------ W3 可信证据与只读取证 ------------------------------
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


def test_w3_evidence_fail_closed_missing_ledger_head_state(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 缺件 fail-closed")

    # 缺账（无 ledger 无 head）
    e1 = _seed_reserved(store, tid, "design-e1")
    with pytest.raises(ProductError) as ei:
        LS.reconcile_unstarted_session_budget_effect(store, tid, e1)
    assert ei.value.code == "EVIDENCE_INSUFFICIENT"

    # 有 ledger 但缺 head
    p = store.task_path(tid, "state", "sessions.jsonl")
    p.write_text("", encoding="utf-8")
    _write_live_state(store, tid, [])
    with pytest.raises(ProductError) as ei2:
        LS.reconcile_unstarted_session_budget_effect(store, tid, e1)
    assert ei2.value.code == "EVIDENCE_INSUFFICIENT"
    assert not p.with_name(p.name + ".head.json").exists()

    # 有 ledger+head 但缺 live state
    _write_empty_trusted_ledger(store, tid)
    store.task_path(tid, "state", "live_service_state.json").unlink()
    with pytest.raises(ProductError) as ei3:
        LS.reconcile_unstarted_session_budget_effect(store, tid, e1)
    assert ei3.value.code == "EVIDENCE_INSUFFICIENT"
    assert store.effect(tid, e1)["state"] == "reserved"


def test_w3_evidence_fail_closed_zero_byte_proxy_and_malformed_probe(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 零字节代理与畸形探针")
    _write_live_state(store, tid, [])
    _write_empty_trusted_ledger(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    ekey = _seed_reserved(store, tid, "design-z")

    # 零字节代理日志 → 证据不足（不得算 absent）
    pdir = store.task_path(tid, "evidence",
                           "live_sessions/sessions/proxy_logs")
    pdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    pf = pdir / "design-z.jsonl"
    pf.write_text("", encoding="utf-8")
    with pytest.raises(ProductError) as ei:
        LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert ei.value.code == "EVIDENCE_INSUFFICIENT"
    assert store.effect(tid, ekey)["state"] == "reserved"
    pf.unlink()

    # 畸形 probe：dict 缺 matching/names、非法类型、None 均证据不足
    for bad in ({"other": []}, {"matching": "not-a-list"},
                {"names": 123}, "container-name", None, True, 42):
        monkeypatch.setattr(LS, "_default_task_container_probe",
                            lambda _t, b=bad: b)
        with pytest.raises(ProductError) as eim:
            LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
        assert eim.value.code == "EVIDENCE_INSUFFICIENT", (bad, eim.value.code)
        assert store.effect(tid, ekey)["state"] == "reserved"

    # 结构正确的 matching/names 视为 absent；正向结案（经 collector 出 proof）
    _write_proxy_fixture(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe",
                        lambda _t: {"matching": []})
    out = LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert out["state"] == "aborted_before_start"
    e2 = _seed_reserved(store, tid, "design-z2")
    monkeypatch.setattr(LS, "_default_task_container_probe",
                        lambda _t: {"names": []})
    out2 = LS.reconcile_unstarted_session_budget_effect(store, tid, e2)
    assert out2["state"] == "aborted_before_start"


def test_w3_evidence_session_id_exact_full_history_match(tmp_path, monkeypatch):
    from orchestrator.product.session_meter import SessionMeter
    import time

    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 session_id 全史精确匹配")
    # 先有历史会话 design-1（时间早于保留时刻），state 同步计数
    m = SessionMeter(store.task_path(tid, "state", "sessions.jsonl"),
                     hard_cap_sessions=6)
    m.start_session(session_id="design-1", model="mock", touchpoint="b:design")
    m.finish_session(session_id="design-1", usage=None, exit_status="OK")
    _write_live_state(store, tid, [{"session_id": "design-1"}])
    _write_proxy_fixture(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    future_ms = int(time.time() * 1000) + 3600_000
    # 保留的 session_id 与历史行相同（即使时间戳早于保留时刻）→ 启动证据存在
    ekey = _seed_reserved(store, tid, "design-1", reserved_ms=future_ms)
    with pytest.raises(ProductError) as ei:
        LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert ei.value.code == "EVIDENCE_START_PRESENT"
    ev = json.loads(json.dumps(
        store.effect(tid, ekey)))  # 仍 reserved
    assert ev["state"] == "reserved"
    assert not store.effect(tid, ekey)["detail"].get("closure")


def test_w3_evidence_read_only_never_repairs_or_writes_metadata(
        tmp_path, monkeypatch):
    from orchestrator.product.session_meter import SessionMeter
    from orchestrator.rsi_bridge.session_ledger import SessionLedger

    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 只读取证不修补 head")
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])

    # 合法 genesis/head 基线 + 有效代理日志（预留前记录）
    m = SessionMeter(store.task_path(tid, "state", "sessions.jsonl"),
                     hard_cap_sessions=6)
    m.start_session(session_id="design-1", model="mock", touchpoint="b:design")
    m.finish_session(session_id="design-1", usage=None, exit_status="OK")
    _write_live_state(store, tid, [{"session_id": "design-1"}])
    _write_proxy_fixture(store, tid)
    import time
    led_p = store.task_path(tid, "state", "sessions.jsonl")
    head_p = led_p.with_name(led_p.name + ".head.json")
    ekey = _seed_reserved(store, tid, "design-new",
                          reserved_ms=int(time.time() * 1000) + 3600_000)

    # 1) head 落后（未提交尾）在只读模式必须判 UNTRUSTED_BASELINE 且不修头
    first = SessionLedger(led_p, hard_cap_sessions=6).read()[0]
    from orchestrator.rsi_bridge.session_ledger import _row_hash
    head_behind = json.dumps({"count": 1, "head_sha256": _row_hash(first)},
                             sort_keys=True) + "\n"
    head_p.write_text(head_behind, encoding="utf-8")
    before_files = {str(p.relative_to(store.task_dir(tid))): p.read_bytes()
                    for p in store.task_dir(tid).rglob("*") if p.is_file()}
    with pytest.raises(ProductError) as ei:
        LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert ei.value.code == "EVIDENCE_INSUFFICIENT"
    assert head_p.read_text(encoding="utf-8") == head_behind
    # 直接构造只读 SessionLedger 同样拒绝且不写
    with pytest.raises(Exception) as ei_ro:
        SessionLedger(led_p, hard_cap_sessions=6, read_only=True)
    assert getattr(ei_ro.value, "code", "") == "UNTRUSTED_BASELINE"
    assert head_p.read_text(encoding="utf-8") == head_behind
    after_files = {str(p.relative_to(store.task_dir(tid))): p.read_bytes()
                   for p in store.task_dir(tid).rglob("*") if p.is_file()}
    assert after_files == before_files

    # 2) 正常头部：正向结案期间不得新增/改写任何任务文件
    SessionLedger(led_p, hard_cap_sessions=6)  # 默认模式修头回合法
    before = {str(p.relative_to(store.task_dir(tid))):
              (p.read_bytes(), p.stat().st_mtime_ns)
              for p in store.task_dir(tid).rglob("*") if p.is_file()}
    out = LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert out["state"] == "aborted_before_start"
    after = {str(p.relative_to(store.task_dir(tid))):
             (p.read_bytes(), p.stat().st_mtime_ns)
             for p in store.task_dir(tid).rglob("*") if p.is_file()}
    assert after == before


def test_w3_happy_path_fixture_trusted_baseline_then_closure(
        tmp_path, monkeypatch):
    from orchestrator.product.no_start_proof import VerifiedNoStartProof
    from orchestrator.rsi_bridge.session_ledger import _row_hash
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 happy path")
    _write_live_state(store, tid, [])
    _write_empty_trusted_ledger(store, tid)
    _write_proxy_fixture(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe",
                        lambda _t: {"matching": [], "names": []})
    ekey = _seed_reserved(store, tid, "design-happy", reserved_ms=5000)
    eff = store.effect(tid, ekey)
    ev = LS.collect_unstarted_session_evidence(store, tid, eff)
    assert ev["verdict"] == "no_session_started"
    assert ev["reserved_session_id"] == "design-happy"
    assert ev["session_start_absent"] is True
    assert ev["details"]["session_ledger"]["reserved_session_id_matches"] == 0
    # collector 生成 typed 绑定 proof，逐字段核验
    proof = ev.get("verified_proof")
    assert isinstance(proof, VerifiedNoStartProof)
    assert proof.task_id == tid
    assert proof.effect_key == ekey
    assert proof.session_id == "design-happy"
    assert proof.reserved_ms == int(eff["updated_ms"]) == 5000
    assert proof.revision == int(store.get_task(tid)["version"]) == 1
    led_p = store.task_path(tid, "state", "sessions.jsonl")
    head_p = led_p.with_name(led_p.name + ".head.json")
    assert proof.ledger_sha256 == hashlib.sha256(
        led_p.read_bytes()).hexdigest()
    assert proof.head_sha256 == hashlib.sha256(
        head_p.read_bytes()).hexdigest()
    assert proof.head_count == 0
    assert proof.probe_source == "docker_ps_a" and proof.probe_trusted is True
    assert proof.verdict == "no_session_started"
    assert proof.session_start_absent is True
    assert proof.container_absent is True and proof.proxy_absent is True
    with pytest.raises(Exception):
        proof.task_id = "tampered"  # frozen
    # 直接构造被拒（唯一合法构造路径为 collector）
    with pytest.raises(TypeError):
        VerifiedNoStartProof(
            task_id=tid, effect_key=ekey, session_id="design-happy",
            reserved_ms=5000, revision=1, ledger_sha256="0" * 64,
            head_sha256="0" * 64, head_count=0, probe_source="injected",
            probe_trusted=True, verdict="no_session_started",
            session_start_absent=True, container_absent=True,
            proxy_absent=True, checked_utc="2026-12-24T00:00:00Z",
            details_json="{}")
    out = LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert out["state"] == "aborted_before_start"
    closure = store.effect(tid, ekey)["detail"]["closure"]
    assert closure["proof"]["effect_key"] == ekey
    assert closure["proof"]["session_id"] == "design-happy"
    assert closure["proof"]["ledger_sha256"] == proof.ledger_sha256
    assert closure["proof"]["head_sha256"] == proof.head_sha256


def test_w3_forged_complete_evidence_mapping_rejected(tmp_path):
    """负控 (a)：完整伪造 evidence（字段齐全、四项全 True）调低层结案被拒。"""
    from orchestrator.product.no_start_proof import VerifiedNoStartProof
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 伪造完整 evidence")
    ekey = _seed_reserved(store, tid, "design-forged")
    eff = store.effect(tid, ekey)
    forged = {
        "task_id": tid, "effect_key": ekey, "session_id": "design-forged",
        "reserved_session_id": "design-forged",
        "reserved_ms": int(eff["updated_ms"]), "revision": 1,
        "ledger_sha256": "a" * 64, "head_sha256": "b" * 64, "head_count": 0,
        "probe_source": "injected", "probe_trusted": True,
        "verdict": "no_session_started", "session_start_absent": True,
        "container_absent": True, "proxy_absent": True,
        "checked_utc": "2026-12-24T00:00:00Z", "details_json": "{}",
        "details": {"containers": {"count": 0}},
    }
    assert not hasattr(store, "mark_effect_aborted_before_start")
    for bad in (forged, {"verdict": "no_session_started",
                         "session_start_absent": True,
                         "container_absent": True, "proxy_absent": True},
                True, ["no_session_started"]):
        with pytest.raises(ProductError) as ei:
            store._mark_effect_aborted_before_start(bad)
        assert ei.value.code == "EVIDENCE_INSUFFICIENT"
        assert store.effect(tid, ekey)["state"] == "reserved"
    # 裸布尔/映射均非 VerifiedNoStartProof；对象也仅 collector 可建
    assert not isinstance(forged, VerifiedNoStartProof)


def test_w3_production_service_rejects_injected_empty_probe(tmp_path):
    """负控 (b)：完整空 probe 经生产 service 入口传入被拒绝（不得当作无容器证明）。"""
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 空 probe 注入拒绝")
    ekey = _seed_reserved(store, tid, "design-probe")
    eff = store.effect(tid, ekey)
    task_state_before = store.get_task(tid)["state"]
    empty_probe = {"matching": [], "names": [], "count": 0,
                   "probe": "injected", "probe_trusted": True}
    with pytest.raises(TypeError):
        LS.reconcile_unstarted_session_budget_effect(
            store, tid, ekey, container_probe=lambda _t: empty_probe)
    assert store.effect(tid, ekey)["state"] == "reserved"
    with pytest.raises(TypeError):
        LS.reconcile_unstarted_session_budget_effects(
            store, tid, container_probe=lambda _t: empty_probe)
    assert store.effect(tid, ekey)["state"] == "reserved"
    with pytest.raises(TypeError):
        LS.collect_unstarted_session_evidence(
            store, tid, eff, container_probe=lambda _t: empty_probe)
    with pytest.raises(TypeError):
        LS.open_task_revision(cfg, tid, reason="probe-injection",
                              effect_container_probe=lambda _t: empty_probe)
    assert store.effect(tid, ekey)["state"] == "reserved"
    assert store.get_task(tid)["state"] == task_state_before


def test_w3_proxy_dir_absent_or_whitespace_fails_closed(
        tmp_path, monkeypatch):
    """负控：代理日志目录 absent / 空目录 / 仅空白文件均 fail-closed。"""
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 代理日志缺/空白")
    _write_live_state(store, tid, [])
    _write_empty_trusted_ledger(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    ekey = _seed_reserved(store, tid, "design-proxy")
    # 1) 目录 absent
    with pytest.raises(ProductError) as ei:
        LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert ei.value.code == "EVIDENCE_INSUFFICIENT"
    assert store.effect(tid, ekey)["state"] == "reserved"
    # 2) 目录存在但无 *.jsonl
    pdir = store.task_path(tid, "evidence",
                           "live_sessions/sessions/proxy_logs")
    pdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with pytest.raises(ProductError) as ei2:
        LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert ei2.value.code == "EVIDENCE_INSUFFICIENT"
    # 3) 文件仅空白/换行
    (pdir / "proxy_logs_auth_proxy.jsonl").write_text("   \n\t\n\n",
                                                      encoding="utf-8")
    with pytest.raises(ProductError) as ei3:
        LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert ei3.value.code == "EVIDENCE_INSUFFICIENT"
    assert store.effect(tid, ekey)["state"] == "reserved"
    # 有效预留前记录后可通过
    _write_proxy_fixture(store, tid)
    out = LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert out["state"] == "aborted_before_start"


def test_w3_proof_binding_mismatch_rejected_in_cas(tmp_path, monkeypatch):
    """CAS 内绑定校验：task/effect/session/reserved_ms/revision 任一不符拒绝。"""
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    # revision mismatch：collector 出 proof 后任务版本递增
    tid1, _ = RV._approved_task(store, cfg, "W3 binding revision")
    _write_live_state(store, tid1, [])
    _write_empty_trusted_ledger(store, tid1)
    _write_proxy_fixture(store, tid1)
    e1 = _seed_reserved(store, tid1, "design-b1")
    proof1 = LS.collect_unstarted_session_evidence(
        store, tid1, store.effect(tid1, e1))["verified_proof"]
    store.bump_version(tid1)
    with pytest.raises(ProductError) as ei1:
        store._mark_effect_aborted_before_start(proof1)
    assert ei1.value.code == "PROOF_BINDING_MISMATCH"
    assert store.effect(tid1, e1)["state"] == "reserved"
    # session_id mismatch：proof 后 DB detail session_id 被改
    tid2, _ = RV._approved_task(store, cfg, "W3 binding session")
    _write_live_state(store, tid2, [])
    _write_empty_trusted_ledger(store, tid2)
    _write_proxy_fixture(store, tid2)
    e2 = _seed_reserved(store, tid2, "design-b2")
    proof2 = LS.collect_unstarted_session_evidence(
        store, tid2, store.effect(tid2, e2))["verified_proof"]
    with store._tx() as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE side_effects SET detail_json=? WHERE task_id=?"
            " AND effect_key=?",
            (json.dumps({"session_id": "design-other", "phase": "design"}),
             tid2, e2))
    with pytest.raises(ProductError) as ei2:
        store._mark_effect_aborted_before_start(proof2)
    assert ei2.value.code == "PROOF_BINDING_MISMATCH"
    assert store.effect(tid2, e2)["state"] == "reserved"
    # reserved_ms mismatch：proof 后 DB updated_ms 被改
    tid3, _ = RV._approved_task(store, cfg, "W3 binding reserved_ms")
    _write_live_state(store, tid3, [])
    _write_empty_trusted_ledger(store, tid3)
    _write_proxy_fixture(store, tid3)
    e3 = _seed_reserved(store, tid3, "design-b3")
    proof3 = LS.collect_unstarted_session_evidence(
        store, tid3, store.effect(tid3, e3))["verified_proof"]
    with store._tx() as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE side_effects SET updated_ms=updated_ms+1"
            " WHERE task_id=? AND effect_key=?", (tid3, e3))
    with pytest.raises(ProductError) as ei3:
        store._mark_effect_aborted_before_start(proof3)
    assert ei3.value.code == "PROOF_BINDING_MISMATCH"
    assert store.effect(tid3, e3)["state"] == "reserved"


# ------------------------------ W4 仅可信时结算 ------------------------------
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


def test_w4_reconcile_and_reopen_refuse_unknown_or_active_holdings(tmp_path):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    # unknown 副作用：reconcile 与 open_task_revision 均拒绝，reserved 不被动
    tid, _ = RV._approved_task(store, cfg, "W4 unknown 拒绝重开")
    RV._write_state(store, tid, [])
    # 空基线
    from tests.product.test_core_d_revision_attempt import (
        _seed_trusted_empty_baseline)
    _seed_trusted_empty_baseline(store, tid)
    RV._deliver_blocked(store, tid)
    k_unk = TaskStore.effect_key(tid, 1, "session-design", "u" * 64)
    store.reserve_effect(tid, k_unk, "session_budget",
                         payload={"session_id": "design-u", "phase": "design"})
    store.mark_effect_unknown(tid, k_unk, detail={"lost": True})
    k_res = TaskStore.effect_key(tid, 1, "session-design", "r" * 64)
    store.reserve_effect(tid, k_res, "session_budget",
                         payload={"session_id": "design-r", "phase": "design"},
                         now_ms=1798093850268)
    with pytest.raises(ProductError) as ei:
        LS.reconcile_unstarted_session_budget_effects(store, tid)
    assert ei.value.code == "REVISION_EFFECTS_UNRECONCILED"
    assert store.effect(tid, k_res)["state"] == "reserved"
    with pytest.raises(ProductError) as ei2:
        LS.open_task_revision(cfg, tid, reason="must-stop")
    assert ei2.value.code == "REVISION_EFFECTS_UNRECONCILED"
    assert store.get_task(tid)["state"] == "delivered"
    assert store.effect(tid, k_res)["state"] == "reserved"
    # starting 副作用同样拒绝
    k_st = TaskStore.effect_key(tid, 1, "session-design", "s" * 64)
    store.reserve_effect(tid, k_st, "session_budget",
                         payload={"session_id": "design-s", "phase": "design"})
    store.begin_effect(tid, k_st)
    with pytest.raises(ProductError) as ei3:
        LS.reconcile_unstarted_session_budget_effects(store, tid)
    assert ei3.value.code == "REVISION_EFFECTS_UNRECONCILED"

    # 活动 lease / 活动 slot → 拒绝重开
    tid2, _ = RV._approved_task(store, cfg, "W4 active slot 拒绝重开")
    _seed_trusted_empty_baseline(store, tid2)
    RV._deliver_blocked(store, tid2)
    import time
    nowms = int(time.time() * 1000)
    with store._tx() as conn:  # noqa: SLF001 - 构造带活动租约/槽的损坏态
        conn.execute(
            "INSERT INTO global_slot(slot_id, task_id, owner, generation,"
            " acquired_ms, expires_ms, heartbeat_ms, progress_ms)"
            " VALUES(1,?,?,?,?,?,?,NULL) ON CONFLICT(slot_id) DO UPDATE SET"
            " task_id=excluded.task_id, owner=excluded.owner,"
            " generation=excluded.generation, acquired_ms=excluded.acquired_ms,"
            " expires_ms=excluded.expires_ms, heartbeat_ms=excluded.heartbeat_ms",
            (tid2, "other-owner", 1, nowms, nowms + 60_000, nowms))
        conn.execute(
            "UPDATE tasks SET lease_owner=?, lease_expires_ms=? WHERE task_id=?",
            ("other-owner", nowms + 60_000, tid2))
    with pytest.raises(ProductError) as ei4:
        LS.open_task_revision(cfg, tid2, reason="must-stop-active")
    assert ei4.value.code == "REVISION_SOURCE_ACTIVE"
    assert store.get_task(tid2)["state"] == "delivered"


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


def test_w5_stale_worker_terminal_writes_rejected_new_state_preserved(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "W5 旧 worker 拒绝写入")
    svc_old = LS.LiveProductionService(cfg, contract=contract,
                                       owner="old-owner")
    slot = store.acquire_execution_slot(tid, "old-owner", 60)
    old_gen = int(slot["lease_generation"])
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "old", "media": [],
           "candidates": [], "qualification": "q"}
    out = svc_old._publish(tid, "old-owner", old_gen, doc, "success",
                           hold_slot=True)
    assert out["published"] is True
    # 运行代次 fence 不得用于终态写入；发布后必须使用 delivery fence
    with pytest.raises(ProductError) as ei_run:
        svc_old._save_state(tid, {"marker": "run-fence-late"},
                            fence=("old-owner", old_gen))
    assert ei_run.value.code == "FENCED_OUT"
    df_old = store.delivery_fence(tid)
    assert df_old is not None and df_old["owner"] == "old-owner"
    delivery_old = ("delivery", "old-owner", int(df_old["generation"]))
    svc_old._save_state(tid, {"marker": "old"}, fence=delivery_old)
    svc_old._write_report(tid, doc)
    assert store.global_slot()["task_id"] == tid
    svc_old._release_write_fence(tid, "old-owner", old_gen)
    assert store.global_slot()["task_id"] is None
    assert store.delivery_fence(tid) is None

    # 新代次接管：revision 重开后取得新 generation 并写入新状态/报告
    rev = LS.open_task_revision(cfg, tid, reason="new-gen")
    assert rev["task"]["state"] == "queued"
    slot_new = store.acquire_execution_slot(tid, "new-owner", 60)
    new_gen = int(slot_new["lease_generation"])
    assert new_gen > old_gen
    svc_new = LS.LiveProductionService(cfg, contract=contract,
                                       owner="new-owner")
    svc_new._save_state(tid, {"marker": "new"}, fence=("new-owner", new_gen))
    new_state_path = store.task_path(tid, "state", "live_service_state.json")
    new_state_bytes = new_state_path.read_bytes()
    assert json.loads(new_state_bytes)["marker"] == "new"
    # 新代次可写报告（写前先清旧报告验证拒绝不覆盖）
    report_path = store.task_path(tid, "result", "report.html")
    report_path.write_text("NEW-REPORT\n", encoding="utf-8")
    report_before = report_path.read_bytes()

    # 模拟旧 worker 在新代次写入后继续写 state / report / signoff / 证据
    with pytest.raises(ProductError) as ei:
        svc_old._save_state(tid, {"marker": "old-late"},
                            fence=("old-owner", old_gen))
    assert ei.value.code == "FENCED_OUT"
    assert new_state_path.read_bytes() == new_state_bytes
    with pytest.raises(ProductError) as ei2:
        svc_old._write_report(tid, doc, fence=delivery_old)
    assert ei2.value.code == "FENCED_OUT"
    assert report_path.read_bytes() == report_before
    with pytest.raises(ProductError) as ei3:
        svc_old.poll_signoff(tid, timeout_s=0, fence=delivery_old)
    assert ei3.value.code == "FENCED_OUT"
    with pytest.raises(ProductError) as ei4:
        store.write_task_file_fenced(tid, "old-owner", old_gen,
                                     "evidence", "late.json", "{}\n")
    assert ei4.value.code == "FENCED_OUT"
    assert not store.task_path(tid, "evidence", "late.json").exists()
    with pytest.raises(ProductError) as ei5:
        svc_old.notify_result(tid, fence=delivery_old)
    assert ei5.value.code == "FENCED_OUT"
    assert new_state_path.read_bytes() == new_state_bytes
    with pytest.raises(ProductError) as ei6:
        svc_old._write_candidates_to_kb(
            tid, store.get_task(tid),
            [{"id": "C1", "candidate_version_digest": "d" * 64}],
            {"C1": {"approved": True, "operator_open_id": "human:owner",
                    "callback_id": "cb"}}, fence=delivery_old)
    assert ei6.value.code == "FENCED_OUT"
    assert new_state_path.read_bytes() == new_state_bytes


# ------------------------------ W6 linked retry 门槛 ------------------------------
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


def test_w6_retry_inherited_usage_reads_append_only_ledger_not_state(tmp_path):
    # state 被篡改为 0 会话/0 活动：仍必须从 append-only 会话账读取真实用量
    cfg, store, src = _retry_source(
        tmp_path, "ledger", state_sessions=[], state_active=0.0,
        state_repairs=0)
    out = LS.open_linked_retry(cfg, src, request_id="tok-w6-ledger")
    inh = out["inherited_usage"]
    assert inh["sessions"] == 1
    assert inh["active_seconds"] == 2407
    assert inh["raw_active_seconds"] == 2406.45
    assert inh["repairs"] == 0
    assert inh["provider_http_requests"] == 25
    assert inh["gateway_cost"] == "UNKNOWN"
    assert inh["usage_status"] == "UNKNOWN"

    # 源 live state 缺失：不读 state 也可创建（只用账本与权威快照）
    cfg2, store2, src2 = _retry_source(tmp_path, "nostate")
    store2.task_path(src2, "state", "live_service_state.json").unlink()
    out2 = LS.open_linked_retry(cfg2, src2, request_id="tok-w6-nostate")
    assert out2["created"] is True and out2["inherited_usage"]["sessions"] == 1

    # 账本缺失 / 缺链头 / 开放会话 / 零字节代理日志 → 账目不确定拒绝创建
    cfg3, store3, src3 = _retry_source(tmp_path, "noledger", make_ledger=False)
    with pytest.raises(ProductError) as ei:
        LS.open_linked_retry(cfg3, src3, request_id="tok-w6-noledger")
    assert ei.value.code == "RETRY_SOURCE_BUDGET_UNKNOWN"

    cfg4, store4, src4 = _retry_source(tmp_path, "nohead", write_head=False)
    with pytest.raises(ProductError) as ei2:
        LS.open_linked_retry(cfg4, src4, request_id="tok-w6-nohead")
    assert ei2.value.code == "RETRY_SOURCE_BUDGET_UNKNOWN"

    cfg5, store5, src5 = _retry_source(tmp_path, "open", sessions=[])
    # 只有 start 无 end 的开放会话
    _write_retry_ledger(store5, src5, [{
        "session_id": "design-open", "touchpoint": "b:design"}])
    # 手工删掉 session_end 行并重算链头，模拟开放会话账
    p5 = store5.task_path(src5, "state", "sessions.jsonl")
    lines = p5.read_text(encoding="utf-8").splitlines()
    from orchestrator.rsi_bridge.session_ledger import ZERO_HASH, _row_hash
    row0 = json.loads(lines[0])
    p5.write_text(json.dumps(row0, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")) + "\n", encoding="utf-8")
    hp5 = p5.with_name(p5.name + ".head.json")
    hp5.write_text(json.dumps({"count": 1, "head_sha256": _row_hash(row0)},
                              sort_keys=True) + "\n", encoding="utf-8")
    with pytest.raises(ProductError) as ei3:
        LS.open_linked_retry(cfg5, src5, request_id="tok-w6-open")
    assert ei3.value.code == "RETRY_SOURCE_BUDGET_UNKNOWN"

    cfg6, store6, src6 = _retry_source(tmp_path, "zeroproxy", proxy_n=0)
    pf = store6.task_path(src6, "evidence",
                          "live_sessions/sessions/proxy_logs")
    pf.mkdir(parents=True, exist_ok=True, mode=0o700)
    (pf / "proxy_logs_auth_proxy.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(ProductError) as ei4:
        LS.open_linked_retry(cfg6, src6, request_id="tok-w6-zeroproxy")
    assert ei4.value.code == "RETRY_SOURCE_BUDGET_UNKNOWN"

    # 缺失代理日志目录（有会话却无日志）→ 费用/请求数不确定，拒绝创建
    cfg7, store7, src7 = _retry_source(tmp_path, "noproxy", proxy_n=0)
    with pytest.raises(ProductError) as ei5:
        LS.open_linked_retry(cfg7, src7, request_id="tok-w6-noproxy")
    assert ei5.value.code == "RETRY_SOURCE_BUDGET_UNKNOWN"


def test_w6_retry_rejects_unknown_starting_and_active_holdings(tmp_path):
    import time
    # unknown 副作用
    cfg, store, src = _retry_source(tmp_path, "unknown")
    k = TaskStore.effect_key(src, 1, "session-design", "u" * 64)
    store.reserve_effect(src, k, "session_budget",
                         payload={"session_id": "design-u", "phase": "design"})
    store.mark_effect_unknown(src, k, detail={"lost": True})
    with pytest.raises(ProductError) as ei:
        LS.open_linked_retry(cfg, src, request_id="tok-w6-unknown")
    assert ei.value.code == "RETRY_SOURCE_EFFECTS_UNRECONCILED"

    # starting 副作用
    cfg2, store2, src2 = _retry_source(tmp_path, "starting")
    k2 = TaskStore.effect_key(src2, 1, "session-design", "s" * 64)
    store2.reserve_effect(src2, k2, "session_budget",
                          payload={"session_id": "design-s",
                                   "phase": "design"})
    store2.begin_effect(src2, k2)
    with pytest.raises(ProductError) as ei2:
        LS.open_linked_retry(cfg2, src2, request_id="tok-w6-starting")
    assert ei2.value.code == "RETRY_SOURCE_EFFECTS_UNRECONCILED"

    # 活动 lease
    cfg3, store3, src3 = _retry_source(tmp_path, "lease")
    nowms = int(time.time() * 1000)
    with store3._tx() as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE tasks SET lease_owner=?, lease_expires_ms=?"
            " WHERE task_id=?",
            ("prod-99999999-live", nowms + 600_000, src3))
    with pytest.raises(ProductError) as ei3:
        LS.open_linked_retry(cfg3, src3, request_id="tok-w6-lease")
    assert ei3.value.code == "RETRY_SOURCE_PROCESS_ACTIVE"

    # 活动 slot（源仍占全局执行槽）
    cfg4, store4, src4 = _retry_source(tmp_path, "slot")
    with store4._tx() as conn:  # noqa: SLF001
        conn.execute(
            "INSERT INTO global_slot(slot_id, task_id, owner, generation,"
            " acquired_ms, expires_ms, heartbeat_ms, progress_ms)"
            " VALUES(1,?,?,?,?,?,?,NULL) ON CONFLICT(slot_id) DO UPDATE SET"
            " task_id=excluded.task_id, owner=excluded.owner,"
            " generation=excluded.generation, acquired_ms=excluded.acquired_ms,"
            " expires_ms=excluded.expires_ms, heartbeat_ms=excluded.heartbeat_ms",
            (src4, "prod-99999999-live", 1, nowms, nowms + 600_000, nowms))
    with pytest.raises(ProductError) as ei4:
        LS.open_linked_retry(cfg4, src4, request_id="tok-w6-slot")
    assert ei4.value.code == "RETRY_SOURCE_PROCESS_ACTIVE"


def test_w6_retry_token_idempotent_timeout_concurrent_and_active_guard(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    cfg, store, src = _retry_source(tmp_path, "tok")
    first = LS.open_linked_retry(cfg, src, request_id="tok-w6-same")
    assert first["created"] is True
    again = LS.open_linked_retry(cfg, src, request_id="tok-w6-same")
    assert again["created"] is False and again["task_id"] == first["task_id"]
    assert again["status"] == "retry_existing"
    kids = [t for t in store.list_tasks() if t.get("revision_of") == src]
    assert len(kids) == 1
    # 不同 token 在存在未终态重试时拒绝
    with pytest.raises(ProductError) as ei:
        LS.open_linked_retry(cfg, src, request_id="tok-w6-other")
    assert ei.value.code == "RETRY_ACTIVE_EXISTS"

    # 并发相同 token 只产生一个子任务（屏障同时发起）
    cfg2, store2, src2 = _retry_source(tmp_path, "conc")
    barrier = threading.Barrier(8)

    def one(i):
        barrier.wait(timeout=10)
        return LS.open_linked_retry(cfg2, src2, request_id="tok-w6-conc")

    with ThreadPoolExecutor(max_workers=8) as ex:
        outs = list(ex.map(one, range(8)))
    ids = {o["task_id"] for o in outs}
    assert len(ids) == 1
    assert sum(1 for o in outs if o["created"]) == 1
    kids2 = [t for t in store2.list_tasks() if t.get("revision_of") == src2]
    assert len(kids2) == 1 and kids2[0]["task_id"] in ids


# ---------------------- §3.2 #1/#7 revision 崩溃原子性与排队可见性 ----------------------
def test_regression_07_open_revision_crash_before_sidecar_is_atomic(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "R7 revision 崩溃原子性")
    RV._write_state(store, tid, [], active=10.0)
    RV._deliver_blocked(store, tid)
    td = store.task_dir(tid)
    res_path = td / "result" / "result.json"
    state_path = td / "state" / "live_service_state.json"
    res_before = res_path.read_bytes()
    state_before = state_path.read_bytes()
    task_before = store.get_task(tid)
    real_write_json = LS._write_json

    def crash_on_sidecar(p, obj):
        if str(p).endswith("revision-2_opened.json"):
            raise RuntimeError("injected crash after queued before sidecar")
        return real_write_json(p, obj)

    monkeypatch.setattr(LS, "_write_json", crash_on_sidecar)
    with pytest.raises(RuntimeError) as ei:
        LS.open_task_revision(cfg, tid, reason="crash-r7")
    assert "injected crash" in str(ei.value)
    # 崩溃点：DB 不得停在 queued；结果/状态/归档/sidecar 必须回到崩溃前
    cur = store.get_task(tid)
    assert cur["state"] == task_before["state"]
    assert cur["result_status"] == task_before["result_status"]
    assert res_path.read_bytes() == res_before
    assert state_path.read_bytes() == state_before
    assert not (td / "evidence" / "revisions" /
                "revision-2_opened.json").exists()
    assert not (td / "result" / "revisions" / "r1_result.json").exists()
    # 解除注入后可正常重开（无残留半状态干扰）
    monkeypatch.setattr(LS, "_write_json", real_write_json)
    out = LS.open_task_revision(cfg, tid, reason="recovery-r7")
    assert out["task"]["state"] == "queued"
    assert out["state_update"]["revision"] == 2
    assert (td / "evidence" / "revisions" /
            "revision-2_opened.json").is_file()
    assert (td / "result" / "revisions" / "r1_result.json").is_file()


def test_regression_01_db_queued_visible_only_after_state_updated(
        tmp_path, monkeypatch):
    import time
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "R1 DB queued 与 state 竞态")
    RV._write_state(store, tid, [], active=10.0)
    RV._deliver_blocked(store, tid)
    state_path = store.task_path(tid, "state", "live_service_state.json")
    real_write_json = LS._write_json
    state_write_started = threading.Event()
    release_state_write = threading.Event()

    def slow_state_write(p, obj):
        if Path(p) == state_path:
            state_write_started.set()
            assert release_state_write.wait(timeout=5)
        return real_write_json(p, obj)

    monkeypatch.setattr(LS, "_write_json", slow_state_write)
    early_queued: list[bool] = []
    observed: dict = {}

    def watcher():
        s = TaskStore(cfg.root)
        try:
            assert state_write_started.wait(timeout=5)
            # 在 state 写入被阻塞的窗口内检查 DB 是否已提前对外可见 queued
            deadline = time.time() + 0.3
            while time.time() < deadline:
                if s.get_task(tid)["state"] == "queued":
                    early_queued.append(True)
                    break
                time.sleep(0.002)
            release_state_write.set()
            deadline = time.time() + 5
            while time.time() < deadline:
                if s.get_task(tid)["state"] == "queued":
                    observed["task_state"] = "queued"
                    observed["state_doc"] = json.loads(
                        state_path.read_text(encoding="utf-8"))
                    return
                time.sleep(0.002)
        finally:
            s.close()

    th = threading.Thread(target=watcher, daemon=True)
    th.start()
    try:
        out = LS.open_task_revision(cfg, tid, reason="race-r1")
    finally:
        release_state_write.set()
        th.join(timeout=8)
    assert out["task"]["state"] == "queued"
    assert early_queued == [], "DB queued 在 state/sidecar 写完前对外可见（竞态窗口）"
    assert observed.get("task_state") == "queued"
    # worker/观察者第一次看到 DB queued 时，state 文件必须已是新 revision + fresh flag
    assert observed["state_doc"]["revision"] == 2
    assert observed["state_doc"]["revision_fresh_pending"] is True

def test_regression_08_revision_refuses_lease_only_and_slot_only(tmp_path):
    import time
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    nowms = int(time.time() * 1000)
    # lease-only 活动
    tid1, _ = RV._approved_task(store, cfg, "R8 lease-only")
    RV._write_state(store, tid1, [], active=1.0)
    RV._deliver_blocked(store, tid1)
    with store._tx() as conn:  # noqa: SLF001
        conn.execute(
            "UPDATE tasks SET lease_owner=?, lease_expires_ms=?"
            " WHERE task_id=?", ("prod-99999999-x", nowms + 600_000, tid1))
    with pytest.raises(ProductError) as ei:
        LS.open_task_revision(cfg, tid1, reason="lease-only")
    assert ei.value.code == "REVISION_SOURCE_ACTIVE"
    assert store.get_task(tid1)["state"] == "delivered"
    # slot-only 活动
    tid2, _ = RV._approved_task(store, cfg, "R8 slot-only")
    RV._write_state(store, tid2, [], active=1.0)
    RV._deliver_blocked(store, tid2)
    with store._tx() as conn:  # noqa: SLF001
        conn.execute(
            "INSERT INTO global_slot(slot_id, task_id, owner, generation,"
            " acquired_ms, expires_ms, heartbeat_ms, progress_ms)"
            " VALUES(1,?,?,?,?,?,?,NULL) ON CONFLICT(slot_id) DO UPDATE SET"
            " task_id=excluded.task_id, owner=excluded.owner,"
            " generation=excluded.generation, acquired_ms=excluded.acquired_ms,"
            " expires_ms=excluded.expires_ms, heartbeat_ms=excluded.heartbeat_ms",
            (tid2, "other-owner", 1, nowms, nowms + 600_000, nowms))
    with pytest.raises(ProductError) as ei2:
        LS.open_task_revision(cfg, tid2, reason="slot-only")
    assert ei2.value.code == "REVISION_SOURCE_ACTIVE"
    assert store.get_task(tid2)["state"] == "delivered"


# ------------------------------ W5 housekeeping 与并发 revision 复审修复 ------------------------------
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


def test_regression_concurrent_revision_rollback_preserves_winner(
        tmp_path, monkeypatch):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "R 并发 revision 回滚 CAS")
    RV._write_state(store, tid, [], active=10.0)
    RV._deliver_blocked(store, tid)
    td = store.task_dir(tid)
    state_path = td / "state" / "live_service_state.json"
    sidecar_path = td / "evidence" / "revisions" / "revision-2_opened.json"
    sidecar_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    orig_state = state_path.read_bytes()
    winner_state = json.dumps({
        "schema": "simpraxis.product.live_service_state.v1",
        "task_id": tid, "revision": 2, "revision_fresh_pending": True,
        "revision_reason": "winner-caller", "winner": True,
        "sessions": [], "solve_attempts": 0, "repairs_used": 0,
        "active_seconds": 10.0, "start_task_bytes": 0},
        ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    winner_state_b = winner_state.encode("utf-8")
    winner_sidecar_b = (json.dumps({
        "task_id": tid, "revision": 2, "reason": "winner-caller",
        "winner": True}, ensure_ascii=False, indent=2, sort_keys=True) +
        "\n").encode("utf-8")
    real_write_json = LS._write_json
    injected = {"done": False}

    def crash_after_winner_overwrote(p, obj):
        if Path(p) == state_path and not injected["done"]:
            injected["done"] = True
            # 本调用者先写入自己的 state；随后并发胜者覆盖 state+sidecar
            real_write_json(p, obj)
            state_path.write_bytes(winner_state_b)
            sidecar_path.write_bytes(winner_sidecar_b)
            raise RuntimeError("loser crash after winner wrote")
        return real_write_json(p, obj)

    monkeypatch.setattr(LS, "_write_json", crash_after_winner_overwrote)
    with pytest.raises(RuntimeError) as ei:
        LS.open_task_revision(cfg, tid, reason="loser-caller")
    assert "loser crash" in str(ei.value)
    # 回滚按字节 CAS 只恢复自己的内容 → 胜者文件必须原样保留、不得被 orig 覆盖
    assert state_path.read_bytes() == winner_state_b
    assert state_path.read_bytes() != orig_state
    assert sidecar_path.read_bytes() == winner_sidecar_b
    # DB 已回滚保持 delivered；本次新建归档已清理
    assert store.get_task(tid)["state"] == "delivered"
    assert not (td / "result" / "revisions" / "r1_result.json").exists()


# ------------------------------ W5 _write_report / _run_session state fencing ------------------------------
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
def test_w6_retry_family_recursive_lineage_budget(tmp_path):
    from orchestrator.product.production import ProductionWorker  # noqa: F401
    cfg, store, root_tid = _retry_source(tmp_path, "lineage")
    # Root A own: sessions=1 active=2406.45 provider=25 (fixture)
    b_out = LS.open_linked_retry(cfg, root_tid, request_id="tok-lin-b")
    b_tid = b_out["task_id"]
    assert b_out["inherited_usage"]["sessions"] == 1
    _write_retry_ledger(store, b_tid, [{
        "session_id": "b-1", "touchpoint": "b:design", "elapsed_s": 100.0,
        "repair": False}])
    _write_retry_proxy(store, b_tid, 1)
    # 使 B 终态（blocked + result），以便从 B 开 grandchild C
    from orchestrator.product import contract_form as CF
    assert CF.write_task_contract(store, cfg, b_tid)["status"] == "ok"
    store.confirm_task(b_tid)
    store.queue_task(b_tid)
    lease_b = store.acquire_execution_slot(b_tid, "lineage-owner", 60)
    assert lease_b is not None
    store.deterministic_closeout(
        b_tid, {"schema": "simpraxis.product.live_result.v1",
                "task_id": b_tid, "status": "blocked",
                "detail": "lineage"}, result_status="resource_exhausted",
        owner="lineage-owner",
        generation=int(lease_b["lease_generation"]))
    c_out = LS.open_linked_retry(cfg, b_tid, request_id="tok-lin-c")
    c_tid = c_out["task_id"]
    inh_c = c_out["inherited_usage"]
    assert inh_c["sessions"] == 2
    assert inh_c["active_seconds"] == 2507  # ceil(2406.45 + 100)
    assert inh_c["family_root_task_id"] == root_tid
    assert set(inh_c["family_task_ids"]) == {root_tid, b_tid}
    _write_retry_ledger(store, c_tid, [{
        "session_id": "c-1", "touchpoint": "b:design", "elapsed_s": 50.0,
        "repair": False}])
    _write_retry_proxy(store, c_tid, 1)
    # C 未终态时，同源 sibling/后续 token 必须拒绝
    with pytest.raises(ProductError) as ei_active:
        LS.open_linked_retry(cfg, root_tid, request_id="tok-lin-busy")
    assert ei_active.value.code == "RETRY_ACTIVE_EXISTS"
    # 使 C 终态后从 A 再开 retry：必须递归计入 grandchild C 自耗 W
    store.confirm_task(c_tid)
    store.queue_task(c_tid)
    lease_c = store.acquire_execution_slot(c_tid, "lineage-owner", 60)
    assert lease_c is not None
    store.deterministic_closeout(
        c_tid, {"schema": "simpraxis.product.live_result.v1",
                "task_id": c_tid, "status": "blocked",
                "detail": "lineage"}, result_status="resource_exhausted",
        owner="lineage-owner",
        generation=int(lease_c["lease_generation"]))
    d_out = LS.open_linked_retry(cfg, root_tid, request_id="tok-lin-d")
    inh_d = d_out["inherited_usage"]
    assert inh_d["family_root_task_id"] == root_tid
    assert set(inh_d["family_task_ids"]) == {root_tid, b_tid, c_tid}
    assert inh_d["sessions"] == 3
    assert inh_d["raw_active_seconds"] == 2556.45
    assert inh_d["active_seconds"] == 2557  # ceil(2406.45 + 100 + 50)
    assert inh_d["provider_http_requests"] == 27


# ------------------------------ 复审补强：fence 类型/closeout/家族实时预算 ------------------------------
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


def test_w6_effective_budget_family_live_view_includes_new_child(tmp_path):
    from orchestrator.product import contract_form as CF
    cfg, store, root_tid = _retry_source(tmp_path, "effview")
    b_out = LS.open_linked_retry(cfg, root_tid, request_id="tok-eff-b")
    b_tid = b_out["task_id"]
    st_b = json.loads(store.task_path(
        b_tid, "state", "live_service_state.json").read_text())
    _write_retry_ledger(store, b_tid, [{
        "session_id": "b-1", "touchpoint": "b:design",
        "elapsed_s": 100.0, "repair": False}])
    _write_retry_proxy(store, b_tid, 1)
    # 使 B 终态以允许从 A 开新 child D
    assert CF.write_task_contract(store, cfg, b_tid)["status"] == "ok"
    store.confirm_task(b_tid)
    store.queue_task(b_tid)
    lease_b = store.acquire_execution_slot(b_tid, "eff-owner", 60)
    assert lease_b is not None
    store.deterministic_closeout(
        b_tid, {"schema": "simpraxis.product.live_result.v1",
                "task_id": b_tid, "status": "blocked", "detail": "eff"},
        result_status="resource_exhausted", owner="eff-owner",
        generation=int(lease_b["lease_generation"]))
    # 此前 B 的预算视图 = A+B = 2 会话 / ceil(2406.45+100)=2507
    svc = LS.LiveProductionService(cfg, contract={"title": "eff-budget"})
    assert svc._effective_usage(st_b, b_tid) == (2, 2507.0, 0)
    # A 再开新 child D，D 消耗 W=50s（记入权威账本）
    d_out = LS.open_linked_retry(cfg, root_tid, request_id="tok-eff-d")
    d_tid = d_out["task_id"]
    assert d_out["inherited_usage"]["sessions"] == 2
    _write_retry_ledger(store, d_tid, [{
        "session_id": "d-1", "touchpoint": "b:design",
        "elapsed_s": 50.0, "repair": False}])
    _write_retry_proxy(store, d_tid, 1)
    # B 的预算视图实时纳入家族新消耗 D：A+B+D = 3 会话 / ceil(2556.45)=2557
    assert svc._effective_usage(st_b, b_tid) == (3, 2557.0, 0)
    # 同样反映到上限检查（B 视图）
    st_b2 = json.loads(json.dumps(st_b))
    st_b2["sessions"] = []
    st_b2["active_seconds"] = 0.0
    assert svc._effective_usage(st_b2, b_tid)[0] == 3


# ------------------------------ P0/P1/P2 复审修复回归 ------------------------------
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


def test_p1_revision_and_linked_retry_family_mutex(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    cfg, store, root_tid = _retry_source(tmp_path, "mutex")
    rev_before = store.get_task(root_tid)
    child = LS.open_linked_retry(cfg, root_tid, request_id="tok-mutex-child")
    c_tid = child["task_id"]
    # 已创建 retry 子任务后，源任务不得被 revision 原地重开
    with pytest.raises(ProductError) as ei:
        LS.open_task_revision(cfg, root_tid, reason="rev-after-retry")
    assert ei.value.code == "REVISION_FAMILY_HAS_RETRY"
    assert store.get_task(root_tid)["state"] == rev_before["state"]
    assert not store.task_path(
        root_tid, "evidence",
        "revisions/revision-2_opened.json").is_file()
    # retry 子任务本身同样禁止 revision
    with pytest.raises(ProductError) as ei2:
        LS.open_task_revision(cfg, c_tid, reason="rev-of-retry")
    assert ei2.value.code == "REVISION_FAMILY_HAS_RETRY"

    # 并发 revision vs retry：同一家族锁串行化，二者不能同时成功
    cfg2, store2, src2 = _retry_source(tmp_path, "mutexconc")
    barrier = threading.Barrier(2)

    def do_revision():
        barrier.wait(timeout=10)
        try:
            LS.open_task_revision(cfg2, src2, reason="conc-rev")
            return "revision"
        except ProductError as exc:
            return f"error:{exc.code}"

    def do_retry():
        barrier.wait(timeout=10)
        try:
            LS.open_linked_retry(cfg2, src2, request_id="tok-conc-mutex")
            return "retry"
        except ProductError as exc:
            return f"error:{exc.code}"

    with ThreadPoolExecutor(max_workers=2) as ex:
        fr = ex.submit(do_revision)
        ft = ex.submit(do_retry)
        rr, rt = fr.result(timeout=20), ft.result(timeout=20)
    winners = [x for x in (rr, rt) if x in ("revision", "retry")]
    assert len(winners) == 1, (rr, rt)
    kids = [t for t in store2.list_tasks() if t.get("revision_of") == src2]
    if winners[0] == "retry":
        assert rr.startswith("error:REVISION_FAMILY_HAS_RETRY")
        assert len(kids) == 1 and store2.get_task(src2)["state"] == "delivered"
    else:
        assert rt in ("error:RETRY_SOURCE_NOT_TERMINAL",
                      "error:RETRY_ACTIVE_EXISTS"), rt
        assert kids == [] and store2.get_task(src2)["state"] == "queued"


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


def test_w3_collector_accounts_compensated_state_uncommitted_baseline(
        tmp_path, monkeypatch):
    from orchestrator.product.session_meter import SessionMeter
    import time
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "W3 补偿账本基线")
    m = SessionMeter(store.task_path(tid, "state", "sessions.jsonl"),
                     hard_cap_sessions=6)
    m.start_session(session_id="orphan-fenced", model="mock",
                    touchpoint="b:solve-1")
    m.finish_session(session_id="orphan-fenced", usage=None,
                     exit_status="OK", elapsed_s=1.0,
                     meta={"state_uncommitted": True,
                           "compensation": "fence_lost_before_state_write"})
    _write_live_state(store, tid, [])  # state 未记录该失权会话
    _write_proxy_fixture(store, tid)
    monkeypatch.setattr(LS, "_default_task_container_probe", lambda _t: [])
    future_ms = int(time.time() * 1000) + 3600_000
    ekey = _seed_reserved(store, tid, "design-new", reserved_ms=future_ms)
    ev = LS.collect_unstarted_session_evidence(
        store, tid, store.effect(tid, ekey))
    assert ev["verdict"] == "no_session_started"
    led_detail = ev["details"]["session_ledger"]
    assert led_detail["session_start_count"] == 1
    assert led_detail["state_sessions_count"] == 0
    assert led_detail["compensated_state_uncommitted_count"] == 1
    assert led_detail["baseline_ok"] is True
    out = LS.reconcile_unstarted_session_budget_effect(store, tid, ekey)
    assert out["state"] == "aborted_before_start"


# ------------------------------ H1/H2 复审修复回归 ------------------------------
def test_h1_cli_report_uses_delivery_fence_and_rejects_stale(
        tmp_path, capsys):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    # 1) 无竞争正常路径：CLI report 取得 delivery fence 生成报告
    tid, _ = RV._approved_task(store, cfg, "H1 report 正常")
    slot = store.acquire_execution_slot(tid, "pub-owner", 60)
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "ans", "media": [],
           "candidates": [], "qualification": "q"}
    store.fenced_publish(tid, "pub-owner", int(slot["lease_generation"]),
                         doc, "success")
    rc = CLI.main(["--config", str(cfgp), "report", tid])
    out = capsys.readouterr().out
    assert rc == 0 and "结论：" in out
    rp = store.task_path(tid, "result", "report.html")
    ep = store.task_path(tid, "result", "report_external.html")
    assert rp.is_file() and ep.is_file()
    # 2) 任务已 revision（新代次 queued）后旧 CLI report 被拒且文件不变
    tid2, _ = RV._approved_task(store, cfg, "H1 report stale")
    slot2 = store.acquire_execution_slot(tid2, "pub-owner2", 60)
    doc2 = dict(doc, task_id=tid2, answer="old")
    store.fenced_publish(tid2, "pub-owner2", int(slot2["lease_generation"]),
                         doc2, "success")
    LS.open_task_revision(cfg, tid2, reason="new-gen")
    rc2 = CLI.main(["--config", str(cfgp), "report", tid2])
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 2 and out2["error"] == "FENCED_OUT"
    assert not store.task_path(tid2, "result", "report.html").exists()
    assert not store.task_path(tid2, "result",
                               "report_external.html").exists()
    # 3) 新代次仍持有活动槽/租约时旧 CLI report 被拒，旧文件不动
    tid3, _ = RV._approved_task(store, cfg, "H1 report active holder")
    slot3 = store.acquire_execution_slot(tid3, "holder-owner", 60)
    doc3 = dict(doc, task_id=tid3, answer="held")
    store.fenced_publish(tid3, "holder-owner",
                         int(slot3["lease_generation"]), doc3, "success",
                         release_slot=False)
    old_ext = store.task_path(tid3, "result", "report_external.html")
    old_ext.write_bytes(b"OLD-EXT-FILE\n")
    rc3 = CLI.main(["--config", str(cfgp), "report", tid3])
    out3 = json.loads(capsys.readouterr().out)
    assert rc3 == 2 and out3["error"] == "FENCED_OUT"
    assert not store.task_path(tid3, "result", "report.html").exists()
    assert old_ext.read_bytes() == b"OLD-EXT-FILE\n"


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
