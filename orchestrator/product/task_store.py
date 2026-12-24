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

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.product.no_start_proof import VerifiedNoStartProof

STATES = ("awaiting_confirmation", "awaiting_authorization", "queued",
          "running", "verifying", "delivered", "cancelled", "blocked")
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
    "blocked": "阻塞",
}
_ALLOWED = {
    "awaiting_confirmation": {"awaiting_authorization", "cancelled"},
    "awaiting_authorization": {"queued", "cancelled"},
    "queued": {"running", "cancelled", "blocked"},
    "running": {"verifying", "delivered", "queued", "cancelled", "blocked"},
    "verifying": {"delivered", "queued", "cancelled", "blocked"},
    "delivered": set(),
    "cancelled": set(),
    "blocked": set(),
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
CREATE TABLE IF NOT EXISTS global_slot(
  slot_id INTEGER PRIMARY KEY CHECK(slot_id=1),
  task_id TEXT, owner TEXT,
  generation INTEGER NOT NULL DEFAULT 0,
  acquired_ms INTEGER, expires_ms INTEGER,
  heartbeat_ms INTEGER, progress_ms INTEGER
);
CREATE TABLE IF NOT EXISTS side_effects(
  task_id TEXT NOT NULL, effect_key TEXT NOT NULL,
  kind TEXT NOT NULL, state TEXT NOT NULL,
  payload_sha256 TEXT NOT NULL DEFAULT '',
  detail_json TEXT NOT NULL DEFAULT '{}',
  updated_ms INTEGER NOT NULL,
  PRIMARY KEY(task_id, effect_key)
);
CREATE TABLE IF NOT EXISTS delivery_fences(
  task_id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  generation INTEGER NOT NULL DEFAULT 0,
  expires_ms INTEGER NOT NULL,
  updated_ms INTEGER NOT NULL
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
        cols = {r["name"] for r in
                self._conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if "lease_generation" not in cols:
            self._conn.execute(
                "ALTER TABLE tasks ADD COLUMN lease_generation INTEGER"
                " NOT NULL DEFAULT 0")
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

    def verify_write_fence(self, task_id: str, owner: str, generation: int,
                           *, fence_kind: str = "run",
                           now_ms: int | None = None,
                           conn: "sqlite3.Connection | None" = None
                           ) -> dict[str, Any]:
        """W5 写入栅栏（区分 run / delivery 两类代次）。

        - 运行/验证中只接受 run fence（lease_owner/lease_generation + 持槽）；
        - 终结态（delivered/blocked）只接受 delivery_fences 表中的 owner/
          generation/expiry；运行代次 fence 一律不得用于终态写入。
        """
        now = now_ms if now_ms is not None else _now_ms()
        use_conn = conn if conn is not None else self._conn
        row = use_conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        if row is None:
            raise ProductError("TASK_NOT_FOUND", task_id)
        if row["state"] in ("running", "verifying"):
            if fence_kind != "run":
                raise ProductError(
                    "FENCED_OUT",
                    f"{task_id}: 运行态写入只接受 run fence，拒绝 "
                    f"kind={fence_kind}")
            return self.verify_fence(task_id, owner, generation, now_ms=now,
                                     conn=use_conn)
        if row["state"] in ("delivered", "blocked", "cancelled"):
            if fence_kind != "delivery":
                raise ProductError(
                    "FENCED_OUT",
                    f"{task_id}: 终结态写入只接受 delivery fence，运行代次 "
                    "fence 不得用于终态写入")
            df = use_conn.execute(
                "SELECT * FROM delivery_fences WHERE task_id=?",
                (task_id,)).fetchone()
            if df is None or df["owner"] != owner or \
                    int(df["generation"] or 0) != int(generation):
                raise ProductError(
                    "FENCED_OUT",
                    f"{task_id}: delivery fence 代次不符（当前 "
                    f"{None if df is None else (df['owner'], df['generation'])}"
                    f"，本写入 ({owner}, {generation})）")
            if int(df["expires_ms"] or 0) < now:
                raise ProductError("FENCED_OUT",
                                   f"{task_id}: delivery fence 已过期")
            slot = use_conn.execute(
                "SELECT * FROM global_slot WHERE slot_id=1").fetchone()
            if slot is not None and slot["task_id"] == task_id and \
                    slot["owner"] is not None and \
                    (slot["expires_ms"] or 0) > now and \
                    slot["owner"] != owner:
                raise ProductError(
                    "FENCED_OUT",
                    f"{task_id}: 同任务全局执行槽仍被其它持有者占用"
                    f"（slot owner={slot['owner']}）")
            return self._row_to_dict(row)
        raise ProductError("FENCED_OUT",
                           f"{task_id}: 状态 {row['state']} 不允许带栅栏写入")

    def delivery_fence(self, task_id: str) -> "dict[str, Any] | None":
        self._require_task_id(task_id)
        row = self._conn.execute(
            "SELECT * FROM delivery_fences WHERE task_id=?",
            (task_id,)).fetchone()
        if row is None or int(row["expires_ms"] or 0) <= _now_ms():
            return None
        return dict(row)

    def _issue_delivery_fence_in_tx(
            self, conn: sqlite3.Connection, task_id: str, owner: str,
            ttl_s: int, now: int, *, event: bool = True) -> int:
        prev = conn.execute(
            "SELECT * FROM delivery_fences WHERE task_id=?",
            (task_id,)).fetchone()
        if prev is not None and int(prev["expires_ms"] or 0) > now and \
                prev["owner"] != owner:
            raise ProductError(
                "FENCED_OUT",
                f"{task_id}: delivery fence 仍被 {prev['owner']} 持有")
        gen = int(prev["generation"] or 0) + 1 if prev is not None else 1
        exp = now + int(ttl_s * 1000)
        conn.execute(
            "INSERT INTO delivery_fences(task_id, owner, generation,"
            " expires_ms, updated_ms) VALUES(?,?,?,?,?)"
            " ON CONFLICT(task_id) DO UPDATE SET owner=excluded.owner,"
            " generation=excluded.generation, expires_ms=excluded.expires_ms,"
            " updated_ms=excluded.updated_ms",
            (task_id, owner, gen, exp, now))
        if event:
            self._event(conn, task_id, "delivery_fence_acquired",
                        {"owner": owner, "ttl_s": ttl_s,
                         "generation": gen}, now)
        return gen

    def acquire_delivery_fence(self, task_id: str, owner: str, ttl_s: int, *,
                               now_ms: int | None = None
                               ) -> "dict[str, Any] | None":
        """W5 housekeeping：为终结任务签发 fresh delivery generation（持久化表）。"""
        if not owner or ttl_s <= 0:
            raise ProductError("BAD_LEASE", "owner 非空且 ttl_s>0")
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            if row["state"] not in ("delivered", "blocked", "cancelled"):
                return None
            # 同任务仍有活动 run lease（含 hold_slot=True）或全局槽仍被
            # 本任务持有 → housekeeping 必须等待/拒绝，不得并发无 fence 写入。
            if row["lease_owner"] is not None and \
                    (row["lease_expires_ms"] or 0) > now:
                return None
            slot = conn.execute(
                "SELECT * FROM global_slot WHERE slot_id=1").fetchone()
            if slot is not None and slot["task_id"] == task_id and \
                    slot["owner"] is not None and \
                    (slot["expires_ms"] or 0) > now:
                return None
            prev = conn.execute(
                "SELECT * FROM delivery_fences WHERE task_id=?",
                (task_id,)).fetchone()
            if prev is not None and int(prev["expires_ms"] or 0) > now:
                return None
            gen = self._issue_delivery_fence_in_tx(
                conn, task_id, owner, ttl_s, now)
            out = conn.execute(
                "SELECT owner, generation, expires_ms, updated_ms"
                " FROM delivery_fences WHERE task_id=?",
                (task_id,)).fetchone()
        return {"task_id": task_id, "state": row["state"],
                "lease_generation": gen,
                "delivery_fence": dict(out)}

    def release_delivery_fence(self, task_id: str, owner: str,
                               generation: int, *,
                               now_ms: int | None = None) -> bool:
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM delivery_fences WHERE task_id=?",
                (task_id,)).fetchone()
            if row is None or row["owner"] != owner or \
                    int(row["generation"] or 0) != int(generation):
                return False
            # 保留 generation 单调序号，只把租约作废（expires_ms=0）
            conn.execute(
                "UPDATE delivery_fences SET owner='', expires_ms=0,"
                " updated_ms=? WHERE task_id=?", (now, task_id))
            self._event(conn, task_id, "delivery_fence_released",
                        {"owner": owner, "generation": int(generation)}, now)
            return True

    def revoke_delivery_fence(self, task_id: str,
                              conn: "sqlite3.Connection | None" = None) -> None:
        use_conn = conn if conn is not None else self._conn
        use_conn.execute(
            "UPDATE delivery_fences SET owner='', expires_ms=0,"
            " updated_ms=? WHERE task_id=?", (_now_ms(), task_id))

    def write_task_file_fenced(self, task_id: str, owner: str,
                               generation: int, area: str, rel: str,
                               data: "str | bytes", *, mode: int = 0o600,
                               fence_kind: str = "run",
                               now_ms: int | None = None) -> Path:
        """W5：带代次 fencing 的写入（区分 run / delivery）。"""
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            self.verify_write_fence(task_id, owner, generation,
                                    fence_kind=fence_kind, now_ms=now,
                                    conn=conn)
            return self.write_task_file(task_id, area, rel, data, mode=mode)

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
            conn.execute(
                "UPDATE global_slot SET task_id=NULL, owner=NULL,"
                " expires_ms=NULL WHERE task_id=?", (task_id,))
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
                      takeover: bool = False,
                      now_ms: int | None = None) -> "dict[str, Any] | None":
        if not owner or ttl_s <= 0:
            raise ProductError("BAD_LEASE", "owner 非空且 ttl_s>0")
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            if row["paused"] or row["state"] not in (
                    "queued", "running", "verifying"):
                return None
            if row["state"] == "verifying" and not takeover:
                return None
            if row["lease_owner"] is not None and \
                    (row["lease_expires_ms"] or 0) > now and \
                    row["lease_owner"] != owner:
                return None
            if row["state"] == "running" and row["lease_owner"] not in (
                    None, owner) and (row["lease_expires_ms"] or 0) > now:
                return None
            cur_state = row["state"]
            if cur_state not in ("queued", "running", "verifying"):
                return None
            self.revoke_delivery_fence(task_id, conn=conn)
            gen = int(row["lease_generation"] or 0) + 1
            new_state = "verifying" if cur_state == "verifying" else "running"
            conn.execute(
                "UPDATE tasks SET state=?, lease_owner=?,"
                " lease_expires_ms=?, lease_generation=?, updated_at_ms=?"
                " WHERE task_id=?",
                (new_state, owner, now + int(ttl_s * 1000), gen, now,
                 task_id))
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

    # -- 修订重开（1.1 B：同一 task 下 revision-2，保留原结果字节） -----------
    def open_revision(self, task_id: str, *, reason: str,
                      on_open: "Callable[[dict[str, Any]], None] | None" = None,
                      now_ms: int | None = None
                      ) -> dict[str, Any]:
        """将 delivered 任务重开为 queued（Gate1 绑定/版本不变）；原结果先逐字节归档。

        ``on_open`` 在同一 DB 事务提交前调用（用于写入 live state / revision
        sidecar，使 DB 可见 queued 时配套文件已就绪）；回调抛错则整体回滚并
        清理本次新建归档，避免留下半状态。
        """
        self._require_task_id(task_id)
        now = now_ms if now_ms is not None else _now_ms()
        created_arch: "Path | None" = None
        try:
            with self._tx() as conn:
                row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                                   (task_id,)).fetchone()
                if row is None:
                    raise ProductError("TASK_NOT_FOUND", task_id)
                if row["state"] not in ("delivered", "blocked"):
                    raise ProductError(
                        "BAD_STATE",
                        f"仅 delivered/blocked 可重开修订，当前 {row['state']}")
                rp = self.task_path(task_id, "result", "result.json")
                if not rp.is_file():
                    raise ProductError("RESULT_MISSING", task_id)
                raw = rp.read_bytes()
                sha = hashlib.sha256(raw).hexdigest()
                arch_dir = self.task_path(task_id, "result", "revisions")
                arch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                # 多轮修订：依次取首个未占用的 rN_result.json，不覆盖既有归档
                n = 1
                while (arch_dir / f"r{n}_result.json").exists():
                    n += 1
                arch = arch_dir / f"r{n}_result.json"
                arch.write_bytes(raw)
                created_arch = arch
                try:
                    arch.chmod(0o600)
                except OSError:
                    pass
                if hashlib.sha256(arch.read_bytes()).hexdigest() != sha:
                    raise ProductError("ARCHIVE_VERIFY_FAILED", task_id)
                prior_status = row["result_status"]
                prior_state = row["state"]
                self.revoke_delivery_fence(task_id, conn=conn)
                conn.execute(
                    "UPDATE tasks SET state='queued', result_status=NULL,"
                    " paused=0, lease_owner=NULL, lease_expires_ms=NULL,"
                    " updated_at_ms=? WHERE task_id=?", (now, task_id))
                self._event(conn, task_id, "task_revision_opened",
                            {"from": prior_state, "to": "queued",
                             "reason": str(reason),
                             "prior_result_status": prior_status,
                             "prior_result_sha256": sha,
                             "archived_result": str(arch.relative_to(
                                 self.task_dir(task_id)))}, now)
                out = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                                   (task_id,)).fetchone()
                result = {"task": self._row_to_dict(out),
                          "prior_result_status": prior_status,
                          "prior_result_sha256": sha,
                          "archived_result": str(arch)}
                if on_open is not None:
                    on_open(result)
            return result
        except Exception:
            if created_arch is not None:
                try:
                    created_arch.unlink()
                except OSError:
                    pass
            raise

    # -- 全局单活动槽 / 代次 fencing / 三态副作用（1.1 A 批 T1） --------------
    def global_slot(self) -> "dict[str, Any] | None":
        row = self._conn.execute(
            "SELECT * FROM global_slot WHERE slot_id=1").fetchone()
        return dict(row) if row is not None else None

    def acquire_execution_slot(self, task_id: str, owner: str, ttl_s: int, *,
                               takeover: bool = False,
                               now_ms: int | None = None
                               ) -> "dict[str, Any] | None":
        """全局单活动槽 + 每单租约（同一事务）；返回含 generation 的任务行。

        槽被其他存活任务占用 → None；槽过期须调用方先审查原进程/副作用，
        仅以 ``takeover=True`` 显式接管（代次 +1，旧持有者 fencing 失效）。
        """
        if not owner or ttl_s <= 0:
            raise ProductError("BAD_LEASE", "owner 非空且 ttl_s>0")
        now = now_ms if now_ms is not None else _now_ms()
        exp = now + int(ttl_s * 1000)
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            if row["paused"] or row["state"] not in (
                    "queued", "running", "verifying"):
                return None
            if row["state"] == "verifying" and not takeover:
                return None
            if row["lease_owner"] is not None and \
                    (row["lease_expires_ms"] or 0) > now and \
                    row["lease_owner"] != owner:
                return None
            slot = conn.execute(
                "SELECT * FROM global_slot WHERE slot_id=1").fetchone()
            gen_prev = int(slot["generation"]) if slot is not None else 0
            if slot is not None and slot["task_id"] is not None:
                same = (slot["task_id"] == task_id
                        and slot["owner"] == owner)
                live = (slot["expires_ms"] or 0) > now
                if same and live:
                    gen = int(slot["generation"])
                    conn.execute(
                        "UPDATE global_slot SET expires_ms=?, heartbeat_ms=?"
                        " WHERE slot_id=1", (exp, now))
                    conn.execute(
                        "UPDATE tasks SET state='running', lease_owner=?,"
                        " lease_expires_ms=?, updated_at_ms=?"
                        " WHERE task_id=?", (owner, exp, now, task_id))
                    out = conn.execute(
                        "SELECT * FROM tasks WHERE task_id=?",
                        (task_id,)).fetchone()
                    return self._row_to_dict(out)
                if live or not takeover:
                    return None
                gen = gen_prev + 1
                conn.execute(
                    "UPDATE global_slot SET task_id=?, owner=?, generation=?,"
                    " acquired_ms=?, expires_ms=?, heartbeat_ms=?,"
                    " progress_ms=NULL WHERE slot_id=1",
                    (task_id, owner, gen, now, exp, now))
            else:
                gen = gen_prev + 1
                conn.execute(
                    "INSERT INTO global_slot(slot_id, task_id, owner,"
                    " generation, acquired_ms, expires_ms, heartbeat_ms,"
                    " progress_ms) VALUES(1,?,?,?,?,?,?,NULL)"
                    " ON CONFLICT(slot_id) DO UPDATE SET task_id=excluded.task_id,"
                    " owner=excluded.owner, generation=excluded.generation,"
                    " acquired_ms=excluded.acquired_ms,"
                    " expires_ms=excluded.expires_ms,"
                    " heartbeat_ms=excluded.heartbeat_ms, progress_ms=NULL",
                    (task_id, owner, gen, now, exp, now))
            cur_state = row["state"]
            new_state = "verifying" if cur_state == "verifying" else "running"
            self.revoke_delivery_fence(task_id, conn=conn)
            conn.execute(
                "UPDATE tasks SET state=?, lease_owner=?,"
                " lease_expires_ms=?, lease_generation=?, updated_at_ms=?"
                " WHERE task_id=?", (new_state, owner, exp, gen, now, task_id))
            if cur_state != "running":
                self._event(conn, task_id, "lease_acquired",
                            {"owner": owner, "ttl_s": ttl_s,
                             "generation": gen,
                             "takeover": bool(takeover)}, now)
            else:
                self._event(conn, task_id, "lease_renewed",
                            {"owner": owner, "ttl_s": ttl_s,
                             "generation": gen, "takeover": bool(takeover)},
                            now)
            out = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        return self._row_to_dict(out)

    def renew_execution(self, task_id: str, owner: str, generation: int,
                        ttl_s: int, *, now_ms: int | None = None,
                        progress: bool = False) -> bool:
        """心跳（独立于模型输出）：续槽+租约，可选记录真实进度时间。"""
        now = now_ms if now_ms is not None else _now_ms()
        exp = now + int(ttl_s * 1000)
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE global_slot SET expires_ms=?, heartbeat_ms=?,"
                " progress_ms=CASE WHEN ? THEN ? ELSE progress_ms END"
                " WHERE slot_id=1 AND task_id=? AND owner=? AND generation=?",
                (exp, now, 1 if progress else 0, now, task_id, owner,
                 int(generation)))
            if cur.rowcount != 1:
                return False
            cur = conn.execute(
                "UPDATE tasks SET lease_expires_ms=?, updated_at_ms=?"
                " WHERE task_id=? AND lease_owner=? AND lease_generation=?"
                " AND state IN ('running','verifying')",
                (exp, now, task_id, owner, int(generation)))
            return cur.rowcount == 1

    def release_execution(self, task_id: str, owner: str, generation: int, *,
                          requeue: bool = False,
                          now_ms: int | None = None) -> bool:
        """仅释放本任务自己的槽/租约（代次不符不动）。"""
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            slot = conn.execute(
                "SELECT * FROM global_slot WHERE slot_id=1").fetchone()
            released = False
            if slot is not None and slot["task_id"] == task_id and \
                    slot["owner"] == owner and \
                    int(slot["generation"]) == int(generation):
                conn.execute(
                    "UPDATE global_slot SET task_id=NULL, owner=NULL,"
                    " expires_ms=NULL, heartbeat_ms=NULL, progress_ms=NULL"
                    " WHERE slot_id=1")
                released = True
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is not None and row["lease_owner"] == owner and \
                    int(row["lease_generation"] or 0) == int(generation):
                self.revoke_delivery_fence(task_id, conn=conn)
                if requeue and row["state"] in ("running", "verifying"):
                    conn.execute(
                        "UPDATE tasks SET state='queued', lease_owner=NULL,"
                        " lease_expires_ms=NULL, updated_at_ms=?"
                        " WHERE task_id=?", (now, task_id))
                    self._event(conn, task_id, "lease_released_requeued",
                                {"owner": owner,
                                 "generation": int(generation)}, now)
                else:
                    conn.execute(
                        "UPDATE tasks SET lease_owner=NULL,"
                        " lease_expires_ms=NULL, updated_at_ms=?"
                        " WHERE task_id=?", (now, task_id))
                    self._event(conn, task_id, "lease_released",
                                {"owner": owner,
                                 "generation": int(generation)}, now)
            return released

    def reclaim_expired_terminal_slots(self, *, now_ms: int | None = None
                                       ) -> list[dict[str, Any]]:
        """P0：受代次保护地回收终态任务遗留的过期 lease/slot（发布后崩溃）。

        仅当任务为终态（delivered/blocked/cancelled）且其 lease 或 global_slot
        已过期时生效；清槽用 task_id+owner+generation 条件（只清自己持有的），
        并作废该 owner 遗留的 delivery fence，旧持有者随后写入一律 FENCED_OUT。
        """
        now = now_ms if now_ms is not None else _now_ms()
        reclaimed: list[dict[str, Any]] = []
        with self._tx() as conn:
            slot = conn.execute(
                "SELECT * FROM global_slot WHERE slot_id=1").fetchone()
            rows = conn.execute(
                "SELECT * FROM tasks WHERE state IN"
                " ('delivered','blocked','cancelled')").fetchall()
            for row in rows:
                tid = row["task_id"]
                lease_owner = row["lease_owner"]
                lease_exp = row["lease_expires_ms"]
                lease_expired = (
                    lease_owner is not None and lease_exp is not None
                    and int(lease_exp) < now)
                slot_row = (slot if slot is not None
                            and slot["task_id"] == tid else None)
                slot_expired = (
                    slot_row is not None
                    and slot_row["owner"] is not None
                    and slot_row["expires_ms"] is not None
                    and int(slot_row["expires_ms"]) < now)
                if not lease_expired and not slot_expired:
                    continue
                gen_lease = int(row["lease_generation"] or 0)
                if lease_expired:
                    conn.execute(
                        "UPDATE tasks SET lease_owner=NULL,"
                        " lease_expires_ms=NULL, updated_at_ms=?"
                        " WHERE task_id=? AND lease_owner=?"
                        " AND lease_generation=? AND lease_expires_ms < ?",
                        (now, tid, lease_owner, gen_lease, now))
                cleared_slot = False
                if slot_expired and slot_row is not None:
                    cur = conn.execute(
                        "UPDATE global_slot SET task_id=NULL, owner=NULL,"
                        " expires_ms=NULL, heartbeat_ms=NULL, progress_ms=NULL"
                        " WHERE slot_id=1 AND task_id=? AND owner=?"
                        " AND generation=? AND expires_ms < ?",
                        (tid, slot_row["owner"], int(slot_row["generation"]),
                         now))
                    cleared_slot = cur.rowcount == 1
                # 只作废与该过期持有者同 owner 的 delivery fence（保留新持有者）
                fence_owner = (str(lease_owner) if lease_expired else
                               str(slot_row["owner"]) if slot_row is not None
                               else "")
                if fence_owner:
                    conn.execute(
                        "UPDATE delivery_fences SET owner='', expires_ms=0,"
                        " updated_ms=? WHERE task_id=? AND owner=?",
                        (now, tid, fence_owner))
                self._event(conn, tid, "terminal_slot_reclaimed", {
                    "lease_owner": lease_owner,
                    "lease_generation": gen_lease if lease_expired else None,
                    "slot_owner": slot_row["owner"] if slot_row is not None
                    else None,
                    "slot_generation": int(slot_row["generation"])
                    if slot_row is not None else None,
                    "slot_cleared": cleared_slot,
                    "lease_cleared": lease_expired}, now)
                reclaimed.append({
                    "task_id": tid, "lease_owner": lease_owner,
                    "lease_generation": gen_lease if lease_expired else None,
                    "slot_owner": slot_row["owner"] if slot_row is not None
                    else None,
                    "slot_generation": int(slot_row["generation"])
                    if slot_row is not None else None,
                    "slot_cleared": cleared_slot,
                    "lease_cleared": lease_expired})
        return reclaimed

    def expired_holdings(self, *, now_ms: int | None = None
                         ) -> list[dict[str, Any]]:
        """过期租约/槽（含 verifying/通知/待签收阶段），供接管前审查。"""
        now = now_ms if now_ms is not None else _now_ms()
        slot = self.global_slot()
        rows = self._conn.execute(
            "SELECT task_id, state, lease_owner, lease_expires_ms,"
            " lease_generation FROM tasks WHERE state IN"
            " ('queued','running','verifying') AND ("
            " (lease_owner IS NOT NULL AND lease_expires_ms IS NOT NULL"
            "  AND lease_expires_ms < ?)"
            " OR (lease_owner IS NULL AND state IN ('running','verifying')))"
            " ORDER BY updated_at_ms", (now,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if slot is not None and slot.get("task_id") == d["task_id"]:
                d["slot_expired"] = bool(
                    (slot.get("expires_ms") or 0) < now)
                d["slot_generation"] = int(slot.get("generation") or 0)
                d["slot_owner"] = slot.get("owner")
            else:
                d["slot_expired"] = False
                d["slot_generation"] = None
                d["slot_owner"] = None
            out.append(d)
        if slot is not None and slot.get("task_id") and \
                (slot.get("expires_ms") or 0) < now and \
                not any(x["task_id"] == slot["task_id"] for x in out):
            out.append({"task_id": slot["task_id"], "state": None,
                        "lease_owner": None, "lease_expires_ms": None,
                        "lease_generation": None, "slot_expired": True,
                        "slot_generation": int(slot.get("generation") or 0),
                        "slot_owner": slot.get("owner")})
        return out

    def note_progress(self, task_id: str, owner: str, generation: int, *,
                      now_ms: int | None = None) -> bool:
        now = now_ms if now_ms is not None else _now_ms()
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE global_slot SET progress_ms=?, heartbeat_ms=?"
                " WHERE slot_id=1 AND task_id=? AND owner=? AND generation=?",
                (now, now, task_id, owner, int(generation)))
            if cur.rowcount == 1:
                conn.execute("UPDATE tasks SET updated_at_ms=? WHERE task_id=?",
                             (now, task_id))
                return True
            return False

    def verify_fence(self, task_id: str, owner: str, generation: int, *,
                     now_ms: int | None = None,
                     conn: "sqlite3.Connection | None" = None,
                     states: "tuple[str, ...]" = ("running", "verifying")
                     ) -> dict[str, Any]:
        """代次 fencing 校验：旧代次/失槽/过期一律 FENCED_OUT。"""
        now = now_ms if now_ms is not None else _now_ms()
        if conn is None:
            row = self._conn.execute("SELECT * FROM tasks WHERE task_id=?",
                                     (task_id,)).fetchone()
            slot = self._conn.execute(
                "SELECT * FROM global_slot WHERE slot_id=1").fetchone()
        else:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            slot = conn.execute("SELECT * FROM global_slot WHERE slot_id=1"
                                ).fetchone()
        if row is None:
            raise ProductError("TASK_NOT_FOUND", task_id)
        if row["lease_owner"] != owner or \
                int(row["lease_generation"] or 0) != int(generation):
            raise ProductError(
                "FENCED_OUT",
                f"{task_id}: 持有者代次已改变（当前 owner={row['lease_owner']}"
                f" gen={row['lease_generation']}，本进程 {owner} gen={generation}）")
        if row["state"] not in states:
            raise ProductError("FENCED_OUT",
                               f"{task_id}: 状态 {row['state']} 不允许发布")
        if row["lease_expires_ms"] is None or row["lease_expires_ms"] < now:
            raise ProductError("FENCED_OUT", f"{task_id}: 租约已过期")
        if slot is None or slot["task_id"] != task_id or \
                slot["owner"] != owner or \
                int(slot["generation"] or 0) != int(generation) or \
                slot["expires_ms"] is None or slot["expires_ms"] < now:
            raise ProductError("FENCED_OUT",
                               f"{task_id}: 全局活动槽已不属于本代次")
        return self._row_to_dict(row)

    def fenced_write_checkpoint(self, task_id: str, owner: str,
                                generation: int, step: str,
                                data: Mapping[str, Any], *,
                                now_ms: int | None = None) -> bool:
        now = now_ms if now_ms is not None else _now_ms()
        if not step or "/" in step or ".." in step:
            raise ProductError("BAD_STEP", f"非法步骤名：{step!r}")
        doc = json.dumps(dict(data), ensure_ascii=False, sort_keys=True)
        with self._tx() as conn:
            self.verify_fence(task_id, owner, generation, now_ms=now,
                              conn=conn)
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
            self._write_checkpoint_file_locked(task_id, step, doc)
        return True

    def _write_checkpoint_file_locked(self, task_id: str, step: str,
                                      doc: str) -> None:
        self.write_task_file(task_id, "state", f"checkpoints/{step}.json",
                             doc + "\n")

    def deterministic_closeout(self, task_id: str,
                               result_doc: Mapping[str, Any], *,
                               owner: str | None = None,
                               generation: int | None = None,
                               result_status: str = "resource_exhausted",
                               detail: Mapping[str, Any] | None = None,
                               allowed_from: "tuple[str, ...]" = (
                                   "queued", "running", "verifying"),
                               now_ms: int | None = None) -> dict[str, Any]:
        """宿主侧确定性结案（不依赖租约/不经 fenced publish）。

        仅用于预算耗尽等已达帽任务的本地结案：状态落 ``blocked`` 终态、
        ``result_status`` 记如实结果（如 resource_exhausted），释放本任务槽位，
        保留全部既有证据/事件；已有 result.json 一律拒绝覆盖。
        """
        if result_status not in RESULT_STATUSES:
            raise ProductError("BAD_RESULT_STATUS",
                               f"结果状态非法：{result_status!r}")
        now = now_ms if now_ms is not None else _now_ms()
        doc_text = json.dumps(dict(result_doc), ensure_ascii=False,
                              indent=2, sort_keys=True) + "\n"
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
            if row is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            if row["state"] == "delivered":
                raise ProductError("ALREADY_DELIVERED", task_id)
            if row["state"] == "blocked":
                raise ProductError("ALREADY_BLOCKED", task_id)
            if row["state"] not in allowed_from:
                raise ProductError("BAD_TRANSITION",
                                   f"{task_id}: {row['state']} -> blocked 不允许")
            if not owner or generation is None or \
                    row["lease_owner"] != owner or \
                    int(row["lease_generation"] or 0) != int(generation):
                raise ProductError(
                    "FENCED_OUT",
                    f"{task_id}: deterministic_closeout 需要有效的当前 "
                    f"owner/generation（当前 owner={row['lease_owner']} "
                    f"gen={row['lease_generation']}，本调用 {owner}/{generation}）")
            rp = self.task_dir(task_id) / "result" / "result.json"
            if rp.exists():
                raise ProductError("RESULT_EXISTS",
                                   f"{task_id}: 已有 result.json，禁止覆盖")
            self.write_task_file(task_id, "result", "result.json", doc_text)
            conn.execute(
                "UPDATE tasks SET state='blocked', result_status=?,"
                " lease_owner=NULL, lease_expires_ms=NULL, updated_at_ms=?"
                " WHERE task_id=?", (result_status, now, task_id))
            conn.execute(
                "UPDATE global_slot SET task_id=NULL, owner=NULL,"
                " expires_ms=NULL, heartbeat_ms=NULL, progress_ms=NULL"
                " WHERE slot_id=1 AND task_id=? AND owner=? AND generation=?",
                (task_id, owner, int(generation)))
            conn.execute(
                "UPDATE delivery_fences SET owner='', expires_ms=0,"
                " updated_ms=? WHERE task_id=?", (now, task_id))
            self._event(conn, task_id, "task_closeout_blocked",
                        {"from": row["state"], "to": "blocked",
                         "result_status": result_status,
                         "deterministic": True, "fenced": True,
                         "owner": owner, "generation": int(generation),
                         **(dict(detail or {}))}, now)
            out = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        return self._row_to_dict(out)

    def fenced_publish(self, task_id: str, owner: str, generation: int,
                       result_doc: Mapping[str, Any], result_status: str, *,
                       detail: Mapping[str, Any] | None = None,
                       release_slot: bool = True,
                       delivery_ttl_s: int = 60,
                       now_ms: int | None = None) -> dict[str, Any]:
        """在 fenced 事务内写结果并终结（旧代次不得发布结果）。

        ``release_slot=False`` 时保留本代次 lease/slot，供发布后的报告、
        结果卡、签收与 KB 写入继续在代次 fencing 下执行；调用方写完后必须
        ``release_execution`` 显式释放。
        """
        if result_status not in RESULT_STATUSES:
            raise ProductError("BAD_RESULT_STATUS",
                               f"结果状态非法：{result_status!r}")
        now = now_ms if now_ms is not None else _now_ms()
        doc_text = json.dumps(dict(result_doc), ensure_ascii=False,
                              indent=2, sort_keys=True) + "\n"
        with self._tx() as conn:
            row = self.verify_fence(task_id, owner, generation, now_ms=now,
                                    conn=conn, states=("running", "verifying"))
            if row["state"] == "delivered":
                raise ProductError("ALREADY_DELIVERED", task_id)
            self.write_task_file(task_id, "result", "result.json", doc_text)
            if release_slot:
                conn.execute(
                    "UPDATE tasks SET state='delivered', result_status=?,"
                    " lease_owner=NULL, lease_expires_ms=NULL, updated_at_ms=?"
                    " WHERE task_id=?", (result_status, now, task_id))
            else:
                conn.execute(
                    "UPDATE tasks SET state='delivered', result_status=?,"
                    " updated_at_ms=? WHERE task_id=?",
                    (result_status, now, task_id))
                # 终态写入使用独立 delivery fence；run lease 仅保留到释放槽。
                self._issue_delivery_fence_in_tx(
                    conn, task_id, owner, int(delivery_ttl_s), now)
            self._event(conn, task_id, "task_delivered",
                        {"from": row["state"], "result_status": result_status,
                         "generation": int(generation),
                         "slot_held": not bool(release_slot),
                         **(dict(detail or {}))}, now)
            if release_slot:
                conn.execute(
                    "UPDATE global_slot SET task_id=NULL, owner=NULL,"
                    " expires_ms=NULL, heartbeat_ms=NULL, progress_ms=NULL"
                    " WHERE slot_id=1 AND task_id=? AND owner=? AND generation=?",
                    (task_id, owner, int(generation)))
            out = conn.execute("SELECT * FROM tasks WHERE task_id=?",
                               (task_id,)).fetchone()
        return self._row_to_dict(out)

    # -- 三态副作用（已预留 / 已确认 / 结果未知；占位不证明成功） -----------
    @staticmethod
    def effect_key(task_id: str, revision: Any, phase: str,
                   content_digest: str) -> str:
        raw = json.dumps({"task_id": task_id, "revision": revision,
                          "phase": str(phase),
                          "content_digest": str(content_digest)},
                         ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def effect(self, task_id: str, effect_key: str) -> "dict[str, Any] | None":
        self._require_task_id(task_id)
        row = self._conn.execute(
            "SELECT * FROM side_effects WHERE task_id=? AND effect_key=?",
            (task_id, effect_key)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["detail"] = json.loads(d.pop("detail_json") or "{}")
        return d

    def list_effects(self, task_id: str) -> list[dict[str, Any]]:
        self._require_task_id(task_id)
        rows = self._conn.execute(
            "SELECT * FROM side_effects WHERE task_id=? ORDER BY updated_ms,"
            " effect_key", (task_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d.pop("detail_json") or "{}")
            out.append(d)
        return out

    #: W2/W6 统一判定：未决副作用（含启动中 starting）不得结算/重开/重试。
    EFFECT_UNRESOLVED_STATES = ("reserved", "unknown", "starting")

    def unresolved_effects(self, task_id: str) -> list[dict[str, Any]]:
        return [e for e in self.list_effects(task_id)
                if e["state"] in self.EFFECT_UNRESOLVED_STATES]

    def execution_holdings(self, task_id: str, *,
                           now_ms: int | None = None) -> dict[str, Any]:
        """W2/W4/W6 统一状态判定：活动 lease、活动 slot 与未决副作用。"""
        self._require_task_id(task_id)
        now = now_ms if now_ms is not None else _now_ms()
        row = self._conn.execute(
            "SELECT state, lease_owner, lease_expires_ms FROM tasks"
            " WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise ProductError("TASK_NOT_FOUND", task_id)
        slot = self._conn.execute(
            "SELECT * FROM global_slot WHERE slot_id=1").fetchone()
        lease_active = bool(
            row["lease_owner"] is not None
            and (row["lease_expires_ms"] or 0) > now)
        slot_active = bool(
            slot is not None and slot["task_id"] == task_id
            and slot["owner"] is not None
            and (slot["expires_ms"] or 0) > now)
        return {
            "task_id": task_id,
            "state": row["state"],
            "lease_owner": row["lease_owner"],
            "lease_expires_ms": row["lease_expires_ms"],
            "lease_active": lease_active,
            "slot_active": slot_active,
            "unresolved_effects": self.unresolved_effects(task_id),
        }

    def reserve_effect(self, task_id: str, effect_key: str, kind: str, *,
                       payload: Mapping[str, Any] | None = None,
                       now_ms: int | None = None) -> dict[str, Any]:
        """预留副作用。返回 action=proceed|skip|reconcile。

        - 已存在 confirmed → skip（已完成不重放）；
        - 已存在 reserved/unknown → reconcile（先查回执，不自动重试）；
        - 不存在 → 写 reserved 并 proceed。
        """
        self._require_task_id(task_id)
        if not effect_key or not kind:
            raise ProductError("BAD_EFFECT", "effect_key/kind 非空")
        now = now_ms if now_ms is not None else _now_ms()
        payload_sha = hashlib.sha256(
            json.dumps(dict(payload or {}), ensure_ascii=False,
                       sort_keys=True).encode("utf-8")).hexdigest()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT state FROM side_effects WHERE task_id=? AND"
                " effect_key=?", (task_id, effect_key)).fetchone()
            if row is not None:
                state = row["state"]
                if state == "confirmed":
                    return {"action": "skip", "state": state,
                            "effect_key": effect_key}
                return {"action": "reconcile", "state": state,
                        "effect_key": effect_key}
            conn.execute(
                "INSERT INTO side_effects(task_id, effect_key, kind, state,"
                " payload_sha256, detail_json, updated_ms)"
                " VALUES(?,?,?,?,?,?,?)",
                (task_id, effect_key, kind, "reserved", payload_sha,
                 json.dumps(dict(payload or {}), ensure_ascii=False,
                            sort_keys=True), now))
        return {"action": "proceed", "state": "reserved",
                "effect_key": effect_key}

    def begin_effect(self, task_id: str, effect_key: str, *,
                     detail: Mapping[str, Any] | None = None,
                     now_ms: int | None = None) -> dict[str, Any]:
        """W2 CAS：仅把 reserved 副作用原子转为 starting，成功后才允许启动。"""
        self._require_task_id(task_id)
        now = now_ms if now_ms is not None else _now_ms()
        conflict_state: str | None = None
        with self._tx() as conn:
            row = conn.execute(
                "SELECT state FROM side_effects WHERE task_id=? AND"
                " effect_key=?", (task_id, effect_key)).fetchone()
            if row is None:
                raise ProductError("EFFECT_NOT_RESERVED", effect_key)
            cur = str(row["state"])
            if cur != "reserved":
                conflict_state = cur
                self._event(conn, task_id, "effect_transition_rejected", {
                    "effect_key": effect_key, "attempt": "begin",
                    "from_state": cur, "to_state": "starting",
                    "reason": "EFFECT_STATE_CONFLICT"}, now)
            else:
                cur_upd = conn.execute(
                    "UPDATE side_effects SET state='starting', detail_json=?,"
                    " updated_ms=? WHERE task_id=? AND effect_key=?"
                    " AND state='reserved'",
                    (json.dumps(dict(detail or {}), ensure_ascii=False,
                                sort_keys=True), now, task_id, effect_key))
                if cur_upd.rowcount != 1:
                    conflict_state = "changed"
                    self._event(conn, task_id, "effect_transition_rejected", {
                        "effect_key": effect_key, "attempt": "begin",
                        "from_state": cur, "to_state": "starting",
                        "reason": "EFFECT_STATE_CONFLICT"}, now)
                else:
                    self._event(conn, task_id, "effect_starting", {
                        "effect_key": effect_key, "from_state": "reserved",
                        "to_state": "starting"}, now)
        if conflict_state is not None:
            raise ProductError(
                "EFFECT_STATE_CONFLICT",
                f"仅 reserved 可转 starting，当前 {conflict_state}")
        return {"state": "starting", "effect_key": effect_key}

    def confirm_effect(self, task_id: str, effect_key: str, *,
                       detail: Mapping[str, Any] | None = None,
                       now_ms: int | None = None) -> dict[str, Any]:
        self._require_task_id(task_id)
        now = now_ms if now_ms is not None else _now_ms()
        terminal_state: str | None = None
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM side_effects WHERE task_id=? AND effect_key=?",
                (task_id, effect_key)).fetchone()
            if row is None:
                raise ProductError("EFFECT_NOT_RESERVED", effect_key)
            if row["state"] == "confirmed":
                return {"state": "confirmed", "already": True}
            if row["state"] in ("aborted_before_start",):
                terminal_state = str(row["state"])
                self._event(conn, task_id, "effect_transition_rejected", {
                    "effect_key": effect_key, "attempt": "confirm",
                    "from_state": terminal_state, "to_state": "confirmed",
                    "reason": "EFFECT_TERMINAL"}, now)
            else:
                conn.execute(
                    "UPDATE side_effects SET state='confirmed', detail_json=?,"
                    " updated_ms=? WHERE task_id=? AND effect_key=?",
                    (json.dumps(dict(detail or {}), ensure_ascii=False,
                                sort_keys=True), now, task_id, effect_key))
        if terminal_state is not None:
            raise ProductError(
                "EFFECT_TERMINAL",
                f"副作用已是终态 {terminal_state}，拒绝 confirm")
        return {"state": "confirmed", "already": False}

    def confirm_effect_fenced(self, task_id: str, effect_key: str,
                              owner: str, generation: int, *,
                              fence_kind: str = "delivery",
                              detail: Mapping[str, Any] | None = None,
                              now_ms: int | None = None) -> dict[str, Any]:
        """H2：在同一 fencing 事务内校验 generation 并确认副作用。"""
        self._require_task_id(task_id)
        now = now_ms if now_ms is not None else _now_ms()
        terminal_state: str | None = None
        with self._tx() as conn:
            self.verify_write_fence(task_id, owner, generation,
                                    fence_kind=fence_kind, now_ms=now,
                                    conn=conn)
            row = conn.execute(
                "SELECT * FROM side_effects WHERE task_id=? AND effect_key=?",
                (task_id, effect_key)).fetchone()
            if row is None:
                raise ProductError("EFFECT_NOT_RESERVED", effect_key)
            if row["state"] == "confirmed":
                return {"state": "confirmed", "already": True}
            if row["state"] == "aborted_before_start":
                terminal_state = str(row["state"])
                self._event(conn, task_id, "effect_transition_rejected", {
                    "effect_key": effect_key, "attempt": "confirm",
                    "from_state": terminal_state, "to_state": "confirmed",
                    "reason": "EFFECT_TERMINAL"}, now)
            else:
                conn.execute(
                    "UPDATE side_effects SET state='confirmed', detail_json=?,"
                    " updated_ms=? WHERE task_id=? AND effect_key=?",
                    (json.dumps(dict(detail or {}), ensure_ascii=False,
                                sort_keys=True), now, task_id, effect_key))
        if terminal_state is not None:
            raise ProductError(
                "EFFECT_TERMINAL",
                f"副作用已是终态 {terminal_state}，拒绝 confirm")
        return {"state": "confirmed", "already": False}

    def mark_effect_unknown(self, task_id: str, effect_key: str, *,
                            detail: Mapping[str, Any] | None = None,
                            now_ms: int | None = None) -> dict[str, Any]:
        self._require_task_id(task_id)
        now = now_ms if now_ms is not None else _now_ms()
        terminal_state: str | None = None
        with self._tx() as conn:
            row = conn.execute(
                "SELECT state FROM side_effects WHERE task_id=? AND"
                " effect_key=?", (task_id, effect_key)).fetchone()
            if row is None:
                raise ProductError("EFFECT_NOT_RESERVED", effect_key)
            if row["state"] == "confirmed":
                raise ProductError("EFFECT_ALREADY_CONFIRMED", effect_key)
            if row["state"] in ("aborted_before_start",):
                terminal_state = str(row["state"])
                self._event(conn, task_id, "effect_transition_rejected", {
                    "effect_key": effect_key, "attempt": "unknown",
                    "from_state": terminal_state, "to_state": "unknown",
                    "reason": "EFFECT_TERMINAL"}, now)
            else:
                conn.execute(
                    "UPDATE side_effects SET state='unknown', detail_json=?,"
                    " updated_ms=? WHERE task_id=? AND effect_key=?",
                    (json.dumps(dict(detail or {}), ensure_ascii=False,
                                sort_keys=True), now, task_id, effect_key))
        if terminal_state is not None:
            raise ProductError(
                "EFFECT_TERMINAL",
                f"副作用已是终态 {terminal_state}，拒绝 unknown")
        return {"state": "unknown"}

    def _mark_effect_aborted_before_start(
            self, proof: VerifiedNoStartProof, *,
            now_ms: int | None = None) -> dict[str, Any]:
        """低层/internal 结案：仅接受 collector 产出的 VerifiedNoStartProof。

        不提供公开兼容别名；不接受 mapping/裸布尔/伪造 evidence。在 CAS 事务内
        校验 task_id/effect_key/session_id/reserved_ms/revision 与 DB 行绑定。
        """
        if not isinstance(proof, VerifiedNoStartProof):
            raise ProductError(
                "EVIDENCE_INSUFFICIENT",
                "低层结案仅接受 collector 产出的 VerifiedNoStartProof，"
                "不接受 mapping/裸证据（伪造完整 evidence 一律拒绝）")
        task_id = proof.task_id
        effect_key = proof.effect_key
        self._require_task_id(task_id)
        now = now_ms if now_ms is not None else _now_ms()
        bad_state: str | None = None
        binding_mismatch: str | None = None
        detail: dict[str, Any] = {}
        evidence_doc = proof.evidence_doc()
        with self._tx() as conn:
            trow = conn.execute(
                "SELECT version FROM tasks WHERE task_id=?",
                (task_id,)).fetchone()
            if trow is None:
                raise ProductError("TASK_NOT_FOUND", task_id)
            row = conn.execute(
                "SELECT * FROM side_effects WHERE task_id=? AND effect_key=?",
                (task_id, effect_key)).fetchone()
            if row is None:
                raise ProductError("EFFECT_NOT_FOUND", effect_key)
            if row["kind"] != "session_budget":
                raise ProductError(
                    "EFFECT_KIND_INVALID",
                    f"仅 session_budget 可结案，当前 {row['kind']}")
            try:
                detail = json.loads(row["detail_json"] or "{}")
            except ValueError:
                detail = {"raw_detail": row["detail_json"]}
            if not isinstance(detail, dict):
                detail = {"original_detail": detail}
            if row["state"] != "reserved":
                bad_state = str(row["state"])
            else:
                db_session = str(detail.get("session_id") or "")
                if int(trow["version"]) != int(proof.revision):
                    binding_mismatch = "revision"
                elif not db_session or db_session != proof.session_id:
                    binding_mismatch = "session_id"
                elif "revision" in detail and \
                        int(detail.get("revision") or 0) != int(proof.revision):
                    binding_mismatch = "revision_detail"
                elif int(row["updated_ms"]) != int(proof.reserved_ms):
                    binding_mismatch = "reserved_ms"
            if bad_state is not None:
                self._event(conn, task_id, "effect_transition_rejected", {
                    "effect_key": effect_key, "attempt": "abort",
                    "from_state": bad_state,
                    "to_state": "aborted_before_start",
                    "reason": "EFFECT_STATE_INVALID"}, now)
            elif binding_mismatch is not None:
                self._event(conn, task_id, "effect_transition_rejected", {
                    "effect_key": effect_key, "attempt": "abort",
                    "from_state": "reserved",
                    "to_state": "aborted_before_start",
                    "reason": "PROOF_BINDING_MISMATCH",
                    "mismatch": binding_mismatch}, now)
            else:
                detail["closure"] = {
                    "state": "aborted_before_start",
                    "from_state": "reserved",
                    "reason": "no_session_started_evidence",
                    "proof": proof.as_dict(),
                    "evidence": evidence_doc,
                    "closed_ms": now,
                }
                cur_upd = conn.execute(
                    "UPDATE side_effects SET state='aborted_before_start',"
                    " detail_json=?, updated_ms=? WHERE task_id=?"
                    " AND effect_key=? AND state='reserved' AND updated_ms=?",
                    (json.dumps(detail, ensure_ascii=False, sort_keys=True),
                     now, task_id, effect_key, int(proof.reserved_ms)))
                if cur_upd.rowcount != 1:
                    bad_state = "changed"
                    self._event(conn, task_id, "effect_transition_rejected", {
                        "effect_key": effect_key, "attempt": "abort",
                        "from_state": "reserved",
                        "to_state": "aborted_before_start",
                        "reason": "EFFECT_STATE_INVALID"}, now)
                else:
                    self._event(conn, task_id, "effect_aborted_before_start", {
                        "effect_key": effect_key, "kind": row["kind"],
                        "from_state": "reserved",
                        "to_state": "aborted_before_start",
                        "proof": proof.as_dict(),
                        "evidence": evidence_doc}, now)
        if bad_state is not None:
            raise ProductError(
                "EFFECT_STATE_INVALID",
                "仅 reserved 可结案为 aborted_before_start，当前 "
                f"{bad_state}")
        if binding_mismatch is not None:
            raise ProductError(
                "PROOF_BINDING_MISMATCH",
                f"VerifiedNoStartProof 与 DB 行绑定不符：{binding_mismatch}")
        return {"state": "aborted_before_start", "effect_key": effect_key,
                "detail": detail, "proof": proof.as_dict()}
