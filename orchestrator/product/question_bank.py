"""题库解析与接单解析（T2.1，AC06）。

- 题库根显式配置；样例（`inputs/tracks/*`）只在显式 ``bank_mode=sample`` 使用，
  与私有题库不混用（混用由 :class:`ProductConfig.validate` 拒绝）。
- 解析产出三件：**文件摘要（sha256）、题号、题面快照**；缺号/重号/冲突显式报错。
- 接单（自然语言/题号/自由文本）歧义一次问清；Track 1 只有工具链名而没有
  功能目标时先澄清，不猜。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError

_ITEM_RE = re.compile(r"^(\d+)\.\s*(.*)$")
_TITLE_RE = re.compile(r"^(.+?)[:：]?\s*$")


@dataclass(frozen=True)
class BankQuestion:
    number: int
    title: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"number": self.number, "title": self.title,
                "text": self.text}


@dataclass
class ParsedBank:
    track: int
    path: str
    sha256: str
    version: str
    questions: "list[BankQuestion]"
    missing_numbers: "list[int]" = field(default_factory=list)
    header: str = ""

    def get(self, number: int) -> BankQuestion:
        for q in self.questions:
            if q.number == number:
                return q
        raise ProductError(
            "MISSING_QUESTION",
            f"track_{self.track} 题库缺号 {number}（缺号表：{self.missing_numbers}；"
            f"bank sha256={self.sha256}）")

    def to_dict(self) -> dict[str, Any]:
        return {
            "track": self.track, "path": self.path, "sha256": self.sha256,
            "version": self.version, "header": self.header,
            "missing_numbers": list(self.missing_numbers),
            "questions": [q.to_dict() for q in self.questions],
        }


def sha256_file(path: "str | Path") -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_bank(path: "str | Path", track: int) -> ParsedBank:
    """解析题库文件；缺号登记、重号/空库 fail-closed。"""
    p = Path(path)
    if not p.is_file():
        raise ProductError("BANK_MISSING", f"题库文件不在场：{p}")
    raw = p.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8", errors="strict")
    lines = text.splitlines()
    header = lines[0].strip() if lines else ""
    items: list[tuple[int, list[str]]] = []
    for line in lines[1:]:
        m = _ITEM_RE.match(line.strip())
        if m:
            items.append((int(m.group(1)), [m.group(2).strip()]))
        elif items and line.strip():
            items[-1][1].append(line.strip())
    if not items:
        raise ProductError("EMPTY_BANK", f"题库无题项：{p}")
    numbers = [n for n, _ in items]
    dups = sorted({n for n in numbers if numbers.count(n) > 1})
    if dups:
        raise ProductError("DUPLICATE_QUESTION",
                           f"track_{track} 题库题号重复：{dups}（{p}）")
    questions: list[BankQuestion] = []
    for num, body in items:
        full = "\n".join(x for x in body if x).strip()
        if track == 1:
            first = full.splitlines()[0] if full else ""
            m = _TITLE_RE.match(first)
            title = (m.group(1).strip() if m else first.strip())
            text = full
        else:
            title = full[:28] + ("…" if len(full) > 28 else "")
            text = full
        questions.append(BankQuestion(number=num, title=title, text=text))
    max_n = max(numbers)
    missing = [n for n in range(1, max_n + 1) if n not in set(numbers)]
    return ParsedBank(track=track, path=str(p), sha256=digest,
                      version=digest[:12], questions=questions,
                      missing_numbers=missing, header=header)


@dataclass
class RequestDecision:
    status: str                       # ok | needs_clarification
    clarifications: "list[str]" = field(default_factory=list)
    track: "int | None" = None
    question_no: "int | None" = None
    toolchain: "str | None" = None
    title: str = ""
    statement: str = ""
    bank_path: str = ""
    bank_sha256: str = ""
    bank_version: str = ""
    question_snapshot: "dict[str, Any] | None" = None
    raw_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "clarifications": list(self.clarifications),
            "track": self.track,
            "question_no": self.question_no,
            "toolchain": self.toolchain,
            "title": self.title,
            "statement": self.statement,
            "bank_path": self.bank_path,
            "bank_sha256": self.bank_sha256,
            "bank_version": self.bank_version,
            "question_snapshot": self.question_snapshot,
        }


_GENERIC_GOAL_WORDS = (
    "使用纸浅", "用纸浅", "纸浅", "帮我", "帮忙", "请", "帮我做", "做一个",
    "做", "跑", "运行", "仿真", "工具链", "闭环", "demo", "演示", "验证",
    "一下", "一个", "的", "在", "用", "我", "要", "想", "给",
)


def _has_goal(rest: str) -> bool:
    s = rest
    for w in sorted(_GENERIC_GOAL_WORDS, key=len, reverse=True):
        s = s.replace(w, "")
    s = re.sub(r"[\s，。,.！!？?、:：;；\-_/（）()\[\]\"'“”]+", "", s)
    return len(s) >= 2


def parse_request(text: str, config: ProductConfig) -> RequestDecision:
    """接单解析；歧义返回 ``needs_clarification``（一次问清），不猜。"""
    if not isinstance(text, str) or not text.strip():
        raise ProductError("EMPTY_REQUEST", "交办内容为空")
    raw = text.strip()
    low = raw.lower()

    m1 = re.search(r"track[ _-]?1\b", low)
    m2 = re.search(r"track[ _-]?2\b", low)
    has_qmark = ("？" in raw or "?" in raw)
    if m1 and m2:
        return RequestDecision(
            status="needs_clarification", raw_text=raw,
            clarifications=["同时出现 track_1 与 track_2 标记，请明确本次是哪一个轨道。"])
    if m2:
        track = 2
    elif m1:
        track = 1
    elif raw.startswith("用纸浅回答") or raw.startswith("纸浅回答") \
            or "回答：" in raw or "回答:" in raw:
        track = 2
    elif raw.startswith("使用纸浅") or raw.startswith("用纸浅") \
            or "帮我做" in raw or "工具链" in raw:
        track = 1
    elif has_qmark or "如何" in raw or "为什么" in raw:
        track = 2
    else:
        # 无触发词时：若原话明确点题 track_1 题库中的工具链名，按 track_1 解析
        # （仍要求携带可验证功能目标；仅工具链名仍一次问清，不猜）。
        try:
            b1 = parse_bank(config.bank_path(1), 1)
        except ProductError:
            b1 = None
        if b1 is not None:
            low_raw = raw.lower()
            hit = [q for q in b1.questions if q.title.lower() in low_raw]
            if hit:
                return _parse_track1(raw, b1)
        return RequestDecision(
            status="needs_clarification", raw_text=raw,
            clarifications=["请说明轨道：track_1（工具链闭环仿真任务，需工具链名+功能目标）"
                           "或 track_2（研究问题，可给题号或题面）。"])

    bank_path = config.bank_path(track)
    bank = parse_bank(bank_path, track)
    if track == 1:
        return _parse_track1(raw, bank)
    return _parse_track2(raw, bank)


def _parse_track2(raw: str, bank: ParsedBank) -> RequestDecision:
    candidates: "list[int]" = []
    for pat in (r"\bQ(\d{1,3})\b", r"第\s*(\d{1,3})\s*题",
                r"题号\s*[:：#]?\s*(\d{1,3})",
                r"track[ _-]?2\s*(?:题号|题)?\s*[:：#]?\s*(\d{1,3})\b"):
        for m in re.finditer(pat, raw, flags=re.IGNORECASE):
            num = int(m.group(1))
            if 1 <= num <= 999:
                candidates.append(num)
    # “题号 1 和 2”/“第 1、2 题” 这类并列多题号都要抓到 → 判歧义
    m_first = re.search(r"(?:题号|第)\s*[:：#]?\s*(\d{1,3})", raw)
    if m_first:
        tail = raw[m_first.end():]
        for m in re.finditer(r"(?:和|、|,|，|/|及)\s*(?:Q)?(\d{1,3})\b",
                             tail, flags=re.IGNORECASE):
            num = int(m.group(1))
            if 1 <= num <= 999:
                candidates.append(num)
    uniq = sorted(set(candidates))
    if len(uniq) > 1:
        return RequestDecision(
            status="needs_clarification", raw_text=raw, track=2,
            clarifications=[f"同时匹配到多个题号 {uniq}，请确认一个题号。"])
    if uniq:
        q = bank.get(uniq[0])
        return RequestDecision(
            status="ok", track=2, question_no=q.number, title=q.title,
            statement=q.text, bank_path=bank.path,
            bank_sha256=bank.sha256, bank_version=bank.version,
            question_snapshot=q.to_dict(), raw_text=raw)
    # 自由文本（无题号）
    body = raw
    for prefix in ("用纸浅回答", "纸浅回答", "请回答", "回答：", "回答:",
                   "track_2", "track 2", "track_2:", "track_2："):
        if body.lower().startswith(prefix.lower()):
            body = body[len(prefix):].lstrip(" ：:，,")
    if len(re.sub(r"[\s，。,.！!？?：:]+", "", body)) < 2:
        return RequestDecision(
            status="needs_clarification", raw_text=raw, track=2,
            clarifications=["请提供 track_2 题号（如「题号 24」）或题面正文。"])
    return RequestDecision(
        status="ok", track=2, question_no=None,
        title=body[:28] + ("…" if len(body) > 28 else ""),
        statement=body, bank_path=bank.path, bank_sha256=bank.sha256,
        bank_version=bank.version, question_snapshot=None, raw_text=raw)


def _parse_track1(raw: str, bank: ParsedBank) -> RequestDecision:
    low = raw.lower()
    matched = [q for q in bank.questions if q.title.lower() in low]
    if len(matched) > 1:
        return RequestDecision(
            status="needs_clarification", raw_text=raw, track=1,
            clarifications=["同时提到多个工具链 "
                           + ", ".join(q.title for q in matched)
                           + "，请明确本次要接的一个工具链。"])
    if not matched:
        return RequestDecision(
            status="needs_clarification", raw_text=raw, track=1,
            clarifications=["请指定 track_1 工具链名（可选："
                           + "、".join(q.title for q in bank.questions)
                           + "）以及要验证的功能目标。"])
    q = matched[0]
    rest = re.sub(re.escape(q.title), "", raw, flags=re.IGNORECASE)
    if not _has_goal(rest):
        return RequestDecision(
            status="needs_clarification", raw_text=raw, track=1,
            toolchain=q.title,
            clarifications=[f"Track 1 只指定了工具链「{q.title}」，"
                            "请补充要验证的功能目标/验收问题。"])
    return RequestDecision(
        status="ok", track=1, question_no=q.number, toolchain=q.title,
        title=f"{q.title} · {q.text.splitlines()[0] if q.text else q.title}",
        statement=raw, bank_path=bank.path, bank_sha256=bank.sha256,
        bank_version=bank.version, question_snapshot=q.to_dict(),
        raw_text=raw)


def submission_key(decision: RequestDecision, *, mode: str) -> str:
    """同一提交重试的幂等键（不含任务号；宿主 ID 另由 store 生成）。"""
    norm = re.sub(r"\s+", " ", decision.statement).strip()
    payload = "|".join([
        mode, str(decision.track), str(decision.question_no or ""),
        decision.toolchain or "", decision.bank_sha256, norm,
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
