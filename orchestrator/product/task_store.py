"""单机持久队列、任务状态机与任务根（T2.2，AC08）。

- SQLite 持久队列（``<product_root>/state/product_queue.sqlite``，0600）；
  状态 ``待确认→待授权→排队→执行→独立验证→已交付``，可暂停/取消/恢复；
  结果独立标记（成功/部分完成/负结果/外部阻塞/资源耗尽/用户取消）。
- 任务根 ``<product_root>/tasks/<id>/``：``work/`` 仅执行者写；
  ``state/evidence/result/review`` 由宿主保管；目录 0700、文件 0600；
  ID 宿主生成（``pt-<12 hex>``）不拼用户原话；拒绝越界路径/符号链接逃逸。
- 租约防重复执行；仅在完整步骤提交后写检查点；副作用幂等键表；
  到期租约恢复（崩溃/并发恢复）不重放已确认副作用。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError

STATES = ("awaiting_confirmation", "awaiting_authorization", "queued",
          "running", "verifying", "delivered", "cancelled")
RESULT_STATUSES = ("success", "partial", "negative", "external_blocked",
                   "resource_exhausted", "user_cancelled")
STATE_LABELS = {
    "awaiting_confirmation": "待确认",
    "awaiting_authorization": "待授权",
    "queued": "排队",
    "running": "执行",
    "verifying": "独立验证",
    "delivered": "已交付",
    "cancelled": "已取消",
}
_ALLOWED = {
    "awaiting_confirmation": {"awaiting_authorization", "cancelled"},
    "awaiting_authorization": {"queued", "cancelled"},
    "queued": {"running", "cancelled"},
    "running": {"verifying", "delivered", "queued", "cancelled"},
    "verifying": {"delivered", "queued", "cancelled"},
    "delivered": set(),
    "cancelled": set(),
}
_TASK_ID_RE = re.compile(r"^pt-[0-9a-f]{12}$")
_AREAS = ("work", "state", "evidence", "result", "review")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(
  task_id TEXT PRIMARY KEY,
  submission_key TEXT NOT NULL UNIQUE,
  revision_of TEXT,
  state TEXT NOT NULL,
  result_status TEXT,
  paused INTEGER NOT NULL DEFAULT 0,
  track INTEGER,
  question_no INTEGER,
  toolchain TEXT,
  title TEXT NOT NULL DEFAULT '',
  statement TEXT NOT NULL,
  bank_path TEXT NOT NULL DEFAULT '',
  bank_sha256 TEXT NOT NULL DEFAULT '',
  bank_version TEXT NOT NULL DEFAULT '',
  question_snapshot_json TEXT,
  budget_json TEXT NOT NULL DEFAULT '{}',
  gate1_digest TEXT,
  gate1_checklist_json TEXT,
  environment_json TEXT NOT NULL DEFAULT '{}',
  external_contact_scope_json TEXT NOT NULL DEFAULT '[]',
  media_scope_json TEXT NOT NULL DEFAULT '[]',
  lease_owner TEXT,
  lease_expires_ms INTEGER,
  version INTEGER NOT NULL DEFAULT 1,
  created_at_ms INTEGER NOT NULL,
  updated_at_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
  task_id TEXT NOT NULL, seq INTEGER NOT NULL, ts_ms INTEGER NOT NULL,
  kind TEXT NOT NULL, detail_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(task_id, seq)
);
CREATE TABLE IF NOT EXISTS checkpoints(
  task_id TEXT NOT NULL, step TEXT NOT NULL, data_json TEXT NOT NULL,
  ts_ms INTEGER NOT NULL, PRIMARY KEY(task_id, step)
);
CREATE TABLE IF NOT EXISTS effects(
  task_id TEXT NOT NULL, effect_key TEXT NOT NULL, ts_ms INTEGER NOT NULL,
  PRIMARY KEY(task_id, effect_key)
);
CREATE TABLE IF NOT EXISTS gate_decisions(
  task_id TEXT NOT NULL, gate INTEGER NOT NULL, decision TEXT NOT NULL,
  approver_id TEXT NOT NULL, bound_digest TEXT NOT NULL,
  expires_at_ms INTEGER NOT NULL, nonce TEXT NOT NULL,
  source TEXT NOT NULL, human_text TEXT NOT NULL DEFAULT '',
  decided_at_ms INTEGER NOT NULL, PRIMARY KEY(task_id, gate)
);
CREATE TABLE IF NOT EXISTS bank_observations(
  path TEXT NOT NULL, sha256 TEXT NOT NULL,
  first_seen_ms INTEGER NOT NULL, last_seen_ms INTEGER NOT NULL,
  PRIMARY KEY(path, sha256)
);
"""

