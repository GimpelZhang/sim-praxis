"""离线玩具任务端到端（T2–T6 离线全链；不含真实解题内容）。

链路：接单 → Gate1（fixture 真人）→ 检索（启动+报错后两次）→ mock 执行 →
宿主独立验证 → 卡片构造 → 决定持久化 → 写入器沙盒原子切换 → 回执；
全程 0 付费 0 真实外发 0 KB 仓写入。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from orchestrator.product.budget import BudgetExceeded, BudgetGuard
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.feishu_offline import (
    MockFeishuTransport, NotificationManager, OfflineGateStore,
    build_result_card, sign_payload)
from orchestrator.product.gate1 import (
    apply_decision, create_gate1_request, fixture_payload)
from orchestrator.product.host_verify import (
    AcceptanceItem, AcceptanceProtocol, verify_candidate)
from orchestrator.product.question_bank import (
    parse_request, submission_key)
from orchestrator.product.retrieval import RetrievalIndex
from orchestrator.product.session_meter import SessionMeter
from orchestrator.product.task_store import TaskStore
from orchestrator.product.toy_task import (
    TOY_TOOL_SOURCE, host_toy_reference, toy_inputs, write_toy_tool)
from orchestrator.product.usage import UsageLedger
from orchestrator.product.writer import WriterSandbox
from orchestrator.product.worker import Worker


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ToyHandler:
    def __init__(self, config: ProductConfig, *, kb_root: str | Path):
        self.config = config
        self.kb_root = Path(kb_root)

    def __call__(self, task: dict[str, Any], ctx) -> dict[str, Any]:
        store: TaskStore = ctx.store
        tid = task["task_id"]
        guard = BudgetGuard(self.config, store.task_dir(tid))
        guard.begin_active()
        try:
            idx = RetrievalIndex(self.kb_root)
            log_path = store.task_path(tid, "evidence", "retrieval.jsonl")
            r_start = idx.search("玩具任务 平方和 计算", top_k=5,
                                 phase="startup", log_path=log_path)
            r_err = idx.search("toy arithmetic error recovery", top_k=5,
                               phase="after_error", log_path=log_path)
            store.write_checkpoint(tid, "retrieval_logged", {
                "startup_status": r_start["status"],
                "after_error_status": r_err["status"],
                "semantic_status": r_start["semantic_status"],
                "mode": r_start["mode"],
                "delivered_digests": sorted(
                    {h["sha256"] for h in r_start["hits"] + r_err["hits"]}),
            })
            guard.before_session()
            meter = SessionMeter(store.task_path(tid, "state",
                                                 "sessions.jsonl"),
                                 hard_cap_sessions=self.config.max_sessions)
            sid = f"toy-{tid}"
            meter.start_session(session_id=sid, touchpoint="toy_exec",
                                model="mock-session")
            guard.note_session_started()
            tool_path = store.task_path(tid, "work", "tool.py")
            tool_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_toy_tool(tool_path)
            meter.finish_session(session_id=sid, usage=None, exit_status="OK")
            store.write_checkpoint(tid, "mock_execution", {
                "session_id": sid, "usage_status": "UNKNOWN",
                "tool_sha256": _sha_text(TOY_TOOL_SOURCE),
            })
            store.start_verifying(tid)
            protocol = AcceptanceProtocol(
                items=[AcceptanceItem("toy_total", "平方和结果与宿主一致", "metric")],
                required_answers=["total"], revision="toy-r1")
            protocol.independent_review(reviewer="independent-reviewer:fixture",
                                        executor="executor:mock-worker")
            protocol.freeze()
            hidden = toy_inputs(seed=7)
            candidate = {
                "answers": {"total": "computed sum of squares"},
                "tool_path": str(tool_path),
                "deliverables": {"tool.py": str(tool_path)},
            }
            snap = store.task_path(tid, "review", "snapshot")
            vr = verify_candidate(
                candidate, protocol, hidden_inputs=hidden,
                host_runner=host_toy_reference, snapshot_dir=snap)
            store.write_checkpoint(tid, "host_verification", vr.to_dict())
            cost = meter.summary()
            result = {
                "schema": "simpraxis.product.toy_result.v1",
                "toy": True,
                "note": "离线玩具任务，不是真实实验，不冒充解题读数",
                "task_id": tid,
                "statement": task["statement"],
                "verdict": vr.verdict,
                "result_status": vr.result_status,
                "verification": vr.to_dict(),
                "protocol_digest": protocol.frozen_digest,
                "retrieval": {"startup": r_start["status"],
                              "after_error": r_err["status"],
                              "mode": r_start["mode"]},
                "cost": cost,
                "unknowns": ["会话面价格 UNKNOWN（缺 usage 不补零）"],
            }
            store.write_result(tid, result)
            store.finalize_task(tid, vr.result_status,
                                detail={"verdict": vr.verdict})
            return {"verdict": vr.verdict, "result_status": vr.result_status}
        except BudgetExceeded as exc:
            store.write_result(tid, {
                "schema": "simpraxis.product.toy_result.v1", "toy": True,
                "result_status": "resource_exhausted",
                "budget": exc.snapshot, "code": exc.code, "detail": exc.detail})
            try:
                store.finalize_task(tid, "resource_exhausted",
                                    detail={"budget": exc.snapshot,
                                            "code": exc.code})
            except ProductError:
                pass
            return {"verdict": "budget_stop", "result_status": "resource_exhausted"}
        finally:
            guard.end_active()


def submit_toy_task(store: TaskStore, config: ProductConfig, *,
                    text: str = "track_2 玩具任务：计算平方和") -> dict[str, Any]:
    decision = parse_request(text, config)
    if decision.status != "ok":
        raise ProductError("NEEDS_CLARIFICATION",
                           "; ".join(decision.clarifications))
    key = submission_key(decision, mode=config.bank_mode)
    task, created = store.create_task(
        submission_key=key, statement=decision.statement,
        track=decision.track, question_no=decision.question_no,
        toolchain=decision.toolchain, title=decision.title or "toy task",
        bank_path=decision.bank_path, bank_sha256=decision.bank_sha256,
        bank_version=decision.bank_version,
        question_snapshot=decision.question_snapshot,
        budget=config.budget_dict,
        environment={"mode": "offline_toy", "containers": 0},
        external_contact_scope=list(config.external_contact_scope),
        media_scope=[])
    return task


def run_toy_e2e(config: ProductConfig, sandbox_dir: str | Path, *,
                kb_root: str | Path, now_ms: int | None = None,
                ) -> dict[str, Any]:
    """运行完整离线玩具链路，产物全落 ``sandbox_dir``。"""
    sb = Path(sandbox_dir)
    sb.mkdir(parents=True, exist_ok=True, mode=0o700)
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    store = TaskStore(config.root)
    config.validate()
    task = submit_toy_task(store, config)
    tid = task["task_id"]
    store.confirm_task(tid, now_ms=now)
    checklist = ["平方和结果与宿主独立复跑一致", "必答项 total 已答"]
    req = create_gate1_request(
        store, tid, checklist=checklist,
        environment={"mode": "offline_toy", "containers": 0},
        external_contact_scope=list(config.external_contact_scope),
        media_scope=[], now_ms=now)
    bad = apply_decision(store, tid, fixture_payload(
        task_id=tid, bound_digest=req.bound_digest,
        expires_at_ms=now + 600_000, action="approve",
        approver_id=config.human_approver_id), config=config, now_ms=now)
    if not bad.ok:
        raise ProductError("FIXTURE_GATE1_FAILED", bad.code)
    worker = Worker(config, ToyHandler(config, kb_root=kb_root),
                    owner="worker-toy-e2e")
    wres = worker.run_once()
    task_after = store.get_task(tid)
    result = store.read_result(tid) or {}
    transitions = [e["kind"] + ":" + str(e["detail"].get("to", ""))
                   for e in store.events(tid)]
    # ---- 结果卡与通知（离线） ----
    gate_store = OfflineGateStore(sb / "e2e_gate.sqlite")
    transport = MockFeishuTransport("ok")
    mgr = NotificationManager(gate_store, transport)
    card = build_result_card(
        task_id=tid, card_version=int(task_after["version"]),
        result_summary={
            "verdict": str(result.get("verdict", "")),
            "scope": "离线玩具任务（非真实实验）",
            "checks": "1/1 toy check",
            "limitations": ["toy 任务，不含真实解题读数"],
            "rerun_entry": "python -m orchestrator.product.cli worker --once",
        },
        candidates=[{"id": "toy-c1", "title": "toy 签收候选",
                     "candidate_version_digest": _sha_text("toy-c1")}],
        media=[{"name": "toy.png", "caption": "无真实媒体（toy）"}],
        report_url="/mnt/artifacts/simpraxis/product/b2_sandbox/x/report.html",
        attachments=[{"name": "report.html"}],
        video={"available": False, "caption": "视频未留存"},
        authorized_link_hosts=list(config.authorized_link_hosts))
    notif = mgr.send(task_id=tid, notification_key=f"notify:{tid}",
                     recipient=config.human_approver_id, card=card)
    # ---- 真人决定（fixture 回调，离线） ----
    cand_digest = _sha_text("toy-c1")
    payload = {
        "callback_id": "cb-toy-1",
        "task_id": tid,
        "card_version": int(task_after["version"]),
        "approver_id": config.human_approver_id,
        "action": "approve_kb_items",
        "human_notes": "同意入库 toy 候选",
        "expires_at_ms": now + 600_000,
        "selections": [{"candidate_id": "toy-c1",
                        "candidate_version_digest": cand_digest}],
        "source": "card_form",
    }
    secret = "offline-fixture-secret"
    payload["signature"] = sign_payload(payload, secret)
    cb = gate_store.apply_callback(
        payload, secret=secret, expected_task_id=tid,
        current_card_version=int(task_after["version"]),
        allowed_approver_id=config.human_approver_id,
        expected_candidates={"toy-c1": cand_digest}, now_ms=now + 1000)
    if not cb.get("accepted"):
        raise ProductError("OFFLINE_CALLBACK_FAILED", str(cb))
    approvals = gate_store.kb_approvals(tid)
    if not approvals:
        raise ProductError("KB_APPROVAL_MISSING", "无已签收待入库行")
    # ---- 写入器沙盒原子切换 ----
    writer = WriterSandbox(sb / "kb_store", kb_source=kb_root)
    signed_content = ("# 合成签收资产：toy 平方和判读笔记\n\n"
                      "toy_squaresum_check：本文件为离线玩具签收样本，"
                      "用于验证版本化写入与检索；不是真实解题经验。\n")
    candidate = {
        "id": "toy-c1", "title": "toy 平方和判读笔记",
        "problem": "toy 平方和计算校验",
        "approach": "输入整数列表求平方和",
        "applicable_conditions": "离线 toy 沙盒",
        "failed_attempts": "无（toy）",
        "limitations": "toy 样本，非真实实验",
        "content": signed_content,
        "candidate_version_digest": cand_digest,
    }
    approval = {
        "schema": "simpraxis.product.kb_approval.v1",
        "kb_state": "已签收，待入库",
        "candidate_digest": cand_digest,
        "target_scope": "private_kb",
        "approver_id": config.human_approver_id,
        "decision_id": cb["callback_id"],
    }
    receipt = writer.deliver(candidate, approval)
    lookup = writer.lookup("toy 平方和判读笔记", top_k=5)
    # ---- 使用五级记录 ----
    usage = UsageLedger(sb / "usage.jsonl")
    retrieval_log = str(store.task_path(tid, "evidence", "retrieval.jsonl"))
    tool_path = str(store.task_path(tid, "work", "tool.py"))
    verify_path = str(store.task_path(tid, "result", "result.json"))
    usage.record(asset_id="toy-c1", level="hit",
                 evidence={"query_id": "toy-query-1"})
    usage.record(asset_id="toy-c1", level="delivered",
                 evidence={"delivery_record": retrieval_log,
                           "prompt_sha256": _sha_text("toy prompt")})
    usage.record(asset_id="toy-c1", level="observed_read",
                 evidence={"read_log": retrieval_log,
                           "file_sha256": _sha_text(TOY_TOOL_SOURCE)})
    usage.record(asset_id="toy-c1", level="actual_invoked_modified",
                 evidence={"script_sha256": _sha_text(TOY_TOOL_SOURCE),
                           "run_record": tool_path})
    usage.record(asset_id="toy-c1", level="independently_verified",
                 evidence={"verify_report": verify_path,
                           "report_sha256": _sha_text(json.dumps(
                               result, ensure_ascii=False, sort_keys=True))})
    out = {
        "schema": "simpraxis.product.toy_e2e.v1",
        "toy": True,
        "task_id": tid,
        "worker": wres,
        "state_transitions": transitions,
        "final_state": task_after["state"],
        "result_status": result.get("result_status"),
        "card_links": card["link_check"],
        "notification": notif,
        "callback": cb,
        "writer_receipt": receipt,
        "lookup_status": lookup["status"],
        "lookup_hits": [h["source_id"] for h in lookup["hits"]],
        "usage": usage.summary(),
        "zero_paid": True,
        "zero_external_calls": True,
    }
    (sb / "toy_e2e_report.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return out
