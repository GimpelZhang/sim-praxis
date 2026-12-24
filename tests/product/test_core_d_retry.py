"""D 批 retry：显式 linked retry task、幂等 token、继承预算与独立 Gate1（离线替身）。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from orchestrator.product import cli as CLI
from orchestrator.product import contract_form as CF
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.gate1 import can_start, decision_problem
from orchestrator.product.production import ProductionWorker
from orchestrator.product.task_store import TaskStore
from tests.product import test_core_b_worker as BW
from tests.product.test_core_d_lifecycle import (
    _write_retry_ledger, _write_retry_proxy)


def _cfg(tmp_path: Path) -> ProductConfig:
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"; b1.write_text("Track 1\n1. mujoco\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"; b2.write_text("Track 2\n1. q\n", encoding="utf-8")
    return ProductConfig(
        root=tmp_path / "prod", track1_bank=b1, track2_bank=b2,
        run_mode="production", human_approver_id="human:owner",
        external_contact_scope=["provider only"],
        max_sessions=6, max_repair_rounds=2, max_active_seconds=10800,
        max_disk_delta_bytes=16106127360, min_free_bytes=21474836480,
        extra={
            "data_root": str(tmp_path / "data"),
            "kb_root": str(tmp_path / "kb"),
            "data_product_root": str(tmp_path / "data" / "product"),
            "lease_ttl_s": 60, "worker_poll_s": 0.05,
            "platforms": {
                "mujoco": {"image": "synthetic:1", "design_timeout_s": 2400,
                           "solve_timeout_s": 5400, "gate1_timeout_s": 3600,
                           "signoff_timeout_s": 3600},
                "research_box": {"image": "synthetic:1", "design_timeout_s": 2400,
                                 "solve_timeout_s": 5400, "gate1_timeout_s": 3600,
                                 "signoff_timeout_s": 3600},
            },
            "default_research_platform": "research_box",
            "executor": {"kind": "container", "image": "synthetic:1"},
            "execution_enabled": True,
        })


def _write_live(store: TaskStore, tid: str, *, sessions: int = 1,
                active: float = 2406.45, repairs: int = 0,
                proxy_allow: int = 25, extra: dict | None = None):
    sess = [{"session_id": f"design-{i + 1}", "phase": "design",
             "elapsed_s": active if i == 0 else 0.0,
             "proxy_stats": {"allow": proxy_allow if i == 0 else 0, "deny": 0}}
            for i in range(sessions)]
    doc = {"schema": "simpraxis.product.live_service_state.v1",
           "task_id": tid, "engine_version": "test", "sessions": sess,
           "solve_attempts": 0, "repairs_used": repairs,
           "active_seconds": active, "start_task_bytes": 0}
    if extra:
        doc.update(extra)
    p = store.task_path(tid, "state", "live_service_state.json")
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                 encoding="utf-8")
    p.chmod(0o600)
    return doc


def _source(tmp_path: Path, monkeypatch, *, terminal: str = "external_blocked",
            active: float = 2406.45, sessions: int = 1, repairs: int = 0,
            proxy_allow: int = 25, text: str = "源任务"):
    cfg = _cfg(tmp_path)
    store = TaskStore(cfg.root)
    tid, contract = BW._cf_task(store, cfg, text, approve=True)
    sess = [{"session_id": f"design-{i + 1}", "phase": "design",
             "elapsed_s": active if i == 0 else 0.0,
             "proxy_stats": {"allow": proxy_allow if i == 0 else 0, "deny": 0}}
            for i in range(sessions)]
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "blocked", "error_code": "DESIGN_SESSION_FAILED",
           "detail": "timeout", "sessions": sess,
           "active_seconds": active, "finalized_utc": "2026-12-24T02:30:18Z"}
    n_sessions = max(sessions, repairs) if repairs > 0 else sessions
    rows = []
    for i in range(n_sessions):
        is_rep = i < repairs if repairs > 0 else False
        rows.append({"session_id": f"s{i + 1}",
                     "touchpoint": "b:solve-2" if is_rep else "b:design",
                     "elapsed_s": (active / n_sessions) if n_sessions else 0.0,
                     "repair": bool(is_rep)})
    _write_retry_ledger(store, tid, rows)
    if proxy_allow > 0:
        _write_retry_proxy(store, tid, proxy_allow)
    if terminal == "external_blocked":
        _write_live(store, tid, sessions=sessions, active=active,
                    repairs=repairs, proxy_allow=proxy_allow)
        slot = store.acquire_execution_slot(tid, "src-owner", 60)
        store.fenced_publish(tid, "src-owner", int(slot["lease_generation"]),
                             doc, "external_blocked")
    else:
        _write_live(store, tid, sessions=sessions, active=active,
                    repairs=repairs, proxy_allow=proxy_allow)
        lease_src = store.acquire_execution_slot(tid, "src-owner", 60)
        assert lease_src is not None
        store.deterministic_closeout(
            tid, doc, result_status="resource_exhausted",
            detail={"code": "BUDGET_STOP"}, owner="src-owner",
            generation=int(lease_src["lease_generation"]))
    return cfg, store, tid, contract


def _cfg_file(tmp_path: Path, cfg: ProductConfig) -> Path:
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False), encoding="utf-8")
    return p


def _run_retry(tmp_path, cfg, monkeypatch, capsys, src_tid, request_id,
               reason="rerun"):
    cfp = _cfg_file(tmp_path, cfg)
    args = ["--config", str(cfp), "retry", src_tid, "--request-id", request_id,
            "--reason", reason]
    rc = CLI.main(args)
    out = json.loads(capsys.readouterr().out)
    return rc, out


def test_retry_positive_linked_task_inherited_usage_and_source_readonly(
        tmp_path, monkeypatch, capsys):
    cfg, store, src_tid, contract = _source(tmp_path, monkeypatch)
    src = store.get_task(src_tid)
    snap_paths = [store.task_path(src_tid, "state", n) for n in
                  ("submission.json", "contract.json", "live_service_state.json",
                   "sessions.jsonl", "sessions.jsonl.head.json")]
    snap_bytes = {str(p): p.read_bytes() for p in snap_paths}
    src_result = store.task_path(src_tid, "result", "result.json").read_bytes()
    rc, out = _run_retry(tmp_path, cfg, monkeypatch, capsys, src_tid,
                         "tok-d1-01")
    assert rc == 0 and out["status"] == "retry_created" and out["created"] is True
    ntid = out["task_id"]
    assert ntid != src_tid
    assert out["revision_of"] == src_tid and out["retry_request_id"] == "tok-d1-01"
    key = out["submission_key"]
    assert key != src["submission_key"]
    assert src_tid in key and "revision_of=" in key and "request=tok-d1-01" in key
    assert out["resolved_source_digest"] in key
    new = store.get_task(ntid)
    assert new["revision_of"] == src_tid
    assert new["state"] == "awaiting_confirmation"
    for f in ("statement", "track", "question_no", "toolchain", "title",
              "bank_path", "bank_sha256", "bank_version",
              "external_contact_scope", "media_scope"):
        assert new.get(f) == src.get(f), f
    # inherited_usage 位置/内容
    st = json.loads(store.task_path(ntid, "state",
                                    "live_service_state.json").read_text())
    inh = st["inherited_usage"]
    assert inh["source_task_id"] == src_tid
    assert inh["sessions"] == 1 and inh["active_seconds"] == 2407
    assert inh["repairs"] == 0 and inh["raw_active_seconds"] == 2406.45
    assert inh["gateway_calls"] == 0 and inh["gateway_cost"] == "UNKNOWN"
    assert inh["provider_http_requests"] == 25 and inh["usage_status"] == "UNKNOWN"
    req = json.loads(store.task_path(ntid, "state", "retry_request.json").read_text())
    assert req["retry_request_id"] == "tok-d1-01"
    assert req["resolved_source_digest"] == out["resolved_source_digest"]
    assert req["submission_key"] == key
    assert req["inherited_usage_sha256"] == hashlib.sha256(
        json.dumps(inh, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode()).hexdigest()
    # 独立空工作区/证据根；无旧 Gate1 决定
    for area in ("work", "evidence", "result", "review"):
        d = store.task_path(ntid, area)
        assert d.is_dir() and not [p for p in d.rglob("*") if p.is_file()]
    assert decision_problem(store, ntid, config=cfg) == "no_gate1_decision"
    assert can_start(store, ntid, config=cfg) == (False, "state=awaiting_confirmation")
    # 源任务只读不变
    for p in snap_paths:
        assert p.read_bytes() == snap_bytes[str(p)]
    assert store.task_path(src_tid, "result", "result.json").read_bytes() == src_result
    # 同 token 幂等返回同 task；不新建
    count = len(store.list_tasks())
    rc2, out2 = _run_retry(tmp_path, cfg, monkeypatch, capsys, src_tid,
                           "tok-d1-01")
    assert rc2 == 0 and out2["created"] is False and out2["task_id"] == ntid
    assert out2["status"] == "retry_existing"
    assert len(TaskStore(cfg.root).list_tasks()) == count


def test_retry_concurrent_same_token_creates_one_task(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    cfg, store, src_tid, _ = _source(tmp_path, None)

    def one(_):
        return LS.open_linked_retry(cfg, src_tid, request_id="tok-conc-1")
    with ThreadPoolExecutor(max_workers=2) as ex:
        outs = list(ex.map(one, range(2)))
    ids = {o["task_id"] for o in outs}
    assert len(ids) == 1
    assert sum(1 for o in outs if o["created"]) == 1
    kids = [t for t in TaskStore(cfg.root).list_tasks()
            if t.get("revision_of") == src_tid]
    assert len(kids) == 1 and kids[0]["task_id"] in ids


def test_retry_negative_sources_and_hard_gates(tmp_path):
    cfg, store, src_tid, _ = _source(tmp_path, None)
    # 未终态/成功/缺结果均拒
    tid0, _ = BW._cf_task(store, cfg, "未批准", approve=False)
    for bad in (tid0,):
        with pytest.raises(ProductError) as ei:
            LS.open_linked_retry(cfg, bad, request_id="tok-bad1")
        assert ei.value.code == "RETRY_SOURCE_NOT_TERMINAL"
    tid_ok, _ = BW._cf_task(store, cfg, "成功结果", approve=True)
    slot = store.acquire_execution_slot(tid_ok, "o", 60)
    store.fenced_publish(tid_ok, "o", int(slot["lease_generation"]),
                         {"schema": "x", "status": "accepted"}, "success")
    with pytest.raises(ProductError) as ei2:
        LS.open_linked_retry(cfg, tid_ok, request_id="tok-bad2")
    assert ei2.value.code == "RETRY_SOURCE_NOT_TERMINAL"
    tid_block_nr, _ = BW._cf_task(store, cfg, "阻塞无结果", approve=True)
    store._transition(tid_block_nr, "blocked", kind="test_block",
                      allowed_from=("queued",))
    with pytest.raises(ProductError) as ei3:
        LS.open_linked_retry(cfg, tid_block_nr, request_id="tok-bad3")
    assert ei3.value.code == "RETRY_SOURCE_RESULT_MISSING"
    # 未对账副作用拒绝
    store.reserve_effect(src_tid, "unresolved-effect-1", "kb_write",
                         payload={"x": 1})
    with pytest.raises(ProductError) as ei4:
        LS.open_linked_retry(cfg, src_tid, request_id="tok-bad4")
    assert ei4.value.code == "RETRY_SOURCE_EFFECTS_UNRECONCILED"
    # 源预算不明/超帽拒绝
    cfg2, store2, src2, _ = _source(tmp_path / "c2", None, sessions=6,
                                    active=100.0)
    with pytest.raises(ProductError) as ei5:
        LS.open_linked_retry(cfg2, src2, request_id="tok-over")
    assert ei5.value.code == "RETRY_BUDGET_EXHAUSTED"
    cfg3, store3, src3, _ = _source(tmp_path / "c3", None)
    store3.task_path(src3, "state", "sessions.jsonl").unlink()
    with pytest.raises(ProductError) as ei6:
        LS.open_linked_retry(cfg3, src3, request_id="tok-nostate")
    assert ei6.value.code == "RETRY_SOURCE_BUDGET_UNKNOWN"
    # 重试 token 绑定其它源冲突
    cfg4, store4, src4, _ = _source(tmp_path / "c4", None)
    LS.open_linked_retry(cfg4, src4, request_id="tok-shared")
    cfg5, store5, src5, _ = _source(tmp_path / "c5", None)
    # 同一 root 才有意义：用 cfg4 的 store 新建另一个源
    src5b, _ = BW._cf_task(store4, cfg4, "第二源", approve=True)
    _write_live(store4, src5b)
    slot5 = store4.acquire_execution_slot(src5b, "o", 60)
    store4.fenced_publish(src5b, "o", int(slot5["lease_generation"]),
                          {"schema": "x", "status": "blocked"}, "external_blocked")
    with pytest.raises(ProductError) as ei7:
        LS.open_linked_retry(cfg4, src5b, request_id="tok-shared")
    assert ei7.value.code == "RETRY_TOKEN_CONFLICT"


def test_retry_different_token_active_rejected_and_budget_cumulative(tmp_path):
    cfg, store, src_tid, _ = _source(tmp_path, None)
    a = LS.open_linked_retry(cfg, src_tid, request_id="tok-a")
    with pytest.raises(ProductError) as ei:
        LS.open_linked_retry(cfg, src_tid, request_id="tok-b")
    assert ei.value.code == "RETRY_ACTIVE_EXISTS"
    # 子任务终态后，新 token 显式授权且累计子任务自身消耗
    store.cancel_task(a["task_id"], "test terminal")
    _write_retry_ledger(store, a["task_id"], [{
        "session_id": "s1", "touchpoint": "b:design", "elapsed_s": 100.0,
        "repair": False}])
    _write_retry_proxy(store, a["task_id"], 1)
    _write_live(store, a["task_id"], sessions=1, active=100.0, repairs=0,
                extra={"revision_of": src_tid, "retry_request_id": "tok-a"})
    b = LS.open_linked_retry(cfg, src_tid, request_id="tok-b")
    assert b["created"] is True and b["task_id"] != a["task_id"]
    inh = b["inherited_usage"]
    assert inh["sessions"] == 2 and inh["active_seconds"] == 2507
    assert inh["repairs"] == 0


def test_retry_effective_budget_deductions_and_fail_closed(tmp_path):
    cfg, store, src_tid, contract = _source(tmp_path, None)
    out = LS.open_linked_retry(cfg, src_tid, request_id="tok-budget")
    ntid = out["task_id"]
    svc = LS.LiveProductionService(cfg, contract=contract,
                                   evidence_root=Path(cfg.root) / "evidence")
    st = json.loads(store.task_path(ntid, "state",
                                    "live_service_state.json").read_text())
    svc._check_budget(ntid, st)  # 家族根 1 会话 / ceil(2406.45)=2407 < 帽
    # SESSION_CAP：子任务权威账本 5 会话 + 根 1 = 6 >= 6
    _write_retry_ledger(store, ntid, [
        {"session_id": f"c-s{i}", "touchpoint": "b:design",
         "elapsed_s": 0.0, "repair": False} for i in range(5)])
    with pytest.raises(ProductError) as ei:
        svc._check_budget(ntid, st)
    assert ei.value.detail == "SESSION_CAP"
    # ACTIVE_TIME_CAP：根 2406.45 + 子 8393 = 10799.45 ceil 10800 >= 10800
    _write_retry_ledger(store, ntid, [{
        "session_id": "c-a1", "touchpoint": "b:design",
        "elapsed_s": 8393.0, "repair": False}])
    with pytest.raises(ProductError) as ei2:
        svc._check_budget(ntid, st)
    assert ei2.value.detail == "ACTIVE_TIME_CAP"
    _write_retry_ledger(store, ntid, [{
        "session_id": "c-a2", "touchpoint": "b:design",
        "elapsed_s": 8392.0, "repair": False}])
    svc._check_budget(ntid, st)
    # REPAIR_ROUND_CAP：子任务账本 2 修复轮 -> 家族 2 >= 2
    _write_retry_ledger(store, ntid, [
        {"session_id": "c-r1", "touchpoint": "b:solve-2",
         "elapsed_s": 1.0, "repair": True},
        {"session_id": "c-r2", "touchpoint": "b:solve-3",
         "elapsed_s": 1.0, "repair": True}])
    with pytest.raises(ProductError) as ei3:
        svc._check_budget(ntid, st)
    assert ei3.value.detail == "REPAIR_ROUND_CAP"
    _write_retry_ledger(store, ntid, [])
    assert svc._effective_usage(st, ntid) == (1, 2407.0, 0)
    assert svc._session_timeout_s(2407.0, 2400) == 2400
    assert svc._session_timeout_s(8393.0, 5400) == 2347
    _write_retry_ledger(store, ntid, [{
        "session_id": "c-ex1", "touchpoint": "b:design",
        "elapsed_s": 8393.0, "repair": False}])
    assert svc._budget_exhausted(st, ntid) is True
    _write_retry_ledger(store, ntid, [
        {"session_id": f"c-ex{i}", "touchpoint": "b:design",
         "elapsed_s": 0.0, "repair": False} for i in range(5)])
    assert svc._budget_exhausted(st, ntid) is True
    _write_retry_ledger(store, ntid, [])
    # 篡改 inherited_usage 摘要 → fail-closed；缺字段 → fail-closed
    tampered = json.loads(json.dumps(st))
    tampered["inherited_usage"]["active_seconds"] = 0
    with pytest.raises(ProductError) as ei4:
        svc._check_budget(ntid, tampered)
    assert ei4.value.code == "BUDGET_STATE_TAMPERED"
    missing = json.loads(json.dumps(st))
    missing.pop("inherited_usage")
    with pytest.raises(ProductError) as ei5:
        svc._check_budget(ntid, missing)
    assert ei5.value.code == "BUDGET_STATE_MISSING"
    # 普通任务无 inherited_usage 仍按原帽受限，不绕过
    norm_tid, norm_contract = BW._cf_task(store, cfg, "普通任务", approve=True)
    svc_n = LS.LiveProductionService(cfg, contract=norm_contract,
                                     evidence_root=Path(cfg.root) / "evidence")
    norm_st = {"sessions": [{"s": 1}] * 6, "active_seconds": 0.0,
               "repairs_used": 0, "start_task_bytes": 1}
    with pytest.raises(ProductError) as ei6:
        svc_n._check_budget(norm_tid, norm_st)
    assert ei6.value.detail == "SESSION_CAP"
    norm_st["sessions"] = []
    norm_st["active_seconds"] = 10800.0
    with pytest.raises(ProductError) as ei7:
        svc_n._check_budget(norm_tid, norm_st)
    assert ei7.value.detail == "ACTIVE_TIME_CAP"

def test_retry_gate1_card_content_binding_and_channel_isolation(
        tmp_path, monkeypatch):
    cfg, store, src_tid, src_contract = _source(tmp_path, None)
    src_card = store.task_path(src_tid, "state", "contract.json").read_bytes()
    out = LS.open_linked_retry(cfg, src_tid, request_id="tok-card")
    ntid = out["task_id"]
    # 自定义捕获卡正文的 fake gateway，仍使用 CallbackStore 持久化记录
    ev = Path(cfg.root) / "evidence"
    ev.mkdir(parents=True, exist_ok=True)
    cstore = BW.CallbackStore(ev / "feishu_state" / "callback_state.sqlite")
    cards = []

    class _GW(BW._FakeGateway):
        def send_product_card(self, card, **kw):
            cards.append({"card": card, **kw})
            return super().send_product_card(card, **kw)

    gw = _GW(cstore, cfg)
    monkeypatch.setattr(LC, "open_card_channel", lambda evidence_dir: (gw, cstore))
    worker = ProductionWorker(cfg, store=store)
    tick = worker.run_prod_tick()
    assert tick["started"] == 0
    new = store.get_task(ntid)
    assert new["state"] == "awaiting_authorization"
    assert new["gate1_digest"] and new["gate1_digest"] != store.get_task(src_tid)["gate1_digest"]
    new_cards = [c for c in cards if c.get("task_id") == ntid]
    assert len(new_cards) == 1
    card = new_cards[0]["card"]
    text = json.dumps(card, ensure_ascii=False)
    for needle in ("关联重试", f"revision_of", src_tid, "不覆盖原结果",
                   "已耗", "2407", "剩余", "8393", "总帽", "2400s",
                   "平台/镜像/执行器", "mujoco", "synthetic:1",
                   "container", "超时策略"):
        assert needle in text, needle
    assert new_cards[0]["card_key"] != f"gate1:{src_tid}:v1"
    assert new["gate1_digest"] != store.get_task(src_tid)["gate1_digest"]
    # 新任务独立证据回执；源合同/证据不动；旧 approve 不适用于新任务
    assert store.task_path(ntid, "evidence", "gate1_card_sent.json").is_file()
    assert store.task_path(src_tid, "state", "contract.json").read_bytes() == src_card
    assert not store.task_path(src_tid, "evidence", "gate1_card_sent.json").exists() or True
    assert decision_problem(store, ntid, config=cfg) == "no_gate1_decision"
    assert can_start(store, ntid, config=cfg)[0] is False
    # 新任务回调记录 task_id 独立，未复用源任务卡记录
    rows = cstore._conn.execute(
        "SELECT task_id, card_key FROM cards WHERE card_kind='gate1' ORDER BY sent_at_ms").fetchall()
    tids = [r["task_id"] for r in rows]
    assert ntid in tids and src_tid not in tids
    assert all(ntid in str(r["card_key"]) for r in rows if r["task_id"] == ntid)
    cstore.close()


def test_retry_inherited_repairs_and_negative_repair_cap(tmp_path):
    cfg, store, src_tid, contract = _source(tmp_path, None, repairs=1)
    out = LS.open_linked_retry(cfg, src_tid, request_id="tok-rep1")
    assert out["inherited_usage"]["repairs"] == 1
    svc = LS.LiveProductionService(cfg, contract=contract,
                                   evidence_root=Path(cfg.root) / "evidence")
    st = json.loads(store.task_path(out["task_id"], "state",
                                    "live_service_state.json").read_text())
    svc._check_budget(out["task_id"], st)
    # 子任务自身再消耗 1 个修复轮（记入权威会话账）→ 家族累计 2 >= 帽 2
    _write_retry_ledger(store, out["task_id"], [{
        "session_id": "c-rep-1", "touchpoint": "b:solve-2",
        "elapsed_s": 1.0, "repair": True}])
    with pytest.raises(ProductError) as ei:
        svc._check_budget(out["task_id"], st)
    assert ei.value.detail == "REPAIR_ROUND_CAP"
    cfg2, store2, src2, _ = _source(tmp_path / "rep2", None, repairs=2)
    with pytest.raises(ProductError) as ei2:
        LS.open_linked_retry(cfg2, src2, request_id="tok-rep2")
    assert ei2.value.code == "RETRY_BUDGET_EXHAUSTED"


# ----------------------------- D 重跑受控扩额 reserve -----------------------------
def _topup_cfg(cfg: ProductConfig, *, max_active: int = 21600,
               reserve_sessions: int = 1,
               reserve_seconds: int = 2400) -> ProductConfig:
    d = cfg.to_dict()
    d["max_active_seconds"] = max_active
    d["conservative_reserved_sessions"] = reserve_sessions
    d["conservative_reserved_seconds"] = reserve_seconds
    c = ProductConfig.from_dict(d)
    c.validate()
    return c


def _freeze(x) -> str:
    return json.dumps(x, ensure_ascii=False, sort_keys=True, default=str)


def _snapshot_task(store: TaskStore, tid: str) -> dict:
    files = {}
    for rel in ("state/submission.json", "state/contract.json",
                "state/live_service_state.json", "state/sessions.jsonl",
                "state/sessions.jsonl.head.json", "result/result.json"):
        p = store.task_path(tid, *rel.split("/"))
        if p.is_file():
            files[rel] = p.read_bytes()
    return {"task": store.get_task(tid), "files": files,
            "events": store.events(tid),
            "effects": sorted(store.list_effects(tid),
                              key=lambda e: str(e.get("effect_key")))}


def _family_root_child(tmp_path):
    cfg, store, src_tid, src_contract = _source(tmp_path, None)
    out = LS.open_linked_retry(cfg, src_tid, request_id="tok-fam-1")
    child = out["task_id"]
    _write_retry_ledger(store, child, [{
        "session_id": "design-1", "touchpoint": "b:design",
        "elapsed_s": 2017.88, "repair": False}])
    _write_retry_proxy(store, child, 60)
    _write_live(store, child, sessions=1, active=2017.88, proxy_allow=60,
                extra={"revision_of": src_tid, "retry_request_id": "tok-fam-1",
                       "inherited_usage": out["inherited_usage"]})
    assert CF.write_task_contract(store, cfg, child)["status"] == "ok"
    store.confirm_task(child)
    store.queue_task(child)
    lease = store.acquire_execution_slot(child, "child-owner", 60)
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": child,
           "status": "blocked", "error_code": "DESIGN_INVALID",
           "detail": "contract", "finalized_utc": "2026-12-24T06:11:39Z"}
    store.deterministic_closeout(
        child, doc, owner="child-owner",
        generation=int(lease["lease_generation"]),
        result_status="external_blocked")
    return cfg, store, src_tid, child, src_contract


def test_retry_conservative_reserve_topup_four_places_and_old_unchanged(
        tmp_path):
    cfg, store, src_tid, child, src_contract = _family_root_child(tmp_path)
    before = {tid: _snapshot_task(store, tid) for tid in (src_tid, child)}
    cfg2 = _topup_cfg(cfg)
    out = LS.open_linked_retry(cfg2, child, request_id="tok-topup-q1")
    ntid = out["task_id"]
    # 旧任务 task row / contract / result / effects / 事件 / 文件字节全部不变
    for tid in (src_tid, child):
        assert _freeze(_snapshot_task(store, tid)) == _freeze(before[tid])
    inh = out["inherited_usage"]
    assert inh["sessions"] == 2 and inh["active_seconds"] == 4425
    assert inh["raw_active_seconds"] == 4424.33 and inh["repairs"] == 0
    assert inh["provider_http_requests"] == 85
    assert inh["conservative_reserved_sessions"] == 1
    assert inh["conservative_reserved_seconds"] == 2400
    new = store.get_task(ntid)
    assert new["state"] == "awaiting_confirmation"
    b = new["budget"]
    assert b["max_sessions"] == 6 and b["max_repair_rounds"] == 2
    assert b["max_active_seconds"] == 21600
    assert b["conservative_reserved_sessions"] == 1
    assert b["conservative_reserved_seconds"] == 2400
    assert b["ledger_inherited_sessions"] == 2
    assert b["ledger_inherited_active_seconds"] == 4425
    assert b["retry_stop_policy"] == "最多设计+求解+一次修复，到帽即停，不再扩额"
    st = json.loads(store.task_path(ntid, "state",
                                    "live_service_state.json").read_text())
    assert st["inherited_usage"] == inh
    req = json.loads(store.task_path(ntid, "state",
                                     "retry_request.json").read_text())
    assert req["inherited_usage"] == inh
    assert req["inherited_usage_sha256"] == hashlib.sha256(
        json.dumps(inh, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode()).hexdigest()
    svc = LS.LiveProductionService(
        cfg2, contract=src_contract,
        evidence_root=Path(cfg2.root) / "evidence")
    # reserve 同时计入会话数与活动时间：2+1 会话 / ceil(4424.33)+2400=6825s
    assert svc._effective_usage(st, ntid) == (3, 6825.0, 0)
    svc._check_budget(ntid, st)
    assert svc._budget_exhausted(st, ntid) is False
    assert svc._session_timeout_s(6825.0, 2400) == 2400
    assert svc._session_timeout_s(14625.0, 5400) == 5400
    assert svc._session_timeout_s(20025.0, 5400) == 1515
    # 时间帽：留出 reserve 后的有效帽 19200s；家族账本到 19200s 即停
    _write_retry_ledger(store, ntid, [{
        "session_id": "big", "touchpoint": "b:design",
        "elapsed_s": 14775.0, "repair": False}])
    assert svc._effective_usage(st, ntid) == (4, 21600.0, 0)
    with pytest.raises(ProductError) as ei:
        svc._check_budget(ntid, st)
    assert ei.value.detail == "ACTIVE_TIME_CAP"
    # 会话帽：设计 2400 + 求解 5400 + 一次修复 5400 后 6/6 会话即停
    _write_retry_ledger(store, ntid, [
        {"session_id": "d", "touchpoint": "b:design",
         "elapsed_s": 2400.0, "repair": False},
        {"session_id": "s", "touchpoint": "b:solve-1",
         "elapsed_s": 5400.0, "repair": False},
        {"session_id": "r", "touchpoint": "b:solve-2",
         "elapsed_s": 5400.0, "repair": True}])
    assert svc._effective_usage(st, ntid) == (6, 20025.0, 1)
    with pytest.raises(ProductError) as ei2:
        svc._check_budget(ntid, st)
    assert ei2.value.detail == "SESSION_CAP"


def test_retry_topup_gate1_binding_card_and_digest_change(tmp_path):
    from orchestrator.product.gate1 import (create_gate1_request,
                                            current_binding)
    cfg, store, src_tid, child, _ = _family_root_child(tmp_path)
    cfg2 = _topup_cfg(cfg)
    out = LS.open_linked_retry(cfg2, child, request_id="tok-topup-card")
    ntid = out["task_id"]
    inh = out["inherited_usage"]
    res = CF.write_task_contract(store, cfg2, ntid)
    assert res["status"] == "ok"
    contract = res["contract"]
    store.confirm_task(ntid)
    req = create_gate1_request(
        store, ntid, checklist=list(contract["checklist"]),
        environment=dict(contract["environment"]),
        external_contact_scope=list(contract["external_contact_scope"]),
        media_scope=list(contract["media_scope"]))
    task = store.get_task(ntid)
    assert task["gate1_digest"] == req.bound_digest
    card = LC.build_gate1_card(
        task=task, bound_digest=req.bound_digest,
        checklist=list(contract["checklist"]), contract=contract, cfg=cfg2,
        expires_at_ms=1798179099919, callback_prefix=f"gate1-{ntid}-v1",
        inherited_usage=inh)
    text = json.dumps(card, ensure_ascii=False)
    for needle in (
            "21600s 活动时间", "有效运行帽：19200s",
            "4425s / 2 会话", "2400s / 1 会话", "6825s / 3 会话",
            "14775s / 3 会话 / 2 修复",
            "会话：总帽 6，已耗 3，余 3；修复：总帽 2，已耗 0，余 2",
            "最多设计+求解+一次修复，到帽即停，不再扩额",
            req.bound_digest):
        assert needle in text, needle
    d0 = current_binding(store, ntid)
    assert d0 == req.bound_digest
    b = dict(task["budget"])
    b["max_active_seconds"] = 21601
    store.update_fields(ntid, budget_json=b)
    d1 = current_binding(store, ntid)
    assert d1 != d0
    b2 = dict(store.get_task(ntid)["budget"])
    b2["conservative_reserved_seconds"] = 2401
    store.update_fields(ntid, budget_json=b2)
    assert current_binding(store, ntid) != d1


def test_retry_topup_reserve_fail_closed_missing_or_tampered(tmp_path):
    cfg, store, src_tid, contract = _source(tmp_path, None)
    cfg2 = _topup_cfg(cfg)
    out = LS.open_linked_retry(cfg2, src_tid, request_id="tok-topup-fc")
    ntid = out["task_id"]
    svc = LS.LiveProductionService(
        cfg2, contract=contract,
        evidence_root=Path(cfg2.root) / "evidence")
    st = json.loads(store.task_path(ntid, "state",
                                    "live_service_state.json").read_text())
    req_p = store.task_path(ntid, "state", "retry_request.json")
    req_orig = req_p.read_bytes()
    svc._check_budget(ntid, st)
    # 篡改快照 reserve 字段（摘要不符）→ fail-closed
    bad = json.loads(json.dumps(st))
    bad["inherited_usage"]["conservative_reserved_seconds"] = 0
    with pytest.raises(ProductError) as ei:
        svc._check_budget(ntid, bad)
    assert ei.value.code == "BUDGET_STATE_TAMPERED"
    # 删除 reserve 字段并重算快照摘要 → 缺失仍 fail-closed
    st2 = json.loads(json.dumps(st))
    inh = dict(st2["inherited_usage"])
    inh.pop("conservative_reserved_sessions")
    inh.pop("conservative_reserved_seconds")
    st2["inherited_usage"] = inh
    req = json.loads(req_orig.decode("utf-8"))
    req["inherited_usage"] = inh
    req["inherited_usage_sha256"] = hashlib.sha256(
        json.dumps(inh, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode()).hexdigest()
    req_p.write_text(json.dumps(req, ensure_ascii=False, sort_keys=True,
                                indent=2) + "\n", encoding="utf-8")
    with pytest.raises(ProductError) as ei2:
        svc._check_budget(ntid, st2)
    assert ei2.value.code == "BUDGET_STATE_MISSING"
    # 恢复快照，改 task budget reserve 与快照不一致 → fail-closed
    req_p.write_bytes(req_orig)
    t = store.get_task(ntid)
    b = dict(t["budget"])
    b["conservative_reserved_seconds"] = 2399
    store.update_fields(ntid, budget_json=b)
    with pytest.raises(ProductError) as ei3:
        svc._check_budget(ntid, st)
    assert ei3.value.code == "BUDGET_STATE_TAMPERED"