_JSON_COLS = ("question_snapshot_json", "budget_json",
              "gate1_checklist_json", "environment_json",
              "external_contact_scope_json", "media_scope_json")
_DECODE_MAP = {
    "question_snapshot_json": "question_snapshot",
    "budget_json": "budget",
    "gate1_checklist_json": "gate1_checklist",
    "environment_json": "environment",
    "external_contact_scope_json": "external_contact_scope",
    "media_scope_json": "media_scope",
}


def _now_ms() -> int:
    return int(time.time() * 1000)


class TaskStore:
    """产品队列/状态机/任务根（显式 root，绝不回退旧默认目录）。"""

    def __init__(self, root: "str | Path"):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        self.db_path = self.root / "state" / "product_queue.sqlite"
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.db_path.parent, 0o700)
        except OSError:
            pass
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False,
                                     isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(_SCHEMA)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    # -- 基础 -------------------------------------------------------------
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

            def __exit__(self_inner, exc_type, exc, tb):
                if exc_type is None:
                    conn.execute("COMMIT")
                else:
                    conn.execute("ROLLBACK")
                return False

        return _Ctx()

    def _event(self, conn: sqlite3.Connection, task_id: str, kind: str,
               detail: Mapping[str, Any] | None = None,
               now_ms: int | None = None) -> None:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS m FROM events WHERE task_id=?",
            (task_id,)).fetchone()
        seq = int(row["m"]) + 1
        conn.execute(
            "INSERT INTO events(task_id, seq, ts_ms, kind, detail_json) "
            "VALUES(?,?,?,?,?)",
            (task_id, seq, now_ms if now_ms is not None else _now_ms(), kind,
             json.dumps(dict(detail or {}), ensure_ascii=False, sort_keys=True)))

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        for col, name in _DECODE_MAP.items():
            raw = d.pop(col, None)
            d[name] = json.loads(raw) if raw else ({} if name != "question_snapshot" else None)
        return d

    def _require_task_id(self, task_id: str) -> str:
        if not isinstance(task_id, str) or not _TASK_ID_RE.match(task_id):
            raise ProductError("BAD_TASK_ID", f"非法任务号：{task_id!r}")
        return task_id

    def task_dir(self, task_id: str) -> Path:
        self._require_task_id(task_id)
        p = self.root / "tasks" / task_id
        if str(p.resolve(strict=False)).find("..") >= 0:
            raise ProductError("PATH_ESCAPE", str(p))
        return p

    def task_path(self, task_id: str, area: str, rel: str = "") -> Path:
        """任务内路径守卫：拒绝绝对路径、``..``、符号链接逃逸与跨区写入。"""
        self._require_task_id(task_id)
        if area not in _AREAS:
            raise ProductError("BAD_AREA", f"area 必须为 {_AREAS}，收到 {area!r}")
        base = self.task_dir(task_id) / area
        if rel == "":
            return base
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise ProductError("PATH_ESCAPE", f"拒绝越界相对路径：{rel!r}")
        target = base / rel
        cur = base
        for part in Path(rel).parts:
            cur = cur / part
            if cur.is_symlink():
                raise ProductError("PATH_SYMLINK_ESCAPE",
                                   f"拒绝符号链接路径段：{cur}")
        resolved = target.resolve(strict=False)
        try:
            resolved.relative_to(base.resolve(strict=False))
        except ValueError:
            raise ProductError("PATH_ESCAPE", f"路径逃逸：{rel!r}") from None
        return target

    def write_task_file(self, task_id: str, area: str, rel: str,
                        data: "str | bytes", *, mode: int = 0o600) -> Path:
        p = self.task_path(task_id, area, rel)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            p.write_bytes(data)
        try:
            os.chmod(p, mode)
        except OSError:
            pass
        return p

    def read_task_file(self, task_id: str, area: str,
                       rel: str) -> bytes:
        return self.task_path(task_id, area, rel).read_bytes()

    # -- 建任务（幂等） ---------------------------------------------------
    def create_task(self, *, submission_key: str, statement: str,
                    track: int | None, question_no: int | None,
                    toolchain: str | None, title: str,
                    bank_path: str = "", bank_sha256: str = "",
                    bank_version: str = "",
                    question_snapshot: Mapping[str, Any] | None,
                    budget: Mapping[str, Any] | None = None,
                    environment: Mapping[str, Any] | None = None,
                    external_contact_scope: list[str] | None = None,
                    media_scope: list[str] | None = None,
                    revision_of: str | None = None,
                    now_ms: int | None = None) -> "tuple[dict[str, Any], bool]":
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM tasks WHERE submission_key=?",
                (submission_key,)).fetchone()
            bank_event: "tuple[str, dict[str, Any]] | None" = None
            if bank_path:
                prior = [r["sha256"] for r in conn.execute(
                    "SELECT sha256 FROM bank_observations WHERE path=?"
                    " ORDER BY first_seen_ms, sha256",
                    (bank_path,)).fetchall()]
                conn.execute(
                    "INSERT INTO bank_observations(path, sha256, first_seen_ms,"
                    " last_seen_ms) VALUES(?,?,?,?) ON CONFLICT(path, sha256) "
                    "DO UPDATE SET last_seen_ms=excluded.last_seen_ms",
                    (bank_path, bank_sha256, now, now))
                if prior and bank_sha256 not in prior:
                    bank_event = ("bank_changed",
                                  {"path": bank_path, "sha256": bank_sha256,
                                   "previous": prior})
                elif bank_sha256 in prior and len(prior) > 1 and \
                        prior[-1] != bank_sha256:
                    bank_event = ("bank_restored",
                                  {"path": bank_path, "sha256": bank_sha256,
                                   "history": prior})
            if existing is not None:
                if bank_event is not None:
                    self._event(conn, existing["task_id"], bank_event[0],
                                bank_event[1], now)
                return self._row_to_dict(existing), False
            task_id = "pt-" + uuid.uuid4().hex[:12]
            conn.execute(
                "INSERT INTO tasks(task_id, submission_key, revision_of, state,"
                " track, question_no, toolchain, title, statement, bank_path,"
                " bank_sha256, bank_version, question_snapshot_json,"
                " budget_json, environment_json, external_contact_scope_json,"
                " media_scope_json, created_at_ms, updated_at_ms)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, submission_key, revision_of, "awaiting_confirmation",
                 track, question_no, toolchain, title, statement, bank_path,
                 bank_sha256, bank_version,
                 json.dumps(question_snapshot, ensure_ascii=False)
                 if question_snapshot is not None else None,
                 json.dumps(dict(budget or {}), ensure_ascii=False, sort_keys=True),
                 json.dumps(dict(environment or {}), ensure_ascii=False,
                            sort_keys=True),
                 json.dumps(list(external_contact_scope or []), ensure_ascii=False),
                 json.dumps(list(media_scope or []), ensure_ascii=False),
                 now, now))
            self._event(conn, task_id, "task_created",
                        {"track": track, "question_no": question_no,
                         "toolchain": toolchain}, now)
            if bank_event is not None:
                self._event(conn, task_id, bank_event[0], bank_event[1], now)
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        # 任务根（宿主创建；宿主保管 state/evidence/result/review）
        td = self.task_dir(task_id)
        for area in _AREAS:
            d = td / area
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass
        self.write_task_file(
            task_id, "state", "submission.json",
            json.dumps(self._row_to_dict(row), ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n")
        return self._row_to_dict(row), True

    # -- 读 -----------------------------------------------------------------
    def get_task(self, task_id: str) -> dict[str, Any]:
        self._require_task_id(task_id)
        row = self._conn.execute("SELECT * FROM tasks WHERE task_id=?",
                                 (task_id,)).fetchone()
        if row is None:
            raise ProductError("TASK_NOT_FOUND", f"任务不存在：{task_id}")
        return self._row_to_dict(row)

    def list_tasks(self, *, state: str | None = None) -> list[dict[str, Any]]:
        if state is None:
            rows = self._conn.execute(
                "SELECT * FROM tasks ORDER BY created_at_ms, task_id").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM tasks WHERE state=? ORDER BY created_at_ms,"
                " task_id", (state,)).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def events(self, task_id: str) -> list[dict[str, Any]]:
        self._require_task_id(task_id)
        rows = self._conn.execute(
            "SELECT seq, ts_ms, kind, detail_json FROM events WHERE task_id=?"
            " ORDER BY seq", (task_id,)).fetchall()
        return [{"seq": r["seq"], "ts_ms": r["ts_ms"], "kind": r["kind"],
                 "detail": json.loads(r["detail_json"])} for r in rows]

    # -- 状态机 -------------------------------------------------------------
    def _transition(self, task_id: str, new_state: str, *, kind: str,
                    detail: Mapping[str, Any] | None = None,
                    allowed_from: "tuple[str, ...] | None" = None,
                    now_ms: int | None = None) -> dict[str, Any]:
        if new_state not in STATES:
            raise ProductError("BAD_STATE", f"未知状态：{new_state!r}")
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", f"任务不存在：{task_id}")
            cur = row["state"]
            if allowed_from is not None and cur not in allowed_from:
                raise ProductError("BAD_TRANSITION",
                                   f"{task_id}: {cur} -> {new_state} 不允许"
                                   f"（要求 from {allowed_from}）")
            if new_state != cur and new_state not in _ALLOWED.get(cur, set()):
                raise ProductError("BAD_TRANSITION",
                                   f"{task_id}: {cur} -> {new_state} 非法")
            if new_state != cur:
                conn.execute(
                    "UPDATE tasks SET state=?, updated_at_ms=? WHERE task_id=?",
                    (new_state, now, task_id))
                self._event(conn, task_id, kind,
                            {"from": cur, "to": new_state, **(detail or {})},
                            now)
            out = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        return self._row_to_dict(out)

    def confirm_task(self, task_id: str, *, now_ms: int | None = None
                     ) -> dict[str, Any]:
        return self._transition(
            task_id, "awaiting_authorization", kind="task_confirmed",
            allowed_from=("awaiting_confirmation",), now_ms=now_ms)

    def queue_task(self, task_id: str, *, now_ms: int | None = None
                   ) -> dict[str, Any]:
        return self._transition(
            task_id, "queued", kind="task_queued",
            allowed_from=("awaiting_authorization", "queued"), now_ms=now_ms)

    def start_verifying(self, task_id: str, *, now_ms: int | None = None
                        ) -> dict[str, Any]:
        return self._transition(
            task_id, "verifying", kind="task_verifying",
            allowed_from=("running",), now_ms=now_ms)

    def finalize_task(self, task_id: str, result_status: str, *,
                      detail: Mapping[str, Any] | None = None,
                      now_ms: int | None = None) -> dict[str, Any]:
        if result_status not in RESULT_STATUSES:
            raise ProductError("BAD_RESULT_STATUS",
                               f"结果状态非法：{result_status!r}")
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            cur = row["state"]
            if cur == "delivered":
                raise ProductError("ALREADY_DELIVERED", task_id)
            if "delivered" not in _ALLOWED.get(cur, set()):
                raise ProductError("BAD_TRANSITION",
                                   f"{task_id}: {cur} -> delivered 非法")
            conn.execute(
                "UPDATE tasks SET state='delivered', result_status=?,"
                " lease_owner=NULL, lease_expires_ms=NULL, updated_at_ms=?"
                " WHERE task_id=?",
                (result_status, now, task_id))
            self._event(conn, task_id, "task_delivered",
                        {"from": cur, "result_status": result_status,
                         **(dict(detail or {}))}, now)
            out = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        return self._row_to_dict(out)

    def cancel_task(self, task_id: str, reason: str = "",
                    *, now_ms: int | None = None) -> dict[str, Any]:
        """取消：只回收本任务资源并保留证据（结果标 user_cancelled）。"""
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            cur = row["state"]
            if cur in ("delivered", "cancelled"):
                return self._row_to_dict(row)
            conn.execute(
                "UPDATE tasks SET state='cancelled', result_status="
                "'user_cancelled', lease_owner=NULL, lease_expires_ms=NULL,"
                " updated_at_ms=? WHERE task_id=?", (now, task_id))
            self._event(conn, task_id, "task_cancelled",
                        {"from": cur, "reason": reason}, now)
            out = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        return self._row_to_dict(out)

    def pause_task(self, task_id: str, *, now_ms: int | None = None
                   ) -> dict[str, Any]:
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            if row["state"] in ("delivered", "cancelled"):
                raise ProductError("BAD_TRANSITION",
                                   f"{task_id}: 终态不可暂停")
            if not row["paused"]:
                conn.execute("UPDATE tasks SET paused=1, updated_at_ms=?"
                             " WHERE task_id=?", (now, task_id))
                self._event(conn, task_id, "task_paused", {}, now)
        return self.get_task(task_id)

    def resume_task(self, task_id: str, *, now_ms: int | None = None
                    ) -> dict[str, Any]:
        """恢复（幂等；并发恢复不产生重复排队/重复执行）。"""
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            cur = row["state"]
            if cur in ("delivered", "cancelled"):
                return self._row_to_dict(row)
            lease_live = (row["lease_owner"] is not None
                          and (row["lease_expires_ms"] or 0) > now)
            if cur == "running" and lease_live:
                return self._row_to_dict(row)
            updates = ["paused=0", "updated_at_ms=?"]
            params: list[Any] = [now]
            if cur == "running":
                updates += ["state='queued'", "lease_owner=NULL",
                            "lease_expires_ms=NULL"]
            conn.execute(f"UPDATE tasks SET {', '.join(updates)} "
                         "WHERE task_id=?", (*params, task_id))
            self._event(conn, task_id, "task_resumed",
                        {"from": cur, "to": row["state"] if cur != "running"
                         else "queued"}, now)
        return self.get_task(task_id)

    # -- 租约（同一时刻至多一个执行者） -------------------------------------
    def acquire_lease(self, task_id: str, owner: str, ttl_s: int, *,
                      now_ms: int | None = None) -> "dict[str, Any] | None":
        if not owner or ttl_s <= 0:
            raise ProductError("BAD_LEASE", "owner 非空且 ttl_s>0")
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            if row["paused"] or row["state"] not in ("queued", "running"):
                return None
            if row["lease_owner"] is not None and \
                    (row["lease_expires_ms"] or 0) > now and \
                    row["lease_owner"] != owner:
                return None
            if row["state"] == "running" and row["lease_owner"] not in (
                    None, owner) and (row["lease_expires_ms"] or 0) > now:
                return None
            cur_state = row["state"]
            if cur_state not in ("queued", "running"):
                return None
            conn.execute(
                "UPDATE tasks SET state='running', lease_owner=?,"
                " lease_expires_ms=?, updated_at_ms=? WHERE task_id=?",
                (owner, now + int(ttl_s * 1000), now, task_id))
            if cur_state != "running":
                self._event(conn, task_id, "lease_acquired",
                            {"owner": owner, "ttl_s": ttl_s}, now)
            else:
                self._event(conn, task_id, "lease_renewed",
                            {"owner": owner, "ttl_s": ttl_s}, now)
            out = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        return self._row_to_dict(out)

    def heartbeat_lease(self, task_id: str, owner: str, ttl_s: int, *,
                        now_ms: int | None = None) -> bool:
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE tasks SET lease_expires_ms=?, updated_at_ms=?"
                " WHERE task_id=? AND lease_owner=? AND state='running'",
                (now + int(ttl_s * 1000), now, task_id, owner))
            return cur.rowcount == 1

    def release_lease(self, task_id: str, owner: str, *,
                      requeue: bool = True,
                      now_ms: int | None = None) -> None:
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None or row["lease_owner"] != owner:
                return
            if requeue and row["state"] == "running":
                conn.execute(
                    "UPDATE tasks SET state='queued', lease_owner=NULL,"
                    " lease_expires_ms=NULL, updated_at_ms=? WHERE task_id=?",
                    (now, task_id))
                self._event(conn, task_id, "lease_released_requeued",
                            {"owner": owner}, now)
            else:
                conn.execute(
                    "UPDATE tasks SET lease_owner=NULL, lease_expires_ms=NULL,"
                    " updated_at_ms=? WHERE task_id=?", (now, task_id))
                self._event(conn, task_id, "lease_released",
                            {"owner": owner}, now)

    def recover_expired_leases(self, *, now_ms: int | None = None
                               ) -> list[str]:
        now = now_ms if now_ms is not None else _now_ms()
        recovered: list[str] = []
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT task_id, lease_owner FROM tasks WHERE state='running'"
                " AND lease_owner IS NOT NULL AND lease_expires_ms < ?",
                (now,)).fetchall()
            for r in rows:
                conn.execute(
                    "UPDATE tasks SET state='queued', lease_owner=NULL,"
                    " lease_expires_ms=NULL, updated_at_ms=? WHERE task_id=?",
                    (now, r["task_id"]))
                self._event(conn, r["task_id"], "lease_expired_recovered",
                            {"previous_owner": r["lease_owner"]}, now)
                recovered.append(r["task_id"])
        return recovered

    # -- 检查点与副作用幂等 -------------------------------------------------
    def write_checkpoint(self, task_id: str, step: str,
                         data: Mapping[str, Any], *,
                         now_ms: int | None = None) -> bool:
        """仅在完整步骤提交后写检查点；同一步同内容幂等，异内容拒绝。"""
        self._require_task_id(task_id)
        if not step or "/" in step or ".." in step:
            raise ProductError("BAD_STEP", f"非法步骤名：{step!r}")
        now = now_ms if now_ms is not None else _now_ms()
        doc = json.dumps(dict(data), ensure_ascii=False, sort_keys=True)
        with self._tx() as conn:
            row = conn.execute(
                "SELECT data_json FROM checkpoints WHERE task_id=? AND step=?",
                (task_id, step)).fetchone()
            if row is not None:
                if row["data_json"] == doc:
                    return False
                raise ProductError("CHECKPOINT_CONFLICT",
                                   f"{task_id}: 步骤 {step} 已完成，禁止改写")
            conn.execute(
                "INSERT INTO checkpoints(task_id, step, data_json, ts_ms)"
                " VALUES(?,?,?,?)", (task_id, step, doc, now))
            conn.execute("UPDATE tasks SET updated_at_ms=? WHERE task_id=?",
                         (now, task_id))
        self.write_task_file(task_id, "state", f"checkpoints/{step}.json",
                             doc + "\n")
        return True

    def checkpoints(self, task_id: str) -> dict[str, dict[str, Any]]:
        self._require_task_id(task_id)
        rows = self._conn.execute(
            "SELECT step, data_json FROM checkpoints WHERE task_id=?"
            " ORDER BY ts_ms, step", (task_id,)).fetchall()
        return {r["step"]: json.loads(r["data_json"]) for r in rows}

    def claim_effect(self, task_id: str, effect_key: str, *,
                     now_ms: int | None = None) -> bool:
        """副作用幂等键：首次 True，已完成过 False（恢复时不重放）。"""
        self._require_task_id(task_id)
        if not effect_key:
            raise ProductError("BAD_EFFECT_KEY", "effect_key 非空")
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO effects(task_id, effect_key, ts_ms)"
                " VALUES(?,?,?)", (task_id, effect_key, now))
            return cur.rowcount == 1

    def effects(self, task_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT effect_key FROM effects WHERE task_id=? ORDER BY ts_ms,"
            " effect_key", (task_id,)).fetchall()
        return [r["effect_key"] for r in rows]

    # -- 字段与写结果 -------------------------------------------------------
    def update_fields(self, task_id: str, **fields: Any) -> None:
        allowed = {"gate1_digest", "gate1_checklist_json",
                   "environment_json", "external_contact_scope_json",
                   "media_scope_json", "budget_json"}
        sets, params = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ProductError("FIELD_NOT_ALLOWED", f"{k} 不可更新")
            sets.append(f"{k}=?")
            params.append(v if isinstance(v, str)
                          else json.dumps(v, ensure_ascii=False, sort_keys=True))
        if not sets:
            return
        sets.append("updated_at_ms=?")
        params.append(_now_ms())
        params.append(task_id)
        with self._tx() as conn:
            conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE task_id=?",
                         tuple(params))

    def bump_version(self, task_id: str) -> int:
        """任务修订/重发版本递增（旧卡版本不得覆盖新版本）。"""
        with self._tx() as conn:
            row = conn.execute("SELECT version FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            v = int(row["version"]) + 1
            conn.execute("UPDATE tasks SET version=?, updated_at_ms=?"
                         " WHERE task_id=?", (v, _now_ms(), task_id))
            return v

    def write_result(self, task_id: str, doc: Mapping[str, Any]) -> Path:
        return self.write_task_file(
            task_id, "result", "result.json",
            json.dumps(dict(doc), ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n")

    def read_result(self, task_id: str) -> "dict[str, Any] | None":
        p = self.task_path(task_id, "result", "result.json")
        if not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))
