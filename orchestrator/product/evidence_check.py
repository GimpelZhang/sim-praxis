"""逐件证据 sha256 核验（三态：已核 / 缺证 / 摘要不符）与正面结论降级。

规则（T1.2）：
* 对结果摘要里的每条证据/媒体/候选脚本记录，按相对路径在给定根下复算 sha256；
  文件缺失 → **缺证**；哈希不符 → **摘要不符**；相符 → **已核**。
* **任一缺证或摘要不符**：正面结论字段降级——拒绝标「已验证」，输出缺证/不符
  提示；逐件状态照实显示，缺证媒体以占位块替换，不作为正面证据。
* 路径只允许相对路径且必须留在核验根内；绝对路径 / ``..`` 越界 fail-closed
  记为缺证（路径越界）。
* 候选单条的来源证据若含缺证/不符，或候选脚本缺失/摘要不符 → 该候选同样
  标缺证/摘要不符（第三类篡改负控）。
* 本模块不联网、不写任何旧目录/旧账；只读核验根下的文件。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orchestrator.product.result_schema import ResultSummary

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
    """把相对路径解析到 root 之下；绝对路径/越界返回 None（fail-closed）。"""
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
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "path": self.path,
            "expected_sha256": self.expected_sha256,
            "actual_sha256": self.actual_sha256,
            "status": self.status,
            "detail": self.detail,
        }


@dataclass
class CandidateCheck:
    id: str
    title: str
    status: str
    evidence_statuses: dict[str, str] = field(default_factory=dict)
    script_statuses: dict[str, str] = field(default_factory=dict)
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "evidence_statuses": dict(self.evidence_statuses),
            "script_statuses": dict(self.script_statuses),
            "detail": self.detail,
        }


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
        return [it.id for it in self.items
                if it.status == STATUS_MISSING]

    @property
    def mismatch_ids(self) -> list[str]:
        return [it.id for it in self.items
                if it.status == STATUS_MISMATCH]

    @property
    def verified_ids(self) -> list[str]:
        return [it.id for it in self.items
                if it.status == STATUS_VERIFIED]

    def by_id(self) -> dict[str, ItemCheck]:
        return {it.id: it for it in self.items}

    def notice(self) -> "str | None":
        """缺证/不符提示（仅在降级时非空；不含「已验证」字样）。"""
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
        return {
            "root": self.root,
            "ok": self.ok,
            "downgraded": self.downgraded,
            "verified_ids": self.verified_ids,
            "missing_ids": self.missing_ids,
            "mismatch_ids": self.mismatch_ids,
            "notice": self.notice(),
            "items": [it.to_dict() for it in self.items],
        }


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


def verify_summary(summary: "ResultSummary | dict[str, Any]",
                   root: "str | Path") -> EvidenceReport:
    """核验结果摘要中所有证据条目与媒体条目。"""
    s = (summary if isinstance(summary, ResultSummary)
         else ResultSummary.from_dict(summary))
    root_path = Path(root)
    items: list[ItemCheck] = []
    seen: set[str] = set()
    result = s.result
    if result is None:
        return EvidenceReport(root=str(root_path), items=[])
    for ev in result.evidence:
        if ev.id in seen:
            continue
        seen.add(ev.id)
        items.append(_check_one(root_path, ev.id, ev.label, ev.kind,
                                ev.path, ev.sha256))
    for med in result.media:
        if med.id in seen:
            continue
        seen.add(med.id)
        items.append(_check_one(root_path, med.id, med.caption, med.kind,
                                med.path, med.sha256))
    return EvidenceReport(root=str(root_path), items=items)


def verdict_display(summary: "ResultSummary | dict[str, Any]",
                    report: EvidenceReport) -> dict[str, Any]:
    """正面结论显示口径：证据核验未通过即降级，拒绝标「已验证」。"""
    s = (summary if isinstance(summary, ResultSummary)
         else ResultSummary.from_dict(summary))
    verdict = dict((s.result.verdict if s.result else {}) or {})
    if report.downgraded:
        return {
            "downgraded": True,
            "positive": False,
            "label": DOWNGRADED_LABEL,
            "notice": report.notice(),
            "verdict_text": verdict.get("text", ""),
            "scope_qualifier": verdict.get("scope_qualifier", ""),
            "allowed": False,
        }
    positive = bool(verdict.get("positive", True))
    return {
        "downgraded": False,
        "positive": positive,
        "label": POSITIVE_LABEL if positive else "负结果（证据已核）",
        "notice": None,
        "verdict_text": verdict.get("text", ""),
        "scope_qualifier": verdict.get("scope_qualifier", ""),
        "allowed": positive,
    }


def check_candidates(summary: "ResultSummary | dict[str, Any]",
                     report: EvidenceReport,
                     root: "str | Path | None" = None) -> list[CandidateCheck]:
    """候选逐条核验：来源证据 + 脚本记录任一缺证/不符即降格。"""
    s = (summary if isinstance(summary, ResultSummary)
         else ResultSummary.from_dict(summary))
    root_path = Path(root) if root is not None else Path(report.root)
    by_id = report.by_id()
    out: list[CandidateCheck] = []
    for cand in s.candidates:
        ev_statuses: dict[str, str] = {}
        bad: list[str] = []
        for eid in cand.source_evidence:
            it = by_id.get(eid)
            if it is None:
                ev_statuses[eid] = STATUS_MISSING
                bad.append(f"{eid}:{STATUS_MISSING}")
            else:
                ev_statuses[eid] = it.status
                if it.status != STATUS_VERIFIED:
                    bad.append(f"{eid}:{it.status}")
        script_statuses: dict[str, str] = {}
        for sc in cand.scripts:
            spath = str(sc.get("path", ""))
            ssha = str(sc.get("sha256", ""))
            chk = _check_one(root_path, f"script:{cand.id}:{spath}",
                             spath, "script", spath, ssha)
            script_statuses[spath] = chk.status
            if chk.status != STATUS_VERIFIED:
                bad.append(f"script:{spath}:{chk.status}")
        if not cand.source_evidence and not cand.scripts:
            status = STATUS_MISSING
            detail = "候选无来源证据记录"
        elif any("缺证" in b for b in bad) and any(
                b.endswith(STATUS_MISMATCH) for b in bad):
            status = STATUS_MISMATCH
            detail = "；".join(bad)
        elif any(b.endswith(STATUS_MISMATCH) for b in bad):
            status = STATUS_MISMATCH
            detail = "；".join(bad)
        elif bad:
            status = STATUS_MISSING
            detail = "；".join(bad)
        else:
            status = STATUS_VERIFIED
            detail = ""
        out.append(CandidateCheck(
            id=cand.id, title=cand.title, status=status,
            evidence_statuses=ev_statuses, script_statuses=script_statuses,
            detail=detail))
    return out
