"""真实飞书传输/回调适配（B3 T4b/T5/T6/T7 实证批）。

* 复用既有 ``orchestrator.feishu_gateway.client.FeishuGateway`` 的 HTTP/WS
  传输、图片上传与卡片协议（``cards.parse_card_event``）；**显式**传入独立
  产品状态库路径与证据目录（绝不回落到旧 phase1 默认库）。
* 所有产品卡 value 带 ``product="simpraxis.product.b3"`` 标记；回调经
  :class:`CallbackStore` 持久化：
  - 仅 owner 本人可操作（他人点击拒绝零落库）；
  - ``callback_id`` 主键幂等（重复回调只更新重复计数、不产生第二条决定）；
  - 有效期与卡片版本校验（过期/旧版卡不可覆盖新版）；
  - 联调卡（``t4b_replay``）明确 ``formal_approval=0``、``kb_state=none``，
    绝不作正式批准；Gate1 / T6 卡记录真人决定。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.feishu_gateway.cards import parse_card_event
from orchestrator.feishu_gateway.client import FeishuAPIError, FeishuGateway
from orchestrator.product.errors import ProductError

PRODUCT_MARKER = "simpraxis.product.b3"
ALLOWED_ACTIONS = {
    "t4b_replay": {"accept_findings", "reject"},
    "gate1": {"approve", "reject"},
    "t6_item": {"approve_kb_item", "decline_kb_item"},
    "result_ack": {"acknowledge", "request_redo"},
}
_FORMAL_BY_KIND = {"t4b_replay": 0, "gate1": 1, "t6_item": 1, "result_ack": 1}


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _now_ms() -> int:
    return int(time.time() * 1000)


class CallbackStore:
    """独立产品回调状态库（显式路径；不触旧 PendingStore 默认库）。"""

    def __init__(self, db_path: "str | Path", *, log_path: "str | Path | None" = None):
        if db_path is None or str(db_path) == "":
            raise ProductError("CALLBACK_DB_REQUIRED", "必须显式指定回调状态库")
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.log_path = Path(log_path) if log_path else self.path.with_suffix(".jsonl")
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False,
                                     isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript("""
        CREATE TABLE IF NOT EXISTS cards(
          card_key TEXT PRIMARY KEY,
          card_kind TEXT NOT NULL,
          task_id TEXT NOT NULL,
          card_version INTEGER NOT NULL,
          recipient TEXT NOT NULL,
          message_id TEXT NOT NULL DEFAULT '',
          open_chat_id TEXT NOT NULL DEFAULT '',
          sent_at_ms INTEGER NOT NULL,
          expires_at_ms INTEGER NOT NULL,
          expected_json TEXT NOT NULL DEFAULT '{}',
          content_sha256 TEXT NOT NULL,
          schema_name TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'sent'
        );
        CREATE TABLE IF NOT EXISTS callbacks(
          callback_id TEXT PRIMARY KEY,
          card_key TEXT NOT NULL,
          card_kind TEXT NOT NULL,
          task_id TEXT NOT NULL,
          card_version INTEGER NOT NULL,
          action TEXT NOT NULL,
          selection_json TEXT NOT NULL DEFAULT '{}',
          human_notes TEXT NOT NULL DEFAULT '',
          operator_open_id TEXT NOT NULL,
          message_id TEXT NOT NULL DEFAULT '',
          open_chat_id TEXT NOT NULL DEFAULT '',
          received_at_ms INTEGER NOT NULL,
          formal_approval INTEGER NOT NULL,
          kb_state TEXT NOT NULL DEFAULT 'none',
          purpose TEXT NOT NULL,
          duplicate_count INTEGER NOT NULL DEFAULT 0
        );
        """)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass

    def register_card(self, *, card_key: str, card_kind: str, task_id: str,
                      card_version: int, recipient: str,
                      sent_at_ms: int, expires_at_ms: int,
                      expected: Mapping[str, Any], card: Mapping[str, Any],
                      message_id: str, open_chat_id: str,
                      schema_name: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO cards(card_key, card_kind, task_id,"
            " card_version, recipient, message_id, open_chat_id, sent_at_ms,"
            " expires_at_ms, expected_json, content_sha256, schema_name,"
            " status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (card_key, card_kind, task_id, int(card_version), recipient,
             message_id, open_chat_id, int(sent_at_ms), int(expires_at_ms),
             json.dumps(dict(expected), ensure_ascii=False, sort_keys=True),
             _sha_text(_canon(card)), schema_name, "sent"))

    def card(self, task_id: str, card_kind: str) -> "dict[str, Any] | None":
        r = self._conn.execute(
            "SELECT * FROM cards WHERE task_id=? AND card_kind=?"
            " ORDER BY sent_at_ms DESC LIMIT 1", (task_id, card_kind)).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["expected"] = json.loads(d.pop("expected_json") or "{}")
        return d

    def callbacks(self, task_id: "str | None" = None) -> list[dict[str, Any]]:
        q = "SELECT * FROM callbacks"
        params: tuple[Any, ...] = ()
        if task_id is not None:
            q += " WHERE task_id=?"
            params = (task_id,)
        q += " ORDER BY received_at_ms, callback_id"
        rows = self._conn.execute(q, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["formal_approval"] = bool(d["formal_approval"])
            d["selection"] = json.loads(d.pop("selection_json") or "{}")
            out.append(d)
        return out

    def _log(self, rec: Mapping[str, Any]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(rec), ensure_ascii=False,
                                sort_keys=True) + "\n")
        try:
            os.chmod(self.log_path, 0o600)
        except OSError:
            pass

    def handle_callback(self, value: Mapping[str, Any], feedback: str,
                        operator: str, message_id: "str | None",
                        open_chat_id: "str | None", *,
                        expected_operator: str,
                        current_version: "int | None" = None,
                        now_ms: "int | None" = None) -> dict[str, Any]:
        now = now_ms if now_ms is not None else _now_ms()
        if not isinstance(value, Mapping) or value.get("product") != PRODUCT_MARKER:
            return {"ok": False, "code": "NOT_PRODUCT_CARD"}
        if operator != expected_operator:
            return {"ok": False, "code": "UNAUTHORIZED_OPERATOR",
                    "toast": {"type": "error",
                              "content": "非本人操作，已拒绝且未记录"}}
        cb_id = str(value.get("callback_id", ""))
        if not cb_id:
            return {"ok": False, "code": "MISSING_CALLBACK_ID"}
        existing = self._conn.execute(
            "SELECT * FROM callbacks WHERE callback_id=?", (cb_id,)).fetchone()
        if existing is not None:
            self._conn.execute(
                "UPDATE callbacks SET duplicate_count=duplicate_count+1"
                " WHERE callback_id=?", (cb_id,))
            return {"ok": True, "duplicate": True,
                    "code": "DUPLICATE_IDEMPOTENT",
                    "callback_id": cb_id,
                    "toast": {"type": "info",
                              "content": "重复点击已忽略（决定只记一次）"}}
        card_kind = str(value.get("card_kind", ""))
        if card_kind not in ALLOWED_ACTIONS:
            return {"ok": False, "code": "UNKNOWN_CARD_KIND"}
        action = str(value.get("action", ""))
        if action not in ALLOWED_ACTIONS[card_kind]:
            return {"ok": False, "code": "UNKNOWN_DECISION",
                    "toast": {"type": "error", "content": "未知决定，已忽略"}}
        task_id = str(value.get("task_id", ""))
        card = self.card(task_id, card_kind)
        if card is None:
            return {"ok": False, "code": "CARD_NOT_FOUND"}
        if card["recipient"] != expected_operator:
            return {"ok": False, "code": "RECIPIENT_MISMATCH"}
        if message_id and card["message_id"] and \
                message_id != card["message_id"]:
            return {"ok": False, "code": "MESSAGE_MISMATCH"}
        cv = value.get("card_version")
        if isinstance(cv, bool) or not isinstance(cv, int):
            return {"ok": False, "code": "BAD_CARD_VERSION"}
        want_version = current_version if current_version is not None \
            else int(card["card_version"])
        if cv < want_version:
            return {"ok": False, "code": "CARD_VERSION_STALE",
                    "toast": {"type": "info",
                              "content": "旧版卡片已失效，请操作新版卡"}}
        if cv > want_version:
            return {"ok": False, "code": "CARD_VERSION_UNKNOWN"}
        expires = int(card["expires_at_ms"])
        if now > expires:
            return {"ok": False, "code": "CALLBACK_EXPIRED",
                    "toast": {"type": "info", "content": "授权已过期，未记录"}}
        if card_kind in ("gate1",) and action == "reject" \
                and not (feedback or "").strip():
            return {"ok": False, "code": "REJECT_NOTES_REQUIRED"}
        selection: dict[str, Any] = {}
        expected = card.get("expected") or {}
        if card_kind == "gate1" and expected.get("bound_digest"):
            if value.get("bound_digest") != expected["bound_digest"]:
                return {"ok": False, "code": "BINDING_DIGEST_MISMATCH"}
        if card_kind == "t6_item":
            if value.get("candidate_id") != expected.get("candidate_id") or \
                    value.get("candidate_version_digest") != \
                    expected.get("candidate_version_digest"):
                return {"ok": False, "code": "CANDIDATE_DIGEST_MISMATCH"}
            selection = {"candidate_id": expected.get("candidate_id"),
                         "candidate_version_digest":
                             expected.get("candidate_version_digest")}
        formal = bool(_FORMAL_BY_KIND[card_kind])
        kb_state = "none"
        if card_kind == "t6_item" and action == "approve_kb_item":
            kb_state = "已签收，待入库"
        try:
            self._conn.execute(
                "INSERT INTO callbacks(callback_id, card_key, card_kind,"
                " task_id, card_version, action, selection_json, human_notes,"
                " operator_open_id, message_id, open_chat_id, received_at_ms,"
                " formal_approval, kb_state, purpose, duplicate_count)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (cb_id, card["card_key"], card_kind, task_id, cv, action,
                 json.dumps(selection, ensure_ascii=False), feedback or "",
                 operator, message_id or "", open_chat_id or "", now,
                 1 if formal else 0, kb_state,
                 "t4b_replay" if card_kind == "t4b_replay" else card_kind))
        except sqlite3.IntegrityError:
            return {"ok": True, "duplicate": True,
                    "code": "DUPLICATE_IDEMPOTENT", "callback_id": cb_id}
        rec = {
            "callback_id": cb_id, "card_kind": card_kind, "task_id": task_id,
            "card_version": cv, "action": action, "selection": selection,
            "human_notes": feedback or "", "operator_open_id": operator,
            "message_id": message_id or "", "open_chat_id": open_chat_id or "",
            "received_at_ms": now, "formal_approval": formal,
            "kb_state": kb_state,
            "purpose": "t4b_replay" if card_kind == "t4b_replay" else card_kind,
        }
        self._log(rec)
        return {"ok": True, "duplicate": False, "code": "RECORDED",
                "toast": {"type": "success",
                          "content": ("联调记录已收到（仅记日志，不作正式批准）"
                                      if card_kind == "t4b_replay"
                                      else "决定已记录")},
                **rec}


class LiveProductGateway(FeishuGateway):
    """真实飞书网关（显式产品独立状态库；产品卡回调走 CallbackStore）。"""

    def __init__(self, app_id: str, app_secret: str, owner_open_id: str, *,
                 callback_store: CallbackStore, evidence_dir: "str | Path",
                 run_dir: "str | Path",
                 legacy_store_path: "str | Path | None" = None,
                 version_resolver: "Callable[[Mapping[str, Any]], int | None] | None" = None,
                 start_ws: bool = True):
        self.callback_store = callback_store
        self.version_resolver = version_resolver
        legacy = legacy_store_path or (callback_store.path.parent /
                                       "legacy_pending.sqlite")
        super().__init__(
            app_id, app_secret, owner_open_id,
            db_path=str(legacy), evidence_dir=str(evidence_dir),
            run_dir=str(run_dir), start_ws=start_ws)

    def _handle_card(self, data: Any) -> Any:
        try:
            value, feedback, operator, chat_id, open_message_id = \
                parse_card_event(data)
        except Exception:  # noqa: BLE001
            return super()._handle_card(data)
        if isinstance(value, dict) and value.get("product") == PRODUCT_MARKER:
            cur_ver = None
            if self.version_resolver is not None:
                try:
                    cur_ver = self.version_resolver(value)
                except Exception:  # noqa: BLE001
                    cur_ver = None
            res = self.callback_store.handle_callback(
                value, feedback or "", operator or "", open_message_id,
                chat_id, expected_operator=self.owner_open_id,
                current_version=cur_ver)
            toast = res.get("toast") or (
                {"type": "success", "content": "已记录"} if res.get("ok")
                else {"type": "error", "content": f"未记录：{res.get('code')}"})
            return self._toast(toast)
        return super()._handle_card(data)

    # ---- 产品发送接口 ----
    def upload_image_file(self, path: "str | Path") -> str:
        return self.upload_image(path)

    def send_product_card(self, card: Mapping[str, Any], *,
                          card_key: str, card_kind: str, task_id: str,
                          card_version: int, recipient: str | None = None,
                          expires_at_ms: int, expected: Mapping[str, Any] | None = None,
                          formed_required: bool = True, now_ms: int | None = None
                          ) -> dict[str, Any]:
        rcpt = recipient or self.owner_open_id
        sent = self._send_interactive(rcpt, dict(card), dict(card),
                                      form_required=formed_required)
        now = now_ms if now_ms is not None else _now_ms()
        self.callback_store.register_card(
            card_key=card_key, card_kind=card_kind, task_id=task_id,
            card_version=card_version, recipient=rcpt,
            sent_at_ms=now, expires_at_ms=expires_at_ms,
            expected=dict(expected or {}), card=card,
            message_id=str(sent.get("message_id") or ""),
            open_chat_id=str(sent.get("chat_id") or ""),
            schema_name=str(sent.get("schema") or ""))
        return sent

    def send_text_owner(self, text: str) -> str:
        return self.send_text(self.owner_open_id, text, receive_id_type="open_id")

    def send_image_message(self, image_key: str) -> str:
        body = self._post_json(
            f"{self.BASE}/im/v1/messages?receive_id_type=open_id",
            {"receive_id": self.owner_open_id, "msg_type": "image",
             "content": json.dumps({"image_key": image_key})},
            api="im.messages.image")
        return str(body.get("data", {}).get("message_id", ""))


def gateway_from_product_env(*, callback_store: CallbackStore,
                             evidence_dir: "str | Path",
                             run_dir: "str | Path",
                             version_resolver=None,
                             start_ws: bool = True) -> LiveProductGateway:
    app_id = os.environ.get("FEISHU_APP_ID", "")
    app_secret = os.environ.get("FEISHU_APP_SECRET", "")
    owner = os.environ.get("FEISHU_RECEIVE_ID", "")
    if not (app_id and app_secret and owner):
        raise ProductError("FEISHU_ENV_MISSING",
                           "FEISHU_APP_ID/FEISHU_APP_SECRET/FEISHU_RECEIVE_ID 缺失")
    return LiveProductGateway(
        app_id, app_secret, owner, callback_store=callback_store,
        evidence_dir=evidence_dir, run_dir=run_dir,
        version_resolver=version_resolver, start_ws=start_ws)
