"""飞书机制离线层（T4a，AC12/AC13 离线部）。

- 卡片构造：结论、真实图片、关键数值、限制、复现入口、候选；能看视频附
  视频位；链接必须收件设备可达（不把 ``/mnt`` 路径伪装为链接；无授权报告
  服务则提供已授权附件）；三个决定分离（认可/补充意见、按项同意入库私有 KB
  或暂不入库、另行申请公开）；**卡片不含直接推送按钮**。
- 离线状态库：产品显式指定独立 SQLite（缺则报错，绝不回落旧飞书库）。
- 回调校验：验签、批准者、任务/候选摘要、有效期、卡片版本、重复回调幂等；
  过期/旧版/他人/错误摘要零写库；未知决定拒绝；补做请求新建关联修订，原判不改。
- 通知失败独立重试；发送结果不明先对账再决定是否重试；飞书不可达时本地报告
  可读并标记未送达。本模块不含真实网络调用（传输层由 mock/第三批注入）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from orchestrator.product.errors import ProductError

_ACTIONS = ("accept_findings", "reject", "approve_kb_items", "request_redo")
_FORBIDDEN_DB_PREFIXES = (
    "/mnt/artifacts/simpraxis/phase1", "/mnt/artifacts/simpraxis/phase2",
    "/mnt/artifacts/simpraxis/phase25", "/mnt/artifacts/simpraxis/phase26",
    "/mnt/artifacts/embodied-kb/data",
)


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _now_ms() -> int:
    return int(time.time() * 1000)


def sign_payload(payload: Mapping[str, Any], secret: str) -> str:
    body = {k: v for k, v in payload.items() if k != "signature"}
    return hmac.new(secret.encode("utf-8"), _canon(body).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def verify_signature(payload: Mapping[str, Any], secret: str) -> bool:
    sig = str(payload.get("signature", ""))
    if not sig:
        return False
    return hmac.compare_digest(sig, sign_payload(payload, secret))


def _safe_link(url: "str | None",
               authorized_hosts: "list[str]") -> "dict[str, Any]":
    """链接必须收件设备可达：/mnt 或非授权主机一律不当作链接。"""
    if not url:
        return {"url": None, "reachable": False, "reason": "no_link"}
    if "/mnt" in url or url.startswith("file:") or url.startswith("/"):
        return {"url": None, "reachable": False,
                "reason": "local_path_not_a_link"}
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return {"url": None, "reachable": False, "reason": "invalid_url"}
    if parsed.hostname not in set(authorized_hosts):
        return {"url": None, "reachable": False,
                "reason": f"host_not_authorized:{parsed.hostname}"}
    return {"url": url, "reachable": True, "reason": "ok"}


def build_result_card(
    *,
    task_id: str,
    card_version: int,
    result_summary: Mapping[str, Any],
    candidates: "list[Mapping[str, Any]]",
    media: "list[Mapping[str, Any]]" = (),
    report_url: "str | None" = None,
    video: "Mapping[str, Any] | None" = None,
    attachments: "list[Mapping[str, Any]]" = (),
    authorized_link_hosts: "list[str]" = (),
) -> dict[str, Any]:
    """构造 schema 2.0 风格结果卡（无按钮、无未授权链接）。"""
    verdict = str(result_summary.get("verdict", ""))
    scope = str(result_summary.get("scope", ""))
    checks = str(result_summary.get("checks", ""))
    limits = [str(x) for x in result_summary.get("limitations", [])]
    rerun = str(result_summary.get("rerun_entry", ""))
    key_values = dict(result_summary.get("key_values") or {})
    link = _safe_link(report_url, list(authorized_link_hosts))
    elements: list[dict[str, Any]] = []
    elements.append({"tag": "div", "text": {
        "tag": "lark_md",
        "content": f"**结论**：{verdict}\n{scope}\n约定检查：{checks}"}})
    if key_values:
        kv = "\n".join(f"- {k}: {v}" for k, v in sorted(key_values.items()))
        elements.append({"tag": "div", "text": {
            "tag": "lark_md", "content": f"**关键数值**\n{kv}"}})
    for m in media:
        elements.append({"tag": "img",
                         "img_key": f"attachment:{m.get('name', 'image')}",
                         "alt": {"tag": "plain_text",
                                 "content": str(m.get("caption", ""))}})
    if video:
        if video.get("available"):
            elements.append({"tag": "video",
                             "file_key": f"attachment:{video.get('name', 'video')}",
                             "caption": str(video.get("caption", ""))})
        else:
            elements.append({"tag": "div", "text": {
                "tag": "lark_md",
                "content": "视频未留存（无可用视频，不伪造）"}})
    elements.append({"tag": "div", "text": {
        "tag": "lark_md",
        "content": "**限制**\n" + ("\n".join(f"- {x}" for x in limits) or "- 无")}})
    elements.append({"tag": "div", "text": {
        "tag": "lark_md", "content": f"**复现入口**：{rerun or '未提供'}"}})
    if link["reachable"]:
        elements.append({"tag": "div", "text": {
            "tag": "lark_md", "content": f"报告链接：{link['url']}"}})
    else:
        att_names = [str(a.get("name", "")) for a in attachments]
        elements.append({"tag": "div", "text": {
            "tag": "lark_md",
            "content": ("报告链接不可达（不将本地路径当链接）；"
                        "已授权附件：" + ("、".join(att_names) or "无")
                        if att_names else
                        "报告链接不可达；无授权报告服务，请阅读本地报告")}})
    decision_schema = {
        "decision_1_findings": {"label": "认可/补充研究意见",
                                "options": ["accept_findings", "reject"],
                                "fields": ["human_notes"]},
        "decision_2_kb_items": {
            "label": "按项同意存入私有 KB 或暂不入库",
            "options": ["approve_kb_items"],
            "selected_only": [{"candidate_id": str(c.get("id", "")),
                               "candidate_version_digest": str(
                                   c.get("candidate_version_digest", ""))}
                              for c in candidates],
            "grant_scope": "仅所选候选版本私有 KB；不含 Git/外发/公开/后续版本",
        },
        "decision_3_public_request": {
            "label": "另行申请公开（单独决定，不随入库一并授权）",
            "options": ["public_request"],
        },
        "no_push_buttons": True,
    }
    for c in candidates:
        elements.append({"tag": "div", "text": {
            "tag": "lark_md",
            "content": (f"**候选 {c.get('id')}**：{c.get('title')}\n"
                        f"版本摘要：{c.get('candidate_version_digest')}")}})
    return {
        "schema": "2.0",
        "config": {"update_multi": True, "wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text",
                             "content": f"【SimPraxis】结果验收：{task_id}"},
                   "template": "blue"},
        "body": {"elements": elements},
        "task_id": task_id,
        "card_version": int(card_version),
        "link_check": link,
        "attachments": [{"name": str(a.get("name", "")),
                         "kind": "authorized_attachment"}
                        for a in attachments],
        "decision_schema": decision_schema,
        "kb_decision_state": "待人类选择",
        "preview_only": True,
        "not_sent": True,
    }


class OfflineGateStore:
    """产品独立飞书状态库（显式 db_path；绝不回退旧 PendingStore 默认库）。"""

    def __init__(self, db_path: "str | Path | None"):
        if db_path is None or str(db_path) == "":
            raise ProductError("GATE_DB_REQUIRED",
                               "产品飞书状态库必须显式指定独立路径")
        p = Path(db_path)
        rp = str(p.resolve(strict=False))
        for pref in _FORBIDDEN_DB_PREFIXES:
            if rp == pref or rp.startswith(pref + "/"):
                raise ProductError("GATE_DB_FORBIDDEN",
                                   f"拒绝旧飞书库/旧根路径：{rp}")
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db_path = p
        self._conn = sqlite3.connect(str(p), check_same_thread=False,
                                     isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript("""
        CREATE TABLE IF NOT EXISTS decisions(
          callback_id TEXT PRIMARY KEY,
          task_id TEXT NOT NULL,
          card_version INTEGER NOT NULL,
          decision TEXT NOT NULL,
          human_notes TEXT NOT NULL DEFAULT '',
          approver_id TEXT NOT NULL,
          source TEXT NOT NULL,
          selections_json TEXT NOT NULL DEFAULT '[]',
          kb_state TEXT NOT NULL DEFAULT 'none',
          received_at_ms INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS revisions(
          revision_id TEXT PRIMARY KEY,
          original_task_id TEXT NOT NULL,
          note TEXT NOT NULL DEFAULT '',
          created_at_ms INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notifications(
          notification_key TEXT PRIMARY KEY,
          task_id TEXT NOT NULL,
          status TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0,
          last_error TEXT NOT NULL DEFAULT '',
          message_id TEXT NOT NULL DEFAULT '',
          reconciled INTEGER NOT NULL DEFAULT 0,
          updated_at_ms INTEGER NOT NULL
        );
        """)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass

    def _tx(self):
        conn = self._conn

        class _Ctx:
            def __enter__(self_inner):
                conn.execute("BEGIN IMMEDIATE")
                return conn

            def __exit__(self_inner, et, ex, tb):
                if et is None:
                    conn.execute("COMMIT")
                else:
                    conn.execute("ROLLBACK")
                return False

        return _Ctx()

    def row_count(self, table: str = "decisions") -> int:
        return int(self._conn.execute(
            f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])

    def apply_callback(
        self, payload: Mapping[str, Any], *,
        secret: str,
        expected_task_id: str,
        current_card_version: int,
        allowed_approver_id: str,
        expected_candidates: Mapping[str, str],
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        """校验并持久化一条回调；任何拒绝路径零写库。"""
        now = now_ms if now_ms is not None else _now_ms()
        if not isinstance(payload, Mapping):
            return {"accepted": False, "code": "BAD_PAYLOAD"}
        if not verify_signature(payload, secret):
            return {"accepted": False, "code": "BAD_SIGNATURE"}
        cb_id = str(payload.get("callback_id", ""))
        if not cb_id:
            return {"accepted": False, "code": "MISSING_CALLBACK_ID"}
        existing = self._conn.execute(
            "SELECT * FROM decisions WHERE callback_id=?", (cb_id,)).fetchone()
        if existing is not None:
            d = dict(existing)
            d["selections"] = json.loads(d.pop("selections_json"))
            d.update({"accepted": True, "duplicate": True,
                      "code": "DUPLICATE_IDEMPOTENT"})
            return d
        if str(payload.get("task_id", "")) != expected_task_id:
            return {"accepted": False, "code": "TASK_MISMATCH"}
        if str(payload.get("approver_id", "")) != allowed_approver_id:
            return {"accepted": False, "code": "UNAUTHORIZED_APPROVER"}
        expires = payload.get("expires_at_ms")
        if isinstance(expires, bool) or not isinstance(expires, int) \
                or expires <= now:
            return {"accepted": False, "code": "CALLBACK_EXPIRED"}
        cv = payload.get("card_version")
        if isinstance(cv, bool) or not isinstance(cv, int):
            return {"accepted": False, "code": "BAD_CARD_VERSION"}
        if cv < current_card_version:
            return {"accepted": False, "code": "CARD_VERSION_STALE"}
        if cv > current_card_version:
            return {"accepted": False, "code": "CARD_VERSION_UNKNOWN"}
        action = str(payload.get("action", ""))
        if action not in _ACTIONS:
            return {"accepted": False, "code": "UNKNOWN_DECISION"}
        human_notes = str(payload.get("human_notes", ""))
        if action == "reject" and not human_notes.strip():
            return {"accepted": False, "code": "REJECT_NOTES_REQUIRED"}
        selections: list[dict[str, str]] = []
        kb_state = "none"
        if action == "approve_kb_items":
            raw_sel = payload.get("selections")
            if not isinstance(raw_sel, list) or not raw_sel:
                return {"accepted": False, "code": "NO_ITEMS_SELECTED"}
            for sel in raw_sel:
                if not isinstance(sel, Mapping):
                    return {"accepted": False, "code": "BAD_SELECTION"}
                cid = str(sel.get("candidate_id", ""))
                cdig = str(sel.get("candidate_version_digest", ""))
                if cid not in expected_candidates:
                    return {"accepted": False, "code": "CANDIDATE_NOT_SELECTABLE",
                            "detail": cid}
                if expected_candidates[cid] != cdig:
                    return {"accepted": False,
                            "code": "CANDIDATE_DIGEST_MISMATCH", "detail": cid}
                selections.append({"candidate_id": cid,
                                   "candidate_version_digest": cdig})
            kb_state = "已签收，待入库"
        decision = {
            "accept_findings": "accepted", "reject": "rejected",
            "approve_kb_items": "approved_kb_items",
            "request_redo": "redo_requested",
        }[action]
        revision_id = None
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO decisions(callback_id, task_id, card_version,"
                " decision, human_notes, approver_id, source,"
                " selections_json, kb_state, received_at_ms)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (cb_id, expected_task_id, cv, decision, human_notes,
                 allowed_approver_id, str(payload.get("source", "card_form")),
                 json.dumps(selections, ensure_ascii=False), kb_state, now))
            if action == "request_redo":
                revision_id = "rev-" + uuid.uuid4().hex[:12]
                conn.execute(
                    "INSERT INTO revisions(revision_id, original_task_id,"
                    " note, created_at_ms) VALUES(?,?,?,?)",
                    (revision_id, expected_task_id, human_notes, now))
        out = {"accepted": True, "duplicate": False, "decision": decision,
               "kb_state": kb_state, "selections": selections,
               "callback_id": cb_id}
        if revision_id:
            out["revision_id"] = revision_id
        return out

    def kb_approvals(self, task_id: "str | None" = None
                     ) -> list[dict[str, Any]]:
        q = ("SELECT * FROM decisions WHERE kb_state='已签收，待入库'"
             + (" AND task_id=?" if task_id else "") + " ORDER BY received_at_ms")
        rows = self._conn.execute(q, (task_id,) if task_id else ()).fetchall()
        return [dict(r) for r in rows]

    def decisions(self, task_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM decisions WHERE task_id=? ORDER BY received_at_ms",
            (task_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["selections"] = json.loads(d.pop("selections_json"))
            out.append(d)
        return out

    def notification(self, key: str) -> "dict[str, Any] | None":
        r = self._conn.execute(
            "SELECT * FROM notifications WHERE notification_key=?",
            (key,)).fetchone()
        return dict(r) if r is not None else None

    def _set_notification(self, key: str, task_id: str, status: str, *,
                          attempts: int, last_error: str = "",
                          message_id: str = "", reconciled: bool,
                          now_ms: int | None = None) -> None:
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO notifications(notification_key, task_id, status,"
                " attempts, last_error, message_id, reconciled, updated_at_ms)"
                " VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(notification_key) DO"
                " UPDATE SET status=excluded.status,"
                " attempts=excluded.attempts,"
                " last_error=excluded.last_error,"
                " message_id=excluded.message_id,"
                " reconciled=excluded.reconciled,"
                " updated_at_ms=excluded.updated_at_ms",
                (key, task_id, status, attempts, last_error, message_id,
                 1 if reconciled else 0, now))


class MockFeishuTransport:
    """离线 mock 传输层（方舟/飞书零触网；可注入失败/不明结果）。"""

    def __init__(self, mode: str = "ok"):
        if mode not in ("ok", "fail", "unknown"):
            raise ProductError("BAD_MOCK_MODE", mode)
        self.mode = mode
        self.sent: list[dict[str, Any]] = []

    def send(self, recipient: str, card: Mapping[str, Any]) -> dict[str, Any]:
        self.sent.append({"recipient": recipient, "card": dict(card)})
        if self.mode == "ok":
            return {"status": "sent", "message_id": "mock-" + uuid.uuid4().hex[:8]}
        if self.mode == "fail":
            return {"status": "failed", "error": "feishu_unreachable"}
        return {"status": "unknown", "error": "timeout_unknown_outcome"}


class NotificationManager:
    """通知发送/重试/对账（与实验执行解耦；失败不重跑实验）。"""

    def __init__(self, store: OfflineGateStore, transport: MockFeishuTransport):
        self.store = store
        self.transport = transport

    def send(self, *, task_id: str, notification_key: str,
             recipient: str, card: Mapping[str, Any]) -> dict[str, Any]:
        prev = self.store.notification(notification_key)
        if prev is not None:
            if prev["status"] == "sent":
                return {"status": "sent", "skipped": True,
                        "message_id": prev["message_id"]}
            if prev["status"] == "unknown" and not prev["reconciled"]:
                raise ProductError(
                    "SEND_OUTCOME_UNKNOWN",
                    "上次发送结果不明：先对账(reconcile)后才能重试")
        attempts = (int(prev["attempts"]) if prev else 0) + 1
        try:
            res = dict(self.transport.send(recipient, card))
        except Exception as exc:  # noqa: BLE001
            res = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        status = res.get("status", "failed")
        if status not in ("sent", "failed", "unknown"):
            status = "unknown"
        self.store._set_notification(  # noqa: SLF001
            notification_key, task_id, status, attempts=attempts,
            last_error=str(res.get("error", "")),
            message_id=str(res.get("message_id", "")), reconciled=False)
        return {"status": status, "attempts": attempts,
                "message_id": res.get("message_id", ""),
                "error": res.get("error", ""), "local_report_readable": True}

    def reconcile(self, *, task_id: str, notification_key: str,
                  confirmed_delivered: bool,
                  message_id: str = "") -> dict[str, Any]:
        prev = self.store.notification(notification_key)
        if prev is None:
            raise ProductError("NOTIFICATION_NOT_FOUND", notification_key)
        if prev["status"] != "unknown":
            return {"status": prev["status"], "reconciled": True}
        new_status = "sent" if confirmed_delivered else "failed"
        self.store._set_notification(  # noqa: SLF001
            notification_key, task_id, new_status,
            attempts=int(prev["attempts"]),
            last_error="" if confirmed_delivered else "reconciled_not_delivered",
            message_id=message_id or prev["message_id"], reconciled=True)
        return {"status": new_status, "reconciled": True}

    def state(self, notification_key: str) -> str:
        n = self.store.notification(notification_key)
        if n is None:
            return "unsent"
        return str(n["status"])
