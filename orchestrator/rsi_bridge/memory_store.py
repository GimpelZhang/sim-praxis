"""ResearchMemory：闭源数据层的 append-only 教训库（JSON + 哈希链）。

- 落 `$SIMPRAXIS_S0_CLOSED_ROOT/research_memory/`（0700），**永不进公开仓**；
- 每条教训绑定证据引用与反例（M5：教训必须绑证据与反例）；
- append-only：覆写既有 id 直接拒绝；`journal.jsonl` 每行带 `prev_sha256`
  形成哈希链，读取时整链校验（改一字节即 fail）。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common.fsutil import atomic_write_text, ensure_private_dir
from orchestrator.hk.sparse_memory import closed_root

__all__ = ["ResearchMemoryError", "ResearchMemory", "default_memory_root"]


class ResearchMemoryError(RuntimeError):
    """写入违规（重复 id、链损坏、缺证据/反例）。"""


def default_memory_root() -> Path:
    return closed_root() / "research_memory"


def _canonical(document: Mapping[str, Any]) -> bytes:
    return json.dumps(document, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


class ResearchMemory:
    """append-only 教训库；每个研究战役一个 journal。"""

    def __init__(self, root: Path | None = None, *, journal: str = "research_memory"):
        self.root = Path(root) if root is not None else default_memory_root()
        self.path = self.root / f"{journal}.jsonl"
        self.entries: list[dict] = []
        if self.path.is_file():
            self._load()
        elif self._head_path().is_file():
            # 锚在而 journal 没了：整表被删（比尾部截断更彻底）。
            raise ResearchMemoryError(f"尾部锚存在但 journal 缺失：{self.path}")

    def _head_path(self) -> Path:
        """链头锚侧车：``{count, head_sha256}``（L4-03）。"""
        return self.path.with_name(self.path.name + ".head.json")

    def _write_head(self) -> None:
        head = self.entries[-1]["sha256"] if self.entries else ""
        atomic_write_text(
            self._head_path(),
            json.dumps({"count": len(self.entries), "head_sha256": head},
                       sort_keys=True) + "\n", mode=0o600)

    def _read_head_doc(self) -> "dict[str, Any] | None":
        anchor = self._head_path()
        if not anchor.is_file():
            return None
        try:
            doc = json.loads(anchor.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ResearchMemoryError(f"{anchor} 无法解析：{exc}") from None
        if not isinstance(doc, dict):
            raise ResearchMemoryError(f"{anchor} 顶层不是对象")
        if isinstance(doc.get("count"), bool) \
                or not isinstance(doc.get("count"), int) \
                or not isinstance(doc.get("head_sha256"), str):
            raise ResearchMemoryError(f"{anchor} count/head 类型非法")
        return doc

    def _try_repair_head(self) -> None:
        try:
            self._write_head()
        except OSError:
            pass  # 并发/IO 竞争：下次读取或 append 收敛，不阻断读取

    def _verify_head(self, doc: "dict[str, Any] | None") -> None:
        """head 是**下界**：已提交前缀自洽，未提交尾就地补写（L4-03 返工）。

        写侧顺序 journal→fsync→head；两步间被 kill -9 留下
        ``head.count < len(entries)`` 的合法短头。把它当截断会让库永久不可读；
        改为按真实链头补写。只有 ``head.count > len(entries)``（真截断）或已提交
        前缀链头不符才拒绝。无锚旧 journal 放行（下次 append 补写）。
        """
        if doc is None:
            return
        count = int(doc.get("count", -1))
        head = str(doc.get("head_sha256") or "")
        n = len(self.entries)
        if count < 0 or count > n:
            raise ResearchMemoryError(
                f"{self.path} 已提交头 count={count} > 实有 {n} 行：尾部被截断")
        if count > 0:
            if str(self.entries[count - 1].get("sha256")) != head:
                raise ResearchMemoryError(
                    f"{self.path} 已提交前 {count} 行链头不符：被改写过")
        elif head != "":
            raise ResearchMemoryError(f"{self.path} 空账但锚头非空")
        if count < n:
            self._try_repair_head()

    def _load(self) -> None:
        head_doc = self._read_head_doc()
        prev = ""
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get("prev_sha256") != prev:
                raise ResearchMemoryError(f"{self.path}:{number} 哈希链断裂")
            body = dict(entry)
            body.pop("sha256", None)
            if hashlib.sha256(_canonical(body)).hexdigest() != entry.get("sha256"):
                raise ResearchMemoryError(f"{self.path}:{number} 行哈希不符（被改写过）")
            prev = entry["sha256"]
            self.entries.append(entry)
        # 链校验能发现改行/中间删行，但**删掉尾部 N 行**得到的是更短的合法链；
        # 必须用外部锚 {count, head} 交叉核对才可发现（L4-03）。
        self._verify_head(head_doc)

    def append(self, *, lesson_id: str, lesson: str, evidence: list[str],
               counterexample: str) -> dict:
        if any(entry.get("lesson_id") == lesson_id for entry in self.entries):
            raise ResearchMemoryError(f"lesson_id {lesson_id!r} 已存在：append-only，禁覆写")
        if not evidence:
            raise ResearchMemoryError("教训必须绑证据（evidence 非空）")
        if not counterexample.strip():
            raise ResearchMemoryError("教训必须绑反例（counterexample 非空）")
        body = {
            "schema": "simpraxis.s0.research_memory.v1",
            "lesson_id": lesson_id,
            "lesson": lesson,
            "evidence": list(evidence),
            "counterexample": counterexample,
            "prev_sha256": self.entries[-1]["sha256"] if self.entries else "",
        }
        entry = dict(body, sha256=hashlib.sha256(_canonical(body)).hexdigest())
        ensure_private_dir(self.root, mode=0o700)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
            # L4-03：append 后必须 flush+fsync，否则崩溃可能留下"看似成功"
            # 但未落盘的行，而内存里的 entries 已把它当成链头。
            stream.flush()
            os.fsync(stream.fileno())
        self.entries.append(entry)
        # 先落 journal 行再落锚：锚永远指向已 fsync 的最后一行的 sha。
        self._write_head()
        return entry

    def rewrite_forbidden(self, lesson_id: str, lesson: str) -> None:
        """显式覆写入口：永远拒绝（占位 API 让负控有稳定触面）。"""
        raise ResearchMemoryError(f"ResearchMemory 只允许 append；拒绝覆写 {lesson_id!r}")

    def export(self, target: Path) -> Path:
        """整库快照（供 ProductBundle）；内容与 journal 逐行相等。"""
        ensure_private_dir(Path(target).parent, mode=0o700)
        text = "".join(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
                       for entry in self.entries)
        atomic_write_text(Path(target), text, mode=0o600)
        return Path(target)
