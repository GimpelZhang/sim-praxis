"""Gate1 授权绑定（T2.4，AC07）：真人批准前禁止启动、绑定目标摘要与范围。

- 绑定内容：题面摘要（任务号 + 题面/题库快照 + gate1 前已冻结字段）、验收清单、
  预算、环境、外联范围与媒体范围；任一改变 → 绑定摘要改变 → 旧批准失效。
- 批准必须来自真人通道（离线 fixture 模拟；真实飞书留第三批）；普通聊天内容
  不能代批；未知决定/过期/他人/摘要改变一律拒绝且启动数=0。
- 本模块不导入任何历史战役自批代码。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.task_store import TaskStore

HUMAN_SOURCES = ("fixture_human", "human_card")
DECISIONS = ("approve", "reject")


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_ms() -> int:
    return int(time.time() * 1000)


def binding_digest(*, task_id: str, statement: str, track: Any,
                   question_no: Any, toolchain: Any, bank_sha256: str,
                   checklist: list[str], budget: Mapping[str, Any],
                   environment: Mapping[str, Any],
                   external_contact_scope: list[str],
                   media_scope: list[str],
                   version: int) -> str:
    return _sha(_canon({
        "task_id": task_id, "statement": statement, "track": track,
        "question_no": question_no, "toolchain": toolchain,
        "bank_sha256": bank_sha256, "checklist": list(checklist),
        "budget": dict(budget), "environment": dict(environment),
        "external_contact_scope": list(external_contact_scope),
        "media_scope": list(media_scope), "version": int(version),
    }))


@dataclass
class Gate1Request:
    task_id: str
    bound_digest: str
    checklist: list[str]
    budget: dict[str, Any]
    environment: dict[str, Any]
    external_contact_scope: list[str]
    media_scope: list[str]
    state: str
    version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id, "bound_digest": self.bound_digest,
            "checklist": list(self.checklist), "budget": dict(self.budget),
            "environment": dict(self.environment),
            "external_contact_scope": list(self.external_contact_scope),
            "media_scope": list(self.media_scope),
            "state": self.state, "version": self.version,
        }


def create_gate1_request(store: TaskStore, task_id: str, *,
                         checklist: list[str],
                         environment: Mapping[str, Any],
                         external_contact_scope: list[str],
                         media_scope: list[str],
                         now_ms: int | None = None) -> Gate1Request:
    """为已确认任务生成 Gate1 请求并冻结绑定摘要（状态须待授权）。"""
    task = store.get_task(task_id)
    if task["state"] != "awaiting_authorization":
        raise ProductError("BAD_STATE",
                           f"{task_id} 需在 awaiting_authorization，现为 "
                           f"{task['state']}")
    if not checklist:
        raise ProductError("EMPTY_CHECKLIST", "Gate1 验收清单不得为空")
    budget = dict(task.get("budget") or {})
    digest = binding_digest(
        task_id=task_id, statement=task["statement"], track=task["track"],
        question_no=task["question_no"], toolchain=task["toolchain"],
        bank_sha256=task.get("bank_sha256", ""), checklist=list(checklist),
        budget=budget, environment=dict(environment),
        external_contact_scope=list(external_contact_scope),
        media_scope=list(media_scope), version=int(task["version"]))
    store.update_fields(
        task_id, gate1_digest=digest,
        gate1_checklist_json=list(checklist),
        environment_json=dict(environment),
        external_contact_scope_json=list(external_contact_scope),
        media_scope_json=list(media_scope),
        budget_json=budget)
    with store._tx() as conn:  # noqa: SLF001 —— 同包内部事件落库
        store._event(conn, task_id, "gate1_requested",  # noqa: SLF001
                     {"bound_digest": digest,
                      "checklist": list(checklist)}, now_ms or _now_ms())
    return Gate1Request(
        task_id=task_id, bound_digest=digest, checklist=list(checklist),
        budget=budget, environment=dict(environment),
        external_contact_scope=list(external_contact_scope),
        media_scope=list(media_scope), state=task["state"],
        version=int(task["version"]))


@dataclass
class DecisionResult:
    ok: bool
    code: str
    detail: str = ""
    state: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "code": self.code, "detail": self.detail,
                "state": self.state}


def current_binding(store: TaskStore, task_id: str) -> str:
    """按任务当前冻结字段重算绑定摘要（任何目标/范围字段改变都会变）。"""
    task = store.get_task(task_id)
    return binding_digest(
        task_id=task_id, statement=task["statement"], track=task["track"],
        question_no=task["question_no"], toolchain=task["toolchain"],
        bank_sha256=task.get("bank_sha256", ""),
        checklist=list(task.get("gate1_checklist") or []),
        budget=dict(task.get("budget") or {}),
        environment=dict(task.get("environment") or {}),
        external_contact_scope=list(task.get("external_contact_scope") or []),
        media_scope=list(task.get("media_scope") or []),
        version=int(task["version"]))


def _reject(store: TaskStore, task_id: str, code: str, detail: str,
            now_ms: int) -> DecisionResult:
    state = store.get_task(task_id)["state"]
    with store._tx() as conn:  # noqa: SLF001
        store._event(conn, task_id, "gate1_decision_rejected",  # noqa: SLF001
                     {"code": code, "detail": detail}, now_ms)
    return DecisionResult(False, code, detail, state)


def apply_decision(store: TaskStore, task_id: str,
                   payload: Mapping[str, Any], *,
                   config: ProductConfig,
                   now_ms: int | None = None) -> DecisionResult:
    """校验并落一条 Gate1 决定；任何不合法输入零状态变更。"""
    now = now_ms if now_ms is not None else _now_ms()
    try:
        task = store.get_task(task_id)
    except ProductError as exc:
        return DecisionResult(False, exc.code, exc.detail, "")
    if task["state"] != "awaiting_authorization":
        return _reject(store, task_id, "BAD_STATE",
                       f"当前状态 {task['state']} 不接受 Gate1 决定", now)
    if not isinstance(payload, Mapping):
        return _reject(store, task_id, "BAD_PAYLOAD",
                       "Gate1 决定必须是结构化对象；普通聊天文本不能代批", now)
    source = str(payload.get("source", ""))
    if source not in HUMAN_SOURCES:
        return _reject(store, task_id, "NOT_HUMAN_CHANNEL",
                       f"来源 {source!r} 非真人通道（普通聊天/代理不可代批）", now)
    allowed_sources = tuple(getattr(config, "allowed_gate1_sources",
                                    HUMAN_SOURCES))
    if source not in allowed_sources:
        code = ("PRODUCTION_FIXTURE_APPROVAL_FORBIDDEN"
                if source == "fixture_human" else "SOURCE_NOT_ALLOWED")
        return _reject(store, task_id, code,
                       f"当前配置不接受来源 {source!r}（允许 {list(allowed_sources)}）",
                       now)
    action = str(payload.get("action", ""))
    if action not in DECISIONS:
        return _reject(store, task_id, "UNKNOWN_DECISION",
                       f"未知决定 {action!r}", now)
    approver = str(payload.get("approver_id", ""))
    if approver != config.human_approver_id:
        return _reject(store, task_id, "UNAUTHORIZED_APPROVER",
                       f"批准者 {approver!r} 非授权真人", now)
    expires = payload.get("expires_at_ms")
    if isinstance(expires, bool) or not isinstance(expires, int):
        return _reject(store, task_id, "BAD_EXPIRY", "缺有效期", now)
    if expires <= now:
        return _reject(store, task_id, "APPROVAL_EXPIRED",
                       "授权已过期", now)
    if str(payload.get("task_id", "")) != task_id:
        return _reject(store, task_id, "TASK_MISMATCH", "任务号不符", now)
    bound = str(payload.get("bound_digest", ""))
    cur_bound = current_binding(store, task_id)
    if (not task.get("gate1_digest")
            or bound != task["gate1_digest"]
            or cur_bound != task["gate1_digest"]):
        return _reject(store, task_id, "BINDING_DIGEST_MISMATCH",
                       "绑定摘要与当前冻结目标不一致（目标已改变）", now)
    nonce = str(payload.get("nonce", ""))
    if not nonce:
        return _reject(store, task_id, "MISSING_NONCE", "缺决定随机数", now)
    human_text = str(payload.get("human_text", ""))
    decision = ("approve" if action == "approve" else "reject")
    with store._tx() as conn:  # noqa: SLF001
        # 并发/重放保护：任何已有 Gate1 决定都不得被二次写入覆盖
        prior = conn.execute(
            "SELECT decision, nonce FROM gate_decisions WHERE task_id=? AND gate=1",
            (task_id,)).fetchone()
        if prior is not None:
            store._event(conn, task_id, "gate1_decision_rejected",  # noqa: SLF001
                         {"code": "GATE1_DECISION_REPLAY",
                          "detail": f"已有决定 {prior['decision']}，拒绝重放/覆盖"},
                         now)
            return DecisionResult(
                False, "GATE1_DECISION_REPLAY",
                "已有 Gate1 决定，拒绝重放/覆盖", task["state"])
        try:
            conn.execute(
                "INSERT INTO gate_decisions(task_id, gate, decision,"
                " approver_id, bound_digest, expires_at_ms, nonce, source,"
                " human_text, decided_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (task_id, 1, decision, approver, bound, expires, nonce, source,
                 human_text, now))
        except sqlite3.IntegrityError:
            return DecisionResult(False, "GATE1_DECISION_REPLAY",
                                  "并发重放：已有 Gate1 决定", task["state"])
        store._event(conn, task_id, "gate1_decision_recorded",  # noqa: SLF001
                     {"decision": decision, "approver_id": approver,
                      "source": source, "bound_digest": bound}, now)
    if decision == "approve":
        store.queue_task(task_id, now_ms=now)
        return DecisionResult(True, "APPROVED", "", store.get_task(task_id)["state"])
    store.cancel_task(task_id, "gate1_reject", now_ms=now)
    return DecisionResult(True, "REJECTED", "", store.get_task(task_id)["state"])


def get_decision(store: TaskStore, task_id: str) -> "dict[str, Any] | None":
    row = store._conn.execute(  # noqa: SLF001
        "SELECT * FROM gate_decisions WHERE task_id=? AND gate=1",
        (task_id,)).fetchone()
    return dict(row) if row is not None else None


def decision_problem(store: TaskStore, task_id: str, *,
                     config: ProductConfig,
                     now_ms: int | None = None) -> str:
    """校验 Gate1 决定是否仍有效（不看任务状态）；返回 ok 或拒绝原因。"""
    now = now_ms if now_ms is not None else _now_ms()
    task = store.get_task(task_id)
    d = get_decision(store, task_id)
    if d is None:
        return "no_gate1_decision"
    if d["decision"] != "approve":
        return f"decision={d['decision']}"
    if d["approver_id"] != config.human_approver_id:
        return "approver_mismatch"
    allowed_sources = tuple(getattr(config, "allowed_gate1_sources",
                                    HUMAN_SOURCES))
    if d["source"] not in allowed_sources:
        return "source_not_allowed"
    if d["expires_at_ms"] <= now:
        return "approval_expired"
    if not task.get("gate1_digest") or d["bound_digest"] != task["gate1_digest"]:
        return "binding_digest_mismatch"
    if current_binding(store, task_id) != task["gate1_digest"]:
        return "binding_digest_changed"
    return "ok"


def can_start(store: TaskStore, task_id: str, *, config: ProductConfig,
              now_ms: int | None = None) -> "tuple[bool, str]":
    """工作进程启动前唯一闸口：无有效真人批准 → 不得排队/执行。"""
    now = now_ms if now_ms is not None else _now_ms()
    task = store.get_task(task_id)
    if task["state"] != "queued":
        return False, f"state={task['state']}"
    why = decision_problem(store, task_id, config=config, now_ms=now)
    return (why == "ok", why)


def fixture_payload(*, task_id: str, bound_digest: str,
                    expires_at_ms: int, action: str = "approve",
                    approver_id: str | None = None,
                    source: str = "fixture_human",
                    human_text: str = "", nonce: str | None = None
                    ) -> dict[str, Any]:
    """离线真人通道 fixture 载荷（测试/第三批真人通道转接共用形状）。"""
    return {
        "task_id": task_id,
        "bound_digest": bound_digest,
        "expires_at_ms": int(expires_at_ms),
        "action": action,
        "approver_id": approver_id if approver_id is not None else "",
        "source": source,
        "human_text": human_text,
        "nonce": nonce or uuid.uuid4().hex,
    }
