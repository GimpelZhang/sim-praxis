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
    st = svc._load_state(tid)
    svc._run_session(tid, st, phase="solve-1", session_id="solve-1",
                     workspace=ws, prompt="p", input_files={},
                     timeout_s=100, task=task)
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
    st = svc._load_state(tid)
    with pytest.raises(RuntimeError):
        svc._run_session(tid, st, phase="solve-1", session_id="solve-1",
                         workspace=ws, prompt="p", input_files={},
                         timeout_s=100, task=task)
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
    st2 = svc2._load_state(tid2)
    svc2._run_session(tid2, st2, phase="design", session_id="design-1",
                      workspace=ws2, prompt="p", input_files={},
                      timeout_s=100, task=task2)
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
    # 旧代次在持有期间可写；释放后槽清空
    store.write_task_file_fenced(tid, "old-owner", gen, "state",
                                 "probe.json", "{}\n")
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
    # 旧代次在未释放时仍可写自己的状态/报告
    svc_old._save_state(tid, {"marker": "old"}, fence=("old-owner", old_gen))
    svc_old._write_report(tid, doc)
    assert store.global_slot()["task_id"] == tid
    svc_old._release_write_fence(tid, "old-owner", old_gen)
    assert store.global_slot()["task_id"] is None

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
        svc_old._write_report(tid, doc, fence=("old-owner", old_gen))
    assert ei2.value.code == "FENCED_OUT"
    assert report_path.read_bytes() == report_before
    with pytest.raises(ProductError) as ei3:
        svc_old.poll_signoff(tid, timeout_s=0,
                             fence=("old-owner", old_gen))
    assert ei3.value.code == "FENCED_OUT"
    with pytest.raises(ProductError) as ei4:
        store.write_task_file_fenced(tid, "old-owner", old_gen,
                                     "evidence", "late.json", "{}\n")
    assert ei4.value.code == "FENCED_OUT"
    assert not store.task_path(tid, "evidence", "late.json").exists()
    with pytest.raises(ProductError) as ei5:
        svc_old.notify_result(tid, fence=("old-owner", old_gen))
    assert ei5.value.code == "FENCED_OUT"
    assert new_state_path.read_bytes() == new_state_bytes
    with pytest.raises(ProductError) as ei6:
        svc_old._write_candidates_to_kb(
            tid, store.get_task(tid),
            [{"id": "C1", "candidate_version_digest": "d" * 64}],
            {"C1": {"approved": True, "operator_open_id": "human:owner",
                    "callback_id": "cb"}}, fence=("old-owner", old_gen))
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
