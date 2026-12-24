"""RSI-S1 headless 会话账（S0 残尾③；``rsi.session_ledger/v1``）。

背景：S0 的 headless ``claude -p`` 会话消耗不在网关 ledger（供应商面外耗），
只以「价格 UNKNOWN 单列登记」留痕。S1 起每个触点会话起止各写一行，形成
append-only + 哈希链的会话账；结案报表**双面并列**：

* **网关面**（受账实呼）：``QuotaLedger`` 的 call 行（本模块只读计数，不改账）；
* **会话面**（外部消耗）：本账的 session_start 行数与 transcript usage 转录。

两面分列不混算（计划 S1-1 第 3 条 / AC-18）；usage 缺省记 ``UNKNOWN``，**不补零**。

纪律：
- append-only：只追加（``O_APPEND``），覆写/截断入口不存在；
- 哈希链：每行 ``prev_sha256`` = 上一行规范化字节的 sha256；首行 0*64；
- 半行拒：文件不以 ``\\n`` 结尾（崩溃半行）→ 读取即 ``HALF_LINE``；
- 链头锚：每次 append 后原子写 ``<ledger>.head.json`` 的 ``{count, head_sha256}``；
  读取时核对——哈希链本身发现不了"删掉尾部 N 行"的合法短链（L4-03）；
- 并发：append 在 ``flock`` 临界区内按盘上现状重算 seq/prev 并 fsync，双进程
  不会分叉同 seq/prev；
- 会话帽：``hard_cap_sessions``（计划 §6 会话面 20）；超帽即 ``SESSION_CAP``。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping, Sequence

from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.fsutil import atomic_write_text, ensure_private_dir

__all__ = ["SESSION_SCHEMA", "DEFAULT_SESSION_CAP", "SessionLedgerError",
           "SessionLedger"]

SESSION_SCHEMA = "simpraxis.rsi_s1.session_ledger.v1"
DEFAULT_SESSION_CAP = 20
ZERO_HASH = "0" * 64


class SessionLedgerError(RuntimeError):
    """会话账结构/纪律违规（带机器码）。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _canonical(row: Mapping[str, Any]) -> bytes:
    return json.dumps(row, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _row_hash(row: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical(row)).hexdigest()


class SessionLedger:
    """append-only 会话账；每次 start/finish 追加一行并维护哈希链。"""

    def __init__(self, path: Path | str, *,
                 hard_cap_sessions: int = DEFAULT_SESSION_CAP,
                 read_only: bool = False):
        self.path = Path(path)
        self.read_only = bool(read_only)
        if not self.read_only:
            ensure_private_dir(self.path.parent, mode=0o700)
        if isinstance(hard_cap_sessions, bool) or hard_cap_sessions <= 0:
            raise SessionLedgerError("CAP_INVALID", f"{hard_cap_sessions!r}")
        self.hard_cap_sessions = int(hard_cap_sessions)
        self._rows = self._read_verified()

    # -- 链头锚与并发锁 --------------------------------------------------
    def _head_path(self) -> Path:
        """链头锚侧车：``{count, head_sha256}``（L4-03）。"""
        return self.path.with_name(self.path.name + ".head.json")

    def _lock_path(self) -> Path:
        return self.path.with_name(self.path.name + ".lock")

    def _write_head(self) -> None:
        head = _row_hash(self._rows[-1]) if self._rows else ZERO_HASH
        atomic_write_text(
            self._head_path(),
            json.dumps({"count": len(self._rows), "head_sha256": head},
                       sort_keys=True) + "\n", mode=0o600)

    def _read_head_doc(self) -> "dict[str, Any] | None":
        anchor = self._head_path()
        if not anchor.is_file():
            if self.read_only:
                raise SessionLedgerError(
                    "HEAD_MISSING", f"只读取证缺链头锚：{anchor}")
            return None  # 旧账无锚：放行，下一次 append 补写
        try:
            doc = json.loads(anchor.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise SessionLedgerError(
                "HEAD_INVALID", f"{anchor} 无法解析：{exc}") from None
        if not isinstance(doc, dict):
            raise SessionLedgerError("HEAD_INVALID", f"{anchor} 顶层不是对象")
        if isinstance(doc.get("count"), bool) \
                or not isinstance(doc.get("count"), int) \
                or not isinstance(doc.get("head_sha256"), str):
            raise SessionLedgerError("HEAD_INVALID", f"{anchor} count/head 类型非法")
        return doc

    def _verify_head(self, rows: list[dict[str, Any]],
                     doc: "dict[str, Any] | None") -> None:
        """head 是**下界**：已提交前缀必须自洽，未提交尾就地补写（L4-03 返工）。

        写侧顺序是 journal→fsync→head；两步之间被 kill -9 会留下
        ``head.count < len(rows)`` 的合法短头。把它当截断会令账本永久不可读且
        无修复路径——这类"未提交尾"应视为 journal 领先 head，按真实链头补写。
        只有 ``head.count > len(rows)``（journal 比已提交头短，真截断）或已提交
        前缀的链头不符时才拒绝。
        """
        if doc is None:
            return
        count = int(doc.get("count", -1))
        head = str(doc.get("head_sha256") or "")
        n = len(rows)
        if count < 0 or count > n:
            raise SessionLedgerError(
                "TAIL_TRUNCATED",
                f"{self.path} 已提交头 count={count} > 实有 {n} 行：尾部被截断")
        if count > 0:
            if _row_hash(rows[count - 1]) != head:
                raise SessionLedgerError(
                    "TAIL_TRUNCATED",
                    f"{self.path} 已提交前 {count} 行链头不符：被改写过")
        elif head not in ("", ZERO_HASH):
            raise SessionLedgerError(
                "TAIL_TRUNCATED", f"{self.path} 空账但锚头非零")
        if count < n:
            if self.read_only:
                raise SessionLedgerError(
                    "UNTRUSTED_BASELINE",
                    f"{self.path} 链头 count={count} 落后 journal {n} 行；"
                    "只读取证不修补，基线不可信")
            # 未提交尾：把 head 推进到真实链头（并发持锁/竞争时静默跳过，
            # 由持锁者或下一次读取收敛）。
            self._try_repair_head(rows)

    def _try_repair_head(self, rows: list[dict[str, Any]]) -> None:
        n = len(rows)
        doc = {"count": n,
               "head_sha256": _row_hash(rows[-1]) if rows else ZERO_HASH}
        fd = None
        try:
            fd = os.open(self._lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if fd is not None:
                os.close(fd)
            return  # 锁竞争（含 _append 自身已持锁）：交给持锁者/下次读取
        try:
            atomic_write_text(self._head_path(),
                              json.dumps(doc, sort_keys=True) + "\n",
                              mode=0o600)
        except OSError:
            pass
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @contextmanager
    def _exclusive(self):
        """跨进程互斥：两个进程同时 append 不得产出同 seq/prev 的分叉行。"""
        ensure_private_dir(self.path.parent, mode=0o700)
        fd = os.open(self._lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    # -- 读/验链 ---------------------------------------------------------
    def _read_verified(self) -> list[dict[str, Any]]:
        # 先读 head 再读 journal：并发 append 只会让 journal 领先 head（未提交
        # 尾），不会制造"head 领先 journal"的假截断。
        head_doc = self._read_head_doc()
        if not self.path.exists():
            if self.read_only:
                raise SessionLedgerError(
                    "LEDGER_MISSING", f"只读取证缺会话账：{self.path}")
            if head_doc is not None and int(head_doc.get("count", 0)) > 0:
                raise SessionLedgerError(
                    "TAIL_TRUNCATED", f"尾部锚存在但账本缺失：{self.path}")
            return []
        raw = self.path.read_bytes()
        if raw and not raw.endswith(b"\n"):
            raise SessionLedgerError("HALF_LINE",
                                     f"{self.path} 末行不完整（崩溃半行），拒绝读取")
        rows: list[dict[str, Any]] = []
        prev = ZERO_HASH
        for lineno, line in enumerate(raw.decode("utf-8").splitlines(), start=1):
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise SessionLedgerError(
                    "MALFORMED_ROW", f"第 {lineno} 行：{exc}") from None
            if not isinstance(row, dict):
                raise SessionLedgerError("MALFORMED_ROW",
                                         f"第 {lineno} 行不是对象")
            if row.get("schema") != SESSION_SCHEMA:
                raise SessionLedgerError("SCHEMA_MISMATCH", f"第 {lineno} 行")
            if row.get("prev_sha256") != prev:
                raise SessionLedgerError(
                    "CHAIN_BROKEN", f"第 {lineno} 行 prev 不等于链头")
            if int(row.get("seq", -1)) != len(rows) + 1:
                raise SessionLedgerError("SEQ_BROKEN", f"第 {lineno} 行 seq")
            prev = _row_hash(row)
            rows.append(row)
        # 链自身只能发现改行/中间删行/重排；**删除尾部 N 行**仍是合法短链，
        # 必须靠外部锚 {count, head} 才能发现（L4-03）。
        self._verify_head(rows, head_doc)
        return rows

    # -- 写 --------------------------------------------------------------
    def _append(self, row: Mapping[str, Any]) -> dict[str, Any]:
        if self.read_only:
            raise SessionLedgerError("READ_ONLY", "只读取证账本禁止写入")
        # 整个临界区持排他锁，并在锁内以**盘上现状**重算 seq/prev：否则两进程
        # 各自从内存续链会产出同 seq/prev 的分叉行（L4-03）。
        with self._exclusive():
            self._rows = self._read_verified()
            prev = _row_hash(self._rows[-1]) if self._rows else ZERO_HASH
            full = {"schema": SESSION_SCHEMA, "schema_version": 1,
                    "seq": len(self._rows) + 1,
                    **{k: v for k, v in row.items() if k != "seq"},
                    "prev_sha256": prev, "ts_iso": utc_now_iso_z()}
            payload = _canonical(full)
            new_file = not self.path.exists() or self.path.stat().st_size == 0
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                blob = payload + b"\n"
                while blob:  # 评审 LOW：短写循环，避免半行落盘
                    written = os.write(fd, blob)
                    blob = blob[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            if new_file:
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
            self._rows.append(full)
            self._write_head()
        return full

    # -- 对外 API --------------------------------------------------------
    _RESERVED_ROW_KEYS = ("schema", "schema_version", "seq", "kind",
                          "session_id", "prev_sha256", "ts_iso",
                          "usage", "exit_status", "elapsed_s")

    @classmethod
    def _meta_fields(cls, meta: "Mapping[str, Any] | None"
                     ) -> dict[str, Any]:
        if meta is None:
            return {}
        if not isinstance(meta, Mapping):
            raise SessionLedgerError("BAD_META", "meta 必须为对象")
        out: dict[str, Any] = {}
        for k, v in meta.items():
            if not isinstance(k, str) or not k or k in cls._RESERVED_ROW_KEYS:
                raise SessionLedgerError("BAD_META", f"保留/非法键：{k!r}")
            out[k] = v
        return out

    def start(self, *, session_id: str, model: str, task: str,
              touchpoint: str = "",
              meta: "Mapping[str, Any] | None" = None) -> dict[str, Any]:
        if not session_id or not model:
            raise SessionLedgerError("FIELD_EMPTY",
                                     "session_id/model 不能为空")
        if any(r.get("kind") == "session_start"
               and r.get("session_id") == session_id for r in self._rows):
            raise SessionLedgerError("DUPLICATE_START",
                                     f"session {session_id} 已登记开始（重复起点）")
        started = len(self.started())
        if started >= self.hard_cap_sessions:
            raise SessionLedgerError(
                "SESSION_CAP", f"会话数 {started} >= 硬帽 {self.hard_cap_sessions}")
        return self._append({"kind": "session_start", "session_id": session_id,
                             "model": model, "task": task,
                             "touchpoint": touchpoint,
                             **self._meta_fields(meta)})

    def finish(self, *, session_id: str, usage: "Mapping[str, Any] | None",
               exit_status: str, elapsed_s: "float | None" = None,
               meta: "Mapping[str, Any] | None" = None) -> dict[str, Any]:
        started = [r for r in self._rows
                   if r.get("kind") == "session_start"
                   and r.get("session_id") == session_id]
        if not started:
            raise SessionLedgerError("UNKNOWN_SESSION",
                                     f"session {session_id} 无开始行")
        if any(r.get("kind") == "session_end"
               and r.get("session_id") == session_id for r in self._rows):
            raise SessionLedgerError("DUPLICATE_END",
                                     f"session {session_id} 已结束（拒绝二次结账）")
        if usage is None or not isinstance(usage, Mapping):
            usage_doc: dict[str, Any] = {"status": "UNKNOWN"}
        else:
            usage_doc = dict(usage)
            usage_doc.setdefault("status", "REPORTED")
        extra: dict[str, Any] = {}
        if elapsed_s is not None:
            if isinstance(elapsed_s, bool) or \
                    not isinstance(elapsed_s, (int, float)) or \
                    float(elapsed_s) < 0:
                raise SessionLedgerError("BAD_ELAPSED",
                                         f"elapsed_s 非法：{elapsed_s!r}")
            extra["elapsed_s"] = round(float(elapsed_s), 3)
        return self._append({"kind": "session_end", "session_id": session_id,
                             "usage": usage_doc,
                             "exit_status": str(exit_status),
                             **extra, **self._meta_fields(meta)})

    # -- 汇总 ------------------------------------------------------------
    def read(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._rows]

    def started(self) -> list[dict[str, Any]]:
        return [r for r in self._rows if r.get("kind") == "session_start"]

    def finished(self) -> list[dict[str, Any]]:
        return [r for r in self._rows if r.get("kind") == "session_end"]

    def summary(self, gateway_rows: "Sequence[Mapping[str, Any]] | None" = None
                ) -> dict[str, Any]:
        """双面口径：网关面与会话面**分列**（不求和、不互推）。

        ``gateway_rows`` 传 ``QuotaLedger`` 的 call 行（event=="call" 过滤由调用方
        负责或此处按需过滤）；不传则网关面记 ``None``（未知 ≠ 0）。
        """
        starts = self.started()
        ends = self.finished()
        open_ids = sorted({r["session_id"] for r in starts}
                          - {r["session_id"] for r in ends})
        reported: list[Mapping[str, Any]] = []
        unknown = 0
        for row in ends:
            usage = row.get("usage") or {}
            if usage.get("status") == "UNKNOWN":
                unknown += 1
            else:
                reported.append(usage)
        totals: dict[str, Any] = {}
        for key in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                    "cache_creation_input_tokens"):
            values = [u.get(key) for u in reported if isinstance(u.get(key), int)]
            totals[key] = sum(values) if values else None
        gateway_face: dict[str, Any] = {"calls": None}
        if gateway_rows is not None:
            calls = [r for r in gateway_rows if r.get("event", "call") == "call"]
            gateway_face = {"calls": len(calls),
                            "models": sorted({str(r.get("model")) for r in calls
                                              if r.get("model")})}
        return {
            "schema": f"{SESSION_SCHEMA}.summary",
            "generated_at_utc": utc_now_iso_z(),
            "session_face": {
                "sessions_started": len(starts),
                "sessions_finished": len(ends),
                "open_sessions": open_ids,
                "hard_cap_sessions": self.hard_cap_sessions,
                "usage_reported": len(reported),
                "usage_unknown": unknown,
                "usage_totals": totals,
                "price": "UNKNOWN",
            },
            "gateway_face": gateway_face,
            "note": ("两面分列：网关面 = 入 ledger 的实呼；会话面 = headless 外部消耗。"
                     "任何相加口径都是错的（S0 gaps 教训）。"),
        }
