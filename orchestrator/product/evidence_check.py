"""逐件证据 sha256 核验（已核/缺证/摘要不符）与正面结论降级（读 live_result）。

规则：
* 对 ``live_result`` 的媒体记录按相对路径在核验根下复算 sha256：
  缺失/绝对路径/越界 → 缺证；哈希不符 → 摘要不符；相符 → 已核。
* 任一缺证或不符：正面结论降级，不得标「已验证」；缺证媒体不显图为正面证据。
* 候选按内联文件哈希、限定语一致性与 candidate_version_digest 复核；
  不一致标缺证/摘要不符。
* 不联网、不写旧目录/旧账；只读核验根。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product import delivery_host as DH

STATUS_VERIFIED = "已核"
STATUS_MISSING = "缺证"
STATUS_MISMATCH = "摘要不符"
POSITIVE_LABEL = "已验证"
DOWNGRADED_LABEL = "证据核验未通过"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_resolve(root: Path, rel: str) -> "Path | None":
    if not rel or Path(rel).is_absolute():
        return None
    try:
        base = root.resolve()
        target = (root / rel).resolve()
        target.relative_to(base)
    except (OSError, ValueError):
        return None
    return target


@dataclass
class ItemCheck:
    id: str
    label: str
    kind: str
    path: str
    expected_sha256: str
    actual_sha256: "str | None"
    status: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class CandidateCheck:
    id: str
    title: str
    status: str
    evidence_statuses: dict[str, str] = field(default_factory=dict)
    script_statuses: dict[str, str] = field(default_factory=dict)
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class EvidenceReport:
    root: str
    items: list[ItemCheck] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.items) and all(
            it.status == STATUS_VERIFIED for it in self.items)

    @property
    def downgraded(self) -> bool:
        return not self.ok

    @property
    def missing_ids(self) -> list[str]:
        return [it.id for it in self.items if it.status == STATUS_MISSING]

    @property
    def mismatch_ids(self) -> list[str]:
        return [it.id for it in self.items if it.status == STATUS_MISMATCH]

    @property
    def verified_ids(self) -> list[str]:
        return [it.id for it in self.items if it.status == STATUS_VERIFIED]

    def by_id(self) -> dict[str, ItemCheck]:
        return {it.id: it for it in self.items}

    def notice(self) -> "str | None":
        if self.ok:
            return None
        parts: list[str] = []
        if self.missing_ids:
            parts.append("缺证：" + "、".join(self.missing_ids))
        if self.mismatch_ids:
            parts.append("摘要不符：" + "、".join(self.mismatch_ids))
        if not self.items:
            parts.append("无证据记录")
        return "；".join(parts) + "（正面结论已降级）"

    def to_dict(self) -> dict[str, Any]:
        return {"root": self.root, "ok": self.ok,
                "downgraded": self.downgraded,
                "verified_ids": self.verified_ids,
                "missing_ids": self.missing_ids,
                "mismatch_ids": self.mismatch_ids,
                "notice": self.notice(),
                "items": [it.to_dict() for it in self.items]}


def _check_one(root: Path, item_id: str, label: str, kind: str,
               rel_path: str, expected: str) -> ItemCheck:
    target = _safe_resolve(root, rel_path)
    if target is None:
        return ItemCheck(item_id, label, kind, rel_path, expected, None,
                         STATUS_MISSING, "路径越界或绝对路径（拒绝核验）")
    if not target.is_file():
        return ItemCheck(item_id, label, kind, rel_path, expected, None,
                         STATUS_MISSING, "文件不存在")
    try:
        actual = _sha256_file(target)
    except OSError as exc:
        return ItemCheck(item_id, label, kind, rel_path, expected, None,
                         STATUS_MISSING, f"读取失败: {type(exc).__name__}")
    if actual != expected:
        return ItemCheck(item_id, label, kind, rel_path, expected, actual,
                         STATUS_MISMATCH, "sha256 与登记值不符")
    return ItemCheck(item_id, label, kind, rel_path, expected, actual,
                     STATUS_VERIFIED)


def verify_live_result(doc: "Mapping[str, Any]",
                       root: "str | Path") -> EvidenceReport:
    """核验 live_result 的媒体记录（路径相对核验根）。"""
    root_path = Path(root)
    items: list[ItemCheck] = []
    if not isinstance(doc, Mapping):
        return EvidenceReport(root=str(root_path), items=[])
    seen: set[str] = set()
    for i, m in enumerate(doc.get("media") or []):
        if not isinstance(m, Mapping):
            continue
        rel = str(m.get("evidence_rel") or m.get("path") or "")
        iid = str(m.get("id") or m.get("source_rel") or f"media-{i}")
        if iid in seen:
            continue
        seen.add(iid)
        items.append(_check_one(
            root_path, iid, str(m.get("caption") or iid),
            str(m.get("kind") or "media"), rel, str(m.get("sha256") or "")))
    return EvidenceReport(root=str(root_path), items=items)


def verdict_display(doc: "Mapping[str, Any]",
                    report: EvidenceReport) -> dict[str, Any]:
    qual = str(doc.get("qualification") or "") \
        if isinstance(doc, Mapping) else ""
    if report.downgraded:
        return {"downgraded": True, "positive": False,
                "label": DOWNGRADED_LABEL, "notice": report.notice(),
                "verdict_text": str(doc.get("answer") or "") if
                isinstance(doc, Mapping) else "",
                "scope_qualifier": qual, "allowed": False}
    return {"downgraded": False, "positive": True, "label": POSITIVE_LABEL,
            "notice": None,
            "verdict_text": str(doc.get("answer") or "") if
            isinstance(doc, Mapping) else "",
            "scope_qualifier": qual, "allowed": True}


def check_candidates(doc: "Mapping[str, Any]", report: EvidenceReport,
                     root: "str | Path | None" = None
                     ) -> list[CandidateCheck]:
    """候选逐条核验：内联文件哈希、限定语、候选版本摘要。"""
    out: list[CandidateCheck] = []
    qual = str(doc.get("qualification") or "") \
        if isinstance(doc, Mapping) else ""
    for c in (doc.get("candidates") or []) if isinstance(doc, Mapping) \
            else []:
        if not isinstance(c, Mapping):
            continue
        bad: list[str] = []
        script_statuses: dict[str, str] = {}
        for f in c.get("files") or []:
            if not isinstance(f, Mapping):
                continue
            rel = str(f.get("relpath") or "")
            text = f.get("text")
            if not isinstance(text, str):
                st = STATUS_MISSING
            elif hashlib.sha256(text.encode("utf-8")).hexdigest() == \
                    str(f.get("sha256") or ""):
                st = STATUS_VERIFIED
            else:
                st = STATUS_MISMATCH
            script_statuses[rel] = st
            if st != STATUS_VERIFIED:
                bad.append(f"script:{rel}:{st}")
        if str(c.get("qualification") or "") != qual:
            bad.append("qualification:摘要不符")
        if DH.candidate_version_digest(c) != str(
                c.get("candidate_version_digest") or ""):
            bad.append("digest:摘要不符")
        if not bad:
            status, detail = STATUS_VERIFIED, ""
        elif any("摘要不符" in b for b in bad):
            status, detail = STATUS_MISMATCH, "；".join(bad[:4])
        else:
            status, detail = STATUS_MISSING, "；".join(bad[:4])
        out.append(CandidateCheck(
            id=str(c.get("id") or ""), title=str(c.get("title") or ""),
            status=status, script_statuses=script_statuses, detail=detail))
    return out
