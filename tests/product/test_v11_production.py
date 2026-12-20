"""SimPraxis 1.1 A 批 T1 离线验收：生产/演示分离、生产执行链、单活动槽、
代次 fencing、三态副作用、故障演练与通知分离（AC03–AC06）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from orchestrator.product.acceptance import record_quadrants
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.execution_health import (
    classify_health, health_from_watchdog)
from orchestrator.product.feishu_offline import MockFeishuTransport
from orchestrator.product.gate1 import (
    apply_decision, can_start, create_gate1_request, fixture_payload)
from orchestrator.product.modes import (
    claim_root_mode, is_toy_task, read_root_mode)
from orchestrator.product.production import (
    ContainerSessionRunner, ProductionHandler, ProductionWorker,
    RehearsalSessionRunner, SessionRoundRequest, SessionRoundResult)
from orchestrator.product.question_bank import parse_request, submission_key
from orchestrator.product.task_store import TaskStore
from orchestrator.product.toy_pipeline import submit_toy_task
from orchestrator.product.worker import Worker
from orchestrator.product.toy_pipeline import ToyHandler
from orchestrator.product.budget import BudgetExceeded
from orchestrator.product.acceptance import verify_claim

REPO = Path(__file__).resolve().parents[2]


def _write_banks(tmp: Path) -> tuple[Path, Path]:
    tmp.mkdir(parents=True, exist_ok=True)
    b1 = tmp / "bank1.txt"
    b1.write_text("Track 1: tools\n1. synth-tool\n合成工具链\n",
                  encoding="utf-8")
    b2 = tmp / "bank2.txt"
    b2.write_text("Track 2: questions\n1. 合成题面：验证离线合成目标是否达到？\n",
                  encoding="utf-8")
    return b1, b2


def _prod_cfg(tmp: Path, **kw) -> ProductConfig:
    b1, b2 = _write_banks(tmp)
    params = dict(root=tmp / "prod_root", track1_bank=b1, track2_bank=b2,
                  run_mode="production", human_approver_id="human:owner",
                  external_contact_scope=["none"],
                  authorized_link_hosts=[], max_sessions=4,
                  max_repair_rounds=1, max_active_seconds=5400)
    params.update(kw)
    cfg = ProductConfig(**params)
    cfg.validate()
    return cfg


def _kb(tmp: Path) -> Path:
    kb = tmp / "kb"
    (kb / "knowledge").mkdir(parents=True, exist_ok=True)
    (kb / "knowledge" / "guide.md").write_text(
        "# 合成知识\n\n稳定输出验证：在合成样例里检查误差上界与稳定窗。\n",
        encoding="utf-8")
    (kb / "LICENSE").write_text("Apache License 2.0\n", encoding="utf-8")
    return kb


def _host_eval(raw, ctx):
    return {"passed": bool(raw.get("ok") is True), "cases_total": 1}


def _builder(request: SessionRoundRequest, round_no: int,
             previous_error: str):
    ws = Path(request.workspace)
    ws.mkdir(parents=True, exist_ok=True, mode=0o700)
    tool = ws / "tool.py"
    tool.write_text("print('synthetic tool')\n", encoding="utf-8")
    frame = ws / "frame.png"
    frame.write_bytes(b"\x89PNG\r\n\x1a\nsynthetic-frame")
    plan = request.acceptance_plan
    ids = [it["id"] for it in plan["items"]]
    return {
        "claimed_success": True,
        "claimed_unit": plan["items"][0]["unit"],
        "claimed_metrics": {"cases_total": 2, "cases_passed": 2,
                            "cases_failed": 0, "cases_missing": 0},
        "raw_states": [{"case": 1, "ok": True}, {"case": 2, "ok": True}],
        "answered_criteria": ids,
        "criteria_evidence": {i: {"value": True} for i in ids},
        "tool_path": str(tool),
        "media": [{"name": "frame.png", "path": str(frame),
                   "caption": "合成帧", "what_it_shows": "合成渲染",
                   "kind": "image"}],
        "candidate": {"id": "cand-1", "title": "合成候选",
                      "problem": "合成问题", "approach": "合成做法",
                      "applicable_conditions": "离线合成",
                      "failed_attempts": "无", "limitations": "合成"},
    }


def _make_task(cfg: ProductConfig, text: str, *, approve: bool = True,
               source: str = "human_card") -> tuple[TaskStore, str, object]:
    decision = parse_request(text, cfg)
    assert decision.status == "ok", decision.clarifications
    store = TaskStore(cfg.root)
    task, _ = store.create_task(
        submission_key=submission_key(decision, mode=cfg.bank_mode),
        statement=decision.statement, track=decision.track,
        question_no=decision.question_no, toolchain=decision.toolchain,
        title=decision.title, bank_path=decision.bank_path,
        bank_sha256=decision.bank_sha256, bank_version=decision.bank_version,
        question_snapshot=decision.question_snapshot, budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production",
                     "containers": 1},
        external_contact_scope=list(cfg.external_contact_scope),
        media_scope=["report"])
    tid = task["task_id"]
    store.confirm_task(tid)
    req = create_gate1_request(
        store, tid, checklist=["合成验收清单已冻结"],
        environment={"mode": "production"},
        external_contact_scope=list(cfg.external_contact_scope),
        media_scope=["report"])
    if approve:
        payload = fixture_payload(
            task_id=tid, bound_digest=req.bound_digest,
            expires_at_ms=10**15, approver_id=cfg.human_approver_id,
            source=source, nonce="n-" + tid)
        res = apply_decision(store, tid, payload, config=cfg, now_ms=1000)
        assert res.ok and res.code == "APPROVED", res.to_dict()
    return store, tid, req


def _handler(cfg, tmp, runner=None, **kw):
    runner = runner or RehearsalSessionRunner(artifact_builder=_builder)
    params = dict(kb_root=_kb(tmp), host_evaluator=_host_eval,
                  allow_rehearsal=True)
    params.update(kw)
    return ProductionHandler(cfg, runner, **params)


GOAL = "使用纸浅，帮我做一个 synth-tool 的稳定输出验证"


def test_modes_physical_roots_and_production_rejects_toy_and_fixture(tmp_path):
    cfg = _prod_cfg(tmp_path)
    # 物理分根：同一根不能既生产又演示
    assert claim_root_mode(cfg.root, "production") == "production"
    with pytest.raises(ProductError) as ei:
        claim_root_mode(cfg.root, "demo")
    assert ei.value.code == "ROOT_MODE_CONFLICT"
    assert read_root_mode(cfg.root) == "production"
    # 生产配置拒绝样例题库
    b1, b2 = _write_banks(tmp_path)
    with pytest.raises(ProductError) as e2:
        ProductConfig(root=tmp_path / "p2", track1_bank=b1,
                      track2_bank=b2, run_mode="production",
                      bank_mode="sample").validate()
    assert e2.value.code == "PRODUCTION_REJECTS_SAMPLE_BANK"
    # fixture 批准在生产配置被拒（零状态变化）
    store, tid, req = _make_task(cfg, GOAL, approve=False)
    payload = fixture_payload(task_id=tid, bound_digest=req.bound_digest,
                              expires_at_ms=10**15,
                              approver_id=cfg.human_approver_id,
                              source="fixture_human", nonce="fx-1")
    r = apply_decision(store, tid, payload, config=cfg, now_ms=1000)
    assert not r.ok and r.code == "PRODUCTION_FIXTURE_APPROVAL_FORBIDDEN"
    assert store.get_task(tid)["state"] == "awaiting_authorization"
    # 生产队列拒绝 toy 标识任务（不执行任何会话）
    toy_store = TaskStore(cfg.root)
    toy_task = submit_toy_task(toy_store, cfg)
    toy_tid = toy_task["task_id"]
    toy_store.confirm_task(toy_tid)
    toy_req = create_gate1_request(
        toy_store, toy_tid, checklist=["toy"], environment={"mode": "toy"},
        external_contact_scope=[], media_scope=[])
    # 即便伪造 human_card 批准，toy 标识任务仍在生产队列被拒
    ap = fixture_payload(task_id=toy_tid, bound_digest=toy_req.bound_digest,
                         expires_at_ms=10**15,
                         approver_id=cfg.human_approver_id,
                         source="human_card", nonce="toy-n")
    assert apply_decision(toy_store, toy_tid, ap, config=cfg,
                          now_ms=1000).ok
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    handler = _handler(cfg, tmp_path, runner=runner)
    w = ProductionWorker(cfg, handler, owner="w1")
    out = w.run_once()
    toy_res = [x for x in out["results"] if x["task_id"] == toy_tid]
    assert toy_res and toy_res[0]["started"] is False
    assert toy_res[0]["reason"] == "PRODUCTION_REJECTS_TOY"
    assert len(runner.calls) == 0
    # 生产处理器拒绝 toy/mock 运行器
    with pytest.raises(ProductError) as e3:
        ProductionHandler(cfg, ToyHandler(cfg, kb_root=_kb(tmp_path)),
                          kb_root=_kb(tmp_path), host_evaluator=_host_eval)
    assert e3.value.code in ("PRODUCTION_REJECTS_TOY_OR_MOCK_RUNNER",
                             "REHEARSAL_NOT_ALLOWED")


def test_cli_same_statement_production_and_demo_separation(tmp_path, capsys):
    from orchestrator.product.cli import main as cli_main
    cfg = _prod_cfg(tmp_path)
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    assert cli_main(["--config", str(cfgp), "run", GOAL]) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["status"] == "accepted" and out1["run_mode"] == "production"
    tid = out1["task_id"]
    # 同一原话重试 → 同一请求记录
    assert cli_main(["--config", str(cfgp), "run", GOAL]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["task_id"] == tid and out2["created"] is False
    # 生产命令永不执行 toy：worker-prod 无真实能力即阻塞，不回退 ToyHandler
    assert cli_main(["--config", str(cfgp), "worker-prod", "--once"]) == 0
    blocked = json.loads(capsys.readouterr().out)
    assert blocked["status"] == "blocked"
    assert "NO_REAL_EXECUTION_CAPABILITY" in blocked["code"]
    assert blocked["started"] == 0 and blocked["fallback"] == "none"
    store = TaskStore(cfg.root)
    assert store.get_task(tid)["state"] == "awaiting_confirmation"
    # 生产配置不得走演示 worker / toy-e2e
    assert cli_main(["--config", str(cfgp), "worker", "--once"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err == {"error": "RUN_MODE_MISMATCH",
                   "detail": "生产配置不得走演示 worker（ToyHandler）"}
    assert cli_main(["--config", str(cfgp), "toy-e2e",
                     "--sandbox", str(tmp_path / "sb")]) == 2
    capsys.readouterr()
    # 演示/旧配置仍可预览但不得升格生产执行
    demo_cfg = ProductConfig(root=tmp_path / "demo_root",
                             track1_bank=cfg.track1_bank,
                             track2_bank=cfg.track2_bank)
    demo_p = tmp_path / "demo.json"
    demo_p.write_text(json.dumps(demo_cfg.to_dict(), ensure_ascii=False),
                      encoding="utf-8")
    assert cli_main(["--config", str(demo_p), "worker-prod", "--once"]) == 2
    err2 = json.loads(capsys.readouterr().out)
    assert err2["error"] == "PRODUCTION_CONFIG_REQUIRED"


def test_gate1_production_rejects_bad_approvals_zero_execution(tmp_path):
    cfg = _prod_cfg(tmp_path)
    kb = _kb(tmp_path)
    outcomes = []
    for i in range(6):
        text = GOAL if i == 0 else GOAL + f"（变体{i}）"
        store, tid, req = _make_task(cfg, text, approve=False)
        payload = fixture_payload(
            task_id=tid, bound_digest=req.bound_digest,
            expires_at_ms=10**15, approver_id=cfg.human_approver_id,
            source="human_card", nonce=f"n-{i}")
        if i == 0:
            payload.pop("task_id")  # 缺失
        elif i == 1:
            payload["task_id"] = "pt-000000000000"  # 错误任务
        elif i == 2:
            payload["approver_id"] = "human:other"  # 错误人
        elif i == 3:
            payload["expires_at_ms"] = 999  # 过期
        elif i == 4:
            payload["bound_digest"] = "0" * 64  # 范围/摘要变化
        else:
            payload = "批准"  # 普通聊天不能代批
        r = apply_decision(store, tid, payload, config=cfg, now_ms=1000)
        assert not r.ok
        outcomes.append(r.code)
    assert outcomes == ["TASK_MISMATCH", "TASK_MISMATCH",
                        "UNAUTHORIZED_APPROVER", "APPROVAL_EXPIRED",
                        "BINDING_DIGEST_MISMATCH", "BAD_PAYLOAD"]
    # 批后范围改变使批准失效
    store, tid, req = _make_task(cfg, GOAL + "（范围）", approve=True)
    store.update_fields(tid, media_scope_json=["video-extra"])
    allowed, reason = can_start(store, tid, config=cfg, now_ms=2000)
    assert not allowed and reason == "binding_digest_changed"
    # 重放同一批准：状态已排队，二次决定被拒且仍只一条决定
    payload = fixture_payload(task_id=tid, bound_digest=req.bound_digest,
                              expires_at_ms=10**15,
                              approver_id=cfg.human_approver_id,
                              source="human_card", nonce="replay-1")
    r2 = apply_decision(store, tid, payload, config=cfg, now_ms=3000)
    assert not r2.ok
    rows = store._conn.execute(  # noqa: SLF001
        "SELECT COUNT(*) AS n FROM gate_decisions WHERE task_id=?",
        (tid,)).fetchone()["n"]
    assert rows == 1
    # 运行生产 worker：所有未通过任务零执行
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    w = ProductionWorker(cfg, _handler(cfg, tmp_path, runner=runner),
                         owner="w-gate")
    res = w.run_once()
    assert len(runner.calls) == 0
    assert all(not x["started"] for x in res["results"])


def test_full_production_chain_rehearsal_deliver_and_notify(tmp_path):
    cfg = _prod_cfg(tmp_path)
    kb = _kb(tmp_path)
    store, tid, _req = _make_task(cfg, GOAL)
    # 不依赖预置提示文件：接单后任务根里没有 prompt/input 文件
    td = store.task_dir(tid)
    assert not list(td.rglob("prompt.md"))
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    handler = _handler(cfg, tmp_path, runner=runner, kb_root=kb)
    w = ProductionWorker(cfg, handler, owner="w-full")
    out = w.run_once()
    assert out["started"] == 1
    t = store.get_task(tid)
    assert t["state"] == "delivered" and t["result_status"] == "success"
    doc = store.read_result(tid)
    assert doc["schema"] == "simpraxis.product.production_result.v1"
    assert doc["verdict"] == "success" and doc["rehearsal"] is True
    assert doc["plan_level"] == "L3" and doc["evidence_ok"] is True
    assert doc["budget_snapshot"]["sessions_used"] == 1
    assert len(doc["lookups"]) == 1 and doc["lookups"][0]["phase"] == "startup"
    assert doc["kb_delivered"], "启动查库应命中合成 KB"
    assert doc["quadrants"]["unattended_completion"]["sessions_started"] == 1
    assert "engineering_scientific" in doc["quadrants"]
    # 输入与 prompt 由宿主在受控任务目录自动生成（不是外部预置）
    rdir = td / "work" / "round-1"
    assert (rdir / "input.json").is_file() and (rdir / "prompt.md").is_file()
    inp = json.loads((rdir / "input.json").read_text(encoding="utf-8"))
    assert inp["statement"] in (rdir / "prompt.md").read_text(
        encoding="utf-8")
    # 报告渲染产物与证据核验
    render_dir = td / "result" / "render"
    for name in ("report.html", "report_external.html", "card_preview.html",
                 "card_preview.json", "candidates.html",
                 "evidence_check.json"):
        assert (render_dir / name).is_file(), name
    ec = json.loads((render_dir / "evidence_check.json").read_text(
        encoding="utf-8"))
    assert ec["evidence"]["ok"] is True
    # 检查点/阶段/回执可查
    cps = store.checkpoints(tid)
    for step in ("acceptance_plan_frozen", "l3_controls",
                 "round_1_receipt", "verification"):
        assert step in cps, step
    kinds = [e["kind"] for e in store.events(tid)]
    assert "gate1_decision_recorded" in kinds and "task_delivered" in kinds
    # 通知与做完分离（离线 mock）：发送后重复通知跳过，不重跑实验
    n1 = handler.notify_task(tid, transport=MockFeishuTransport("ok"))
    assert n1["status"] == "sent" and n1["experiment_rerun"] is False
    n2 = handler.notify_task(tid, transport=MockFeishuTransport("ok"))
    assert n2["status"] == "sent" and n2["skipped"] is True
    assert len(runner.calls) == 1
    assert store.read_result(tid)["verdict"] == "success"


def test_fault_retrieval_after_runner_error_and_budget_exhaustion(tmp_path):
    cfg = _prod_cfg(tmp_path, max_sessions=4, max_repair_rounds=1)
    kb = _kb(tmp_path)
    store, tid, _ = _make_task(cfg, GOAL)
    runner = RehearsalSessionRunner(
        artifact_builder=_builder,
        script=[{"mode": "error", "error": "RuntimeError: 实际故障：数值发散"},
                {"mode": "ok"}])
    handler = _handler(cfg, tmp_path, runner=runner, kb_root=kb)
    w = ProductionWorker(cfg, handler, owner="w-fault")
    res = w.run_once()
    assert res["started"] == 1
    t = store.get_task(tid)
    assert t["state"] == "delivered" and t["result_status"] == "success"
    doc = store.read_result(tid)
    assert doc["verdict"] == "success"
    assert len(doc["lookups"]) == 2
    assert [x["phase"] for x in doc["lookups"]] == ["startup", "after_error"]
    assert doc["lookups"][1]["fault_id"] == "round-1"
    assert len(doc["lookups"][1]["fault_error_digest"]) == 64
    assert len(runner.calls) == 2
    # 检索日志逐行留痕：startup + after_error
    rows = [json.loads(x) for x in (store.task_dir(tid) / "evidence" /
                                    "retrieval.jsonl").read_text(
                                        encoding="utf-8").splitlines()]
    assert [r["phase"] for r in rows] == ["startup", "after_error"]
    # 预算帽（短时钟覆盖长耗时）：活动时间超帽 → resource_exhausted
    cfg2 = _prod_cfg(tmp_path / "b", max_active_seconds=2)
    clock = {"t": 1000.0}
    def clk():
        clock["t"] += 3.0
        return clock["t"]
    store2, tid2, _ = _make_task(cfg2, GOAL)
    runner2 = RehearsalSessionRunner(artifact_builder=_builder)
    h2 = ProductionHandler(cfg2, runner2, kb_root=_kb(tmp_path / "b"),
                           host_evaluator=_host_eval, allow_rehearsal=True,
                           clock=clk)
    w2 = ProductionWorker(cfg2, h2, owner="w-budget")
    out2 = w2.run_once()
    t2 = store2.get_task(tid2)
    assert t2["state"] == "delivered"
    assert t2["result_status"] == "resource_exhausted"
    doc2 = store2.read_result(tid2)
    assert doc2["code"] in ("ACTIVE_TIME_CAP", "DISK_LOW") or \
        doc2.get("status") == "execution_failed"
    assert len(runner2.calls) == 0 or doc2.get("budget")
    # 无故障时只有一次启动查库（不人为填第二次）
    store3, tid3, _ = _make_task(cfg, GOAL + "（单次）")
    runner3 = RehearsalSessionRunner(artifact_builder=_builder)
    h3 = _handler(cfg, tmp_path / "c", runner=runner3,
                  kb_root=_kb(tmp_path / "c"))
    ProductionWorker(cfg, h3, owner="w-once").run_once()
    doc3 = store3.read_result(tid3)
    assert len(doc3["lookups"]) == 1


def test_global_single_slot_two_tasks_and_cancel(tmp_path):
    cfg = _prod_cfg(tmp_path)
    kb = _kb(tmp_path)
    store, tid1, _ = _make_task(cfg, GOAL + "（甲）")
    store2, tid2, _ = _make_task(cfg, GOAL + "（乙）")
    # 槽被甲持有（未过期）时，乙不得启动
    leased = store.acquire_execution_slot(tid1, "worker-A", 120)
    assert leased is not None and leased["lease_generation"] == 1
    assert store.acquire_execution_slot(tid2, "worker-A", 120) is None
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    handler = _handler(cfg, tmp_path, runner=runner, kb_root=kb)
    wA = ProductionWorker(cfg, handler, owner="worker-A",
                          probe_fn=lambda t: {"process_alive": True})
    wB = ProductionWorker(cfg, handler, owner="worker-B")
    # 另一个 worker 扫描：乙因全局槽忙不启动（started=0）
    outB = wB.run_once()
    assert outB["started"] == 0
    assert all(not r["started"] for r in outB["results"])
    assert len(runner.calls) == 0
    # 释放槽后 worker-B 可启动乙
    store.release_execution(tid1, "worker-A", 1, requeue=False)
    outB2 = wB.run_once()
    started_ids = [r["task_id"] for r in outB2["results"] if r["started"]]
    assert tid2 in started_ids
    assert store.get_task(tid2)["state"] == "delivered"
    # 取消只释放本任务资源，不影响他任务
    store3, tid3, _ = _make_task(cfg, GOAL + "（丙）")
    leased3 = store.acquire_execution_slot(tid3, "worker-C", 120)
    assert leased3 is not None
    store.cancel_task(tid3, "用户取消")
    assert store.get_task(tid3)["state"] == "cancelled"
    slot = store.global_slot()
    assert slot["task_id"] is None
    # 已交付任务的结果不被取消覆盖
    assert store.get_task(tid2)["state"] == "delivered"


def test_lease_loss_fencing_and_takeover_requeue(tmp_path):
    cfg = _prod_cfg(tmp_path)
    kb = _kb(tmp_path)
    store, tid, _ = _make_task(cfg, GOAL)
    old = store.acquire_execution_slot(tid, "worker-old", 10, now_ms=1000)
    gen_old = old["lease_generation"]
    # 过期后先审查：原进程仍活 → wait_alive 不接管
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    handler = _handler(cfg, tmp_path, runner=runner, kb_root=kb)
    w_alive = ProductionWorker(cfg, handler, owner="worker-new",
                               probe_fn=lambda t: {"process_alive": True})
    rec = w_alive.reconcile_stale(now_ms=20_000)
    assert rec and rec[0]["action"] == "wait_alive"
    assert store.get_task(tid)["lease_owner"] == "worker-old"
    # 原进程死且无未决副作用 → 接管递增代次；旧代次发布被 FENCED_OUT
    probe = {"process_alive": False, "container_running": False}
    w_new = ProductionWorker(cfg, handler, owner="worker-new",
                             probe_fn=lambda t: probe)
    rec2 = w_new.reconcile_stale(now_ms=30_000)
    assert rec2 and rec2[0]["action"] == "take_over_requeue"
    t = store.get_task(tid)
    assert t["state"] == "queued"
    # 旧 worker 心跳/发布均失败
    assert not store.renew_execution(tid, "worker-old", gen_old, 120,
                                     now_ms=31_000)
    with pytest.raises(ProductError) as ei:
        store.fenced_write_checkpoint(tid, "worker-old", gen_old, "stale",
                                      {"x": 1}, now_ms=31_000)
    assert ei.value.code == "FENCED_OUT"
    # 新代次接管并完成（单次会话）
    out = w_new.run_once()
    assert out["started"] == 1
    assert store.get_task(tid)["state"] == "delivered"
    assert len(runner.calls) == 1


def test_verification_crash_resumes_publish_without_new_session(tmp_path):
    cfg = _prod_cfg(tmp_path)
    store, tid, _ = _make_task(cfg, GOAL)
    leased = store.acquire_execution_slot(tid, "worker-v", 5, now_ms=1000)
    gen = leased["lease_generation"]
    store.start_verifying(tid, now_ms=1100)
    pending = store.task_path(tid, "state", "pending_result.json")
    pending.write_text(json.dumps({
        "schema": "simpraxis.product.production_result.v1",
        "task_id": tid, "verdict": "success", "status": "completed",
        "rehearsal": True, "rounds": [], "lookups": [], "kb_delivered": [],
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    handler = _handler(cfg, tmp_path, runner=runner)
    w = ProductionWorker(cfg, handler, owner="worker-new",
                         probe_fn=lambda t: {"process_alive": False,
                                             "container_running": False,
                                             "result_ready": True,
                                             "result_published": False})
    rec = w.reconcile_stale(now_ms=20_000)
    assert rec and rec[0]["action"] == "take_over_no_new_session"
    t = store.get_task(tid)
    assert t["state"] == "delivered" and t["result_status"] == "success"
    assert len(runner.calls) == 0  # 验证期崩溃只续发布，不再起会话
    assert store.read_result(tid)["verdict"] == "success"
    # 旧代次结果发布被 fencing
    with pytest.raises(ProductError) as ei:
        store.fenced_publish(tid, "worker-v", gen, {"x": 1}, "success",
                             now_ms=21_000)
    assert ei.value.code == "FENCED_OUT"


def test_execution_abort_and_crash_unknown_reconciliation(tmp_path):
    cfg = _prod_cfg(tmp_path)
    kb = _kb(tmp_path)
    # (a) 执行中抛错（未发布）→ worker 记录 worker_error 释放；下次接管恢复
    store, tid, _ = _make_task(cfg, GOAL + "（中止）")
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    base = _handler(cfg, tmp_path, runner=runner, kb_root=kb)
    calls = {"n": 0}
    class Flaky:
        def __init__(self, inner):
            self.inner = inner
        @property
        def runner(self):
            return inner.runner
        def __call__(self, task, ctx):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("simulated execution abort")
            return self.inner(task, ctx)
    handler = Flaky(base)
    w = ProductionWorker(cfg, handler, owner="w-abort",
                         probe_fn=lambda t: {"process_alive": False})
    out1 = w.run_once()
    assert "RuntimeError" in str(out1["results"][0].get("error"))
    assert store.get_task(tid)["state"] in ("running", "queued")
    # 租约过期（短 TTL 设 0.005s 不行 → 用未来时钟）
    store2 = TaskStore(cfg.root)
    w2 = ProductionWorker(cfg, base, owner="w-abort-2",
                          probe_fn=lambda t: {"process_alive": False})
    out2 = w2.run_once()
    # 恢复后仅一次会话并发布
    assert store2.get_task(tid)["state"] == "delivered"
    assert len(runner.calls) == 1
    # (b) 会话中断（结果未知）：停在待对账，不自动重试
    storeA, tidA, _ = _make_task(cfg, GOAL + "（未知）")
    runnerA = RehearsalSessionRunner(
        artifact_builder=_builder, script=[{"mode": "crash_unknown"}])
    hA = _handler(cfg, tmp_path / "a", runner=runnerA, kb_root=_kb(tmp_path / "a"))
    wA = ProductionWorker(cfg, hA, owner="w-unk")
    wA.run_once()
    tA = storeA.get_task(tidA)
    assert tA["state"] == "delivered"
    assert tA["result_status"] == "external_blocked"
    docA = storeA.read_result(tidA)
    assert docA["status"] == "session_outcome_unknown"
    assert "SESSION_OUTCOME_UNKNOWN" in json.dumps(tA) or docA["status"] == \
        "session_outcome_unknown"
    effects = storeA.list_effects(tidA)
    assert any(e["state"] == "unknown" for e in effects)
    assert len(runnerA.calls) == 1


def test_health_classification_and_watchdog_mapping():
    now = 1_000_000
    dead = classify_health(process_alive=False, last_progress_ms=now - 10,
                           last_stdout_ms=now - 10, now_ms=now,
                           exit_code=9)
    assert dead["state"] == "dead" and dead["needs_restart"] is False
    no_prog = classify_health(process_alive=True,
                              last_progress_ms=now - 500_000,
                              last_stdout_ms=now - 500_000, now_ms=now,
                              progress_stall_ms=60_000,
                              stdout_silence_ms=300_000)
    assert no_prog["state"] == "alive_no_progress"
    # 长时间无 stdout 但有步骤回执/证据推进 → 只记 silent，不判无进度
    silent = classify_health(process_alive=True,
                             last_progress_ms=now - 500_000,
                             last_stdout_ms=now - 500_000, now_ms=now,
                             progress_stall_ms=60_000,
                             stdout_silence_ms=300_000,
                             last_receipt_ms=now - 5_000)
    assert silent["state"] == "alive_silent_stdout"
    assert "no_stdout_beyond_silence_window" in silent["reasons"]
    assert health_from_watchdog({"run_watched_rc": 0, "watch_loop_rc": 3,
                                 "exit_code": 7})["state"] == "dead"
    assert health_from_watchdog({"run_watched_rc": 0, "watch_loop_rc": 4,
                                 "exit_code": 0})["state"] == \
        "alive_silent_stdout"


def test_notification_failure_retries_without_rerun_and_unknown(tmp_path):
    cfg = _prod_cfg(tmp_path)
    kb = _kb(tmp_path)
    store, tid, _ = _make_task(cfg, GOAL)
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    handler = _handler(cfg, tmp_path, runner=runner, kb_root=kb)
    ProductionWorker(cfg, handler, owner="w-n").run_once()
    assert store.get_task(tid)["state"] == "delivered"
    before = store.read_result(tid)
    # 通知失败 → 只补通知，不重做实验
    f = handler.notify_task(tid, transport=MockFeishuTransport("fail"))
    assert f["status"] == "failed" and f["experiment_rerun"] is False
    assert f["local_report_readable"] is True
    again = handler.notify_task(tid, transport=MockFeishuTransport("ok"))
    assert again["status"] == "sent" and again["experiment_rerun"] is False
    assert len(runner.calls) == 1
    assert store.read_result(tid) == before
    # 结果不明 → 拒绝自动重试，须先对账
    store2, tid2, _ = _make_task(cfg, GOAL + "（未知通知）")
    ProductionWorker(cfg, handler, owner="w-n2").run_once()
    u = handler.notify_task(tid2, transport=MockFeishuTransport("unknown"))
    assert u["status"] == "unknown"
    assert u["reconcile_required"] is True
    with pytest.raises(ProductError) as ei:
        handler.notify_task(tid2, transport=MockFeishuTransport("ok"))
    assert ei.value.code == "SEND_OUTCOME_UNKNOWN"


def test_worker_prod_cli_blocks_and_mounts_real_runner_guard(tmp_path):
    cfg = _prod_cfg(tmp_path)
    runner = ContainerSessionRunner(cfg)
    assert runner.real_capability is False
    with pytest.raises(ProductError) as ei:
        runner.run_round(SessionRoundRequest(
            task_id="pt-000000000000", revision=1, round_no=1, goal="g",
            statement="g", kb_summaries=[], acceptance_plan={},
            workspace=str(tmp_path / "ws"), input_path="i", prompt_path="p"))
    assert ei.value.code == "NO_REAL_EXECUTION_CAPABILITY"
    # 有 executor 配置但无 launcher 仍无真实能力（不假装可跑）
    cfg2 = _prod_cfg(tmp_path / "r", extra={"executor": {
        "kind": "container", "image": "synthetic-image:1"}})
    r2 = ContainerSessionRunner(cfg2)
    assert r2.real_capability is False
    spec = r2.build_spec(SessionRoundRequest(
        task_id="pt-000000000000", revision=1, round_no=1, goal="g",
        statement="g", kb_summaries=[], acceptance_plan={},
        workspace=str(tmp_path / "ws2"), input_path="i", prompt_path="p"))
    assert spec["credential_env_absent"] is True
    assert not any("ANTHROPIC_" in a for a in spec["argv"])


def test_background_process_runs_independently_of_foreground(tmp_path):
    """前台退出后生产 worker 仍可独立完成（子进程独立运行一次）。"""
    cfg = _prod_cfg(tmp_path)
    kb = _kb(tmp_path)
    store, tid, _ = _make_task(cfg, GOAL)
    store.close()  # 模拟前台终端退出
    driver = r'''
import json, sys
from pathlib import Path
from orchestrator.product.config import ProductConfig
from orchestrator.product.production import (
    ProductionHandler, ProductionWorker, RehearsalSessionRunner)

def builder(request, round_no, previous_error):
    ws = Path(request.workspace); ws.mkdir(parents=True, exist_ok=True)
    tool = ws / "tool.py"; tool.write_text("print('ok')\n", encoding="utf-8")
    plan = request.acceptance_plan
    ids = [it["id"] for it in plan["items"]]
    return {
        "claimed_success": True, "claimed_unit": plan["items"][0]["unit"],
        "claimed_metrics": {"cases_total": 1, "cases_passed": 1,
                            "cases_failed": 0, "cases_missing": 0},
        "raw_states": [{"case": 1, "ok": True}],
        "answered_criteria": ids,
        "criteria_evidence": {i: {"value": True} for i in ids},
        "tool_path": str(tool),
    }

cfg = ProductConfig.from_file(sys.argv[1])
kb = Path(sys.argv[2])
runner = RehearsalSessionRunner(artifact_builder=builder)
h = ProductionHandler(cfg, runner, kb_root=kb,
                      host_evaluator=lambda raw, ctx: {"passed": raw.get("ok") is True},
                      allow_rehearsal=True)
out = ProductionWorker(cfg, h, owner="bg-worker").run_once()
print(json.dumps({"started": out["started"]}))
'''
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    r = subprocess.run(
        [sys.executable, "-c", driver, str(cfgp), str(kb)],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(REPO),
             "LANG": "C.UTF-8"})
    assert r.returncode == 0, r.stderr[-800:]
    assert json.loads(r.stdout.strip().splitlines()[-1])["started"] == 1
    store2 = TaskStore(cfg.root)
    t = store2.get_task(tid)
    assert t["state"] == "delivered" and t["result_status"] == "success"
    doc = store2.read_result(tid)
    assert doc["evidence_ok"] is True and doc["rehearsal"] is True


def test_short_clock_budget_and_disk_low_stop_distinct_from_instrument(tmp_path):
    cfg = _prod_cfg(tmp_path, max_sessions=1, max_active_seconds=1)
    kb = _kb(tmp_path)
    store, tid, _ = _make_task(cfg, GOAL)
    clock = {"t": 0.0}
    def clk():
        clock["t"] += 2.0
        return clock["t"]
    runner = RehearsalSessionRunner(artifact_builder=_builder)
    h = ProductionHandler(cfg, runner, kb_root=kb,
                          host_evaluator=_host_eval, allow_rehearsal=True,
                          clock=clk)
    ProductionWorker(cfg, h, owner="w-t").run_once()
    t = store.get_task(tid)
    assert t["result_status"] == "resource_exhausted"
    doc = store.read_result(tid)
    assert doc.get("code") == "ACTIVE_TIME_CAP"
    assert doc.get("instrument_repair") is None
    # 磁盘可用不足 → DISK_LOW（仍是预算停止，不是仪器错误）
    cfg2 = _prod_cfg(tmp_path / "d", min_free_bytes=10**15)
    store2, tid2, _ = _make_task(cfg2, GOAL)
    runner2 = RehearsalSessionRunner(artifact_builder=_builder)
    h2 = _handler(cfg2, tmp_path / "d", runner=runner2,
                  kb_root=_kb(tmp_path / "d"))
    ProductionWorker(cfg2, h2, owner="w-d").run_once()
    doc2 = store2.read_result(tid2)
    assert doc2.get("code") == "DISK_LOW"
    assert doc2.get("instrument_repair") is None
    assert len(runner2.calls) == 0


def test_side_effect_three_states_and_unique_keys(tmp_path):
    cfg = _prod_cfg(tmp_path)
    store, tid, _ = _make_task(cfg, GOAL + "（副作用）", approve=False)
    k1 = TaskStore.effect_key(tid, 1, "gate1_card", "a" * 64)
    k2 = TaskStore.effect_key(tid, 1, "gate1_card", "b" * 64)
    k3 = TaskStore.effect_key(tid, 2, "gate1_card", "a" * 64)
    k4 = TaskStore.effect_key(tid, 1, "kb_write", "a" * 64)
    assert len({k1, k2, k3, k4}) == 4
    # 预留 → 结果未知 → 再次预留停在待对账（不自动重试）
    r1 = store.reserve_effect(tid, k1, "gate1_card", payload={"p": 1})
    assert r1["action"] == "proceed" and r1["state"] == "reserved"
    r2 = store.reserve_effect(tid, k1, "gate1_card", payload={"p": 1})
    assert r2["action"] == "reconcile" and r2["state"] == "reserved"
    store.mark_effect_unknown(tid, k1, detail={"outcome": "lost"})
    r3 = store.reserve_effect(tid, k1, "gate1_card", payload={"p": 1})
    assert r3["action"] == "reconcile" and r3["state"] == "unknown"
    assert [e["effect_key"] for e in store.unresolved_effects(tid)] == [k1]
    # 已确认 → skip（占位不证明成功，确认后才算完成）
    r4 = store.reserve_effect(tid, k4, "kb_write", payload={"x": 2})
    assert r4["action"] == "proceed"
    store.confirm_effect(tid, k4, detail={"receipt": "r-1"})
    r5 = store.reserve_effect(tid, k4, "kb_write", payload={"x": 2})
    assert r5["action"] == "skip" and r5["state"] == "confirmed"
    assert k1 not in [e["effect_key"] for e in
                      store.unresolved_effects(tid) if e["state"] ==
                      "confirmed"]


def test_independent_heartbeat_keeps_lease_during_silent_session(tmp_path):
    """心跳独立于模型输出：会话静默超过租约 TTL 仍续约并成功发布。"""
    cfg = _prod_cfg(tmp_path)
    kb = _kb(tmp_path)
    store, tid, _ = _make_task(cfg, GOAL + "（静默心跳）")

    def slow_builder(request, round_no, previous_error):
        time.sleep(0.75)  # 模拟长时间无 stdout / 无进度回执
        return _builder(request, round_no, previous_error)

    runner = RehearsalSessionRunner(artifact_builder=slow_builder,
                                    progress_steps=0)
    handler = _handler(cfg, tmp_path, runner=runner, kb_root=kb)
    w = ProductionWorker(cfg, handler, owner="w-hb", lease_ttl_s=0.4)
    t0 = time.time()
    out = w.run_once()
    elapsed = time.time() - t0
    assert elapsed >= 0.7
    assert out["started"] == 1
    t = store.get_task(tid)
    assert t["state"] == "delivered" and t["result_status"] == "success"
    assert len(runner.calls) == 1
    cps = store.checkpoints(tid)
    assert "round_1_receipt" in cps and "verification" in cps
