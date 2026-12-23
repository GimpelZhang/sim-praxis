"""SimPraxis 1.0 结果包三对象（task / result / candidate）与 JSON 序列化。

字段按 1.0 主计划 §2.2 最小契约：

* 任务单 ``task``：ID、原话/题库版本、轨道、成功条件和必答项、独立验收方法、
  授权资源和环境、可见范围、Gate1 绑定摘要。
* 结果包 ``result``：原任务摘要、实验版本、环境、证据清单与哈希、判定及边界、
  重跑入口、图片/视频、成本、失败和未知项。
* 经验候选 ``candidate``：症状或目标、适用版本、做法、失败尝试、限制、
  来源证据、脚本清单、权利与可见范围、候选版本摘要。

本模块是**纯数据模型**：不读写旧目录/旧账、不联网、不调用网关或飞书。
``result_digest`` 是整份结果摘要 JSON（排除 ``result_digest`` 字段本身）的
规范化 sha256；三份展示产物（本地报告 / 卡片预览 / 候选清单）与外部脱敏版
共用同一摘要，供 AC05 同源核对。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

RESULT_SCHEMA = "simpraxis.product.result_summary.v1"


def canonical_json(obj: Any) -> str:
    """确定性 JSON 序列化（sort_keys、UTF-8 原字、紧凑分隔符）。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class TaskSpec:
    """任务单（宿主生成并冻结；批准后改动另立修订）。"""

    task_id: str
    statement: str
    question_bank_version: str
    track: str
    success_criteria: list[str] = field(default_factory=list)
    required_answers: list[str] = field(default_factory=list)
    verification_method: str = ""
    authorized_resources: list[str] = field(default_factory=list)
    environment: str = ""
    visibility: str = "private"
    gate1_binding_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "statement": self.statement,
            "question_bank_version": self.question_bank_version,
            "track": self.track,
            "success_criteria": list(self.success_criteria),
            "required_answers": list(self.required_answers),
            "verification_method": self.verification_method,
            "authorized_resources": list(self.authorized_resources),
            "environment": self.environment,
            "visibility": self.visibility,
            "gate1_binding_digest": self.gate1_binding_digest,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TaskSpec":
        return cls(
            task_id=str(d["task_id"]),
            statement=str(d["statement"]),
            question_bank_version=str(d["question_bank_version"]),
            track=str(d["track"]),
            success_criteria=list(d.get("success_criteria") or []),
            required_answers=list(d.get("required_answers") or []),
            verification_method=str(d.get("verification_method", "")),
            authorized_resources=list(d.get("authorized_resources") or []),
            environment=str(d.get("environment", "")),
            visibility=str(d.get("visibility", "private")),
            gate1_binding_digest=str(d.get("gate1_binding_digest", "")),
        )


@dataclass
class EvidenceItem:
    """证据清单条目（记录 / 图片 / 脚本的逐件哈希）。"""

    id: str
    label: str
    kind: str
    path: str
    sha256: str
    source_locator: str = ""
    date: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "path": self.path,
            "sha256": self.sha256,
            "source_locator": self.source_locator,
            "date": self.date,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "EvidenceItem":
        return cls(
            id=str(d["id"]), label=str(d.get("label", "")),
            kind=str(d.get("kind", "record")), path=str(d["path"]),
            sha256=str(d["sha256"]),
            source_locator=str(d.get("source_locator", "")),
            date=str(d.get("date", "")), note=str(d.get("note", "")),
        )


@dataclass
class MediaItem:
    """图片/视频条目（相对引用 + 来源定位；短视频未留存时显式写明）。"""

    id: str
    anchor: str
    path: str
    sha256: str
    caption: str
    what_it_shows: str
    source_locator: str = ""
    date: str = ""
    kind: str = "image"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "anchor": self.anchor,
            "path": self.path,
            "sha256": self.sha256,
            "caption": self.caption,
            "what_it_shows": self.what_it_shows,
            "source_locator": self.source_locator,
            "date": self.date,
            "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "MediaItem":
        return cls(
            id=str(d["id"]), anchor=str(d.get("anchor", d["id"])),
            path=str(d["path"]), sha256=str(d["sha256"]),
            caption=str(d.get("caption", "")),
            what_it_shows=str(d.get("what_it_shows", "")),
            source_locator=str(d.get("source_locator", "")),
            date=str(d.get("date", "")),
            kind=str(d.get("kind", "image")),
        )


@dataclass
class ResultBody:
    """结果包（智能体交付候选；宿主复核后写最终结果，报告与卡片只读此包）。"""

    task_digest: str
    experiment_version: dict[str, Any]
    environment: dict[str, Any]
    evidence: list[EvidenceItem] = field(default_factory=list)
    verdict: dict[str, Any] = field(default_factory=dict)
    boundaries: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)
    media: list[MediaItem] = field(default_factory=list)
    rerun: dict[str, Any] = field(default_factory=dict)
    cost: list[dict[str, Any]] = field(default_factory=list)
    unknowns: list[str] = field(default_factory=list)
    # 第一屏展示材料（文字版）；渲染器只照此输出，不做题目特化。
    headline: str = ""
    scope_statement: str = ""
    checks_statement: str = ""
    what_done: list[str] = field(default_factory=list)
    what_not_done: list[str] = field(default_factory=list)
    what_next: list[str] = field(default_factory=list)
    history_note: str = ""
    improvements: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_digest": self.task_digest,
            "experiment_version": dict(self.experiment_version),
            "environment": dict(self.environment),
            "evidence": [e.to_dict() for e in self.evidence],
            "verdict": dict(self.verdict),
            "boundaries": list(self.boundaries),
            "limitations": list(self.limitations),
            "failures": list(self.failures),
            "media": [m.to_dict() for m in self.media],
            "rerun": dict(self.rerun),
            "cost": list(self.cost),
            "unknowns": list(self.unknowns),
            "headline": self.headline,
            "scope_statement": self.scope_statement,
            "checks_statement": self.checks_statement,
            "what_done": list(self.what_done),
            "what_not_done": list(self.what_not_done),
            "what_next": list(self.what_next),
            "history_note": self.history_note,
            "improvements": list(self.improvements),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ResultBody":
        return cls(
            task_digest=str(d.get("task_digest", "")),
            experiment_version=dict(d.get("experiment_version") or {}),
            environment=dict(d.get("environment") or {}),
            evidence=[EvidenceItem.from_dict(x)
                      for x in (d.get("evidence") or [])],
            verdict=dict(d.get("verdict") or {}),
            boundaries=list(d.get("boundaries") or []),
            limitations=list(d.get("limitations") or []),
            failures=list(d.get("failures") or []),
            media=[MediaItem.from_dict(x) for x in (d.get("media") or [])],
            rerun=dict(d.get("rerun") or {}),
            cost=list(d.get("cost") or []),
            unknowns=list(d.get("unknowns") or []),
            headline=str(d.get("headline", "")),
            scope_statement=str(d.get("scope_statement", "")),
            checks_statement=str(d.get("checks_statement", "")),
            what_done=list(d.get("what_done") or []),
            what_not_done=list(d.get("what_not_done") or []),
            what_next=list(d.get("what_next") or []),
            history_note=str(d.get("history_note", "")),
            improvements=list(d.get("improvements") or []),
        )


@dataclass
class Candidate:
    """经验候选（可从正负结果生成；真人逐项授权后由独立写入器处理）。"""

    id: str
    title: str
    problem: str
    approach: str
    applicable_conditions: str
    failed_attempts: str
    limitations: str
    source_evidence: list[str] = field(default_factory=list)
    scripts: list[dict[str, str]] = field(default_factory=list)
    rights_visibility: dict[str, str] = field(default_factory=dict)
    candidate_version_digest: str = ""

    def body_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "problem": self.problem,
            "approach": self.approach,
            "applicable_conditions": self.applicable_conditions,
            "failed_attempts": self.failed_attempts,
            "limitations": self.limitations,
            "source_evidence": list(self.source_evidence),
            "scripts": list(self.scripts),
            "rights_visibility": dict(self.rights_visibility),
        }

    def to_dict(self) -> dict[str, Any]:
        body = self.body_dict()
        body["candidate_version_digest"] = self.candidate_version_digest
        return body

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Candidate":
        c = cls(
            id=str(d["id"]), title=str(d.get("title", "")),
            problem=str(d.get("problem", "")),
            approach=str(d.get("approach", "")),
            applicable_conditions=str(d.get("applicable_conditions", "")),
            failed_attempts=str(d.get("failed_attempts", "")),
            limitations=str(d.get("limitations", "")),
            source_evidence=list(d.get("source_evidence") or []),
            scripts=[dict(s) for s in (d.get("scripts") or [])],
            rights_visibility=dict(d.get("rights_visibility") or {}),
            candidate_version_digest=str(d.get("candidate_version_digest", "")),
        )
        if not c.candidate_version_digest:
            c.candidate_version_digest = compute_candidate_digest(c)
        return c


def compute_candidate_digest(candidate: Candidate) -> str:
    """候选版本摘要：候选正文字段的规范化 sha256。"""
    return _sha256_text(canonical_json(candidate.body_dict()))


@dataclass
class ResultSummary:
    """一份结果摘要 JSON（三对象合一；三份展示产物共用同一 result_digest）。"""

    schema: str = RESULT_SCHEMA
    task: TaskSpec | None = None
    result: ResultBody | None = None
    candidates: list[Candidate] = field(default_factory=list)
    result_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "task": self.task.to_dict() if self.task else None,
            "result": self.result.to_dict() if self.result else None,
            "candidates": [c.to_dict() for c in self.candidates],
            "result_digest": self.result_digest,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ResultSummary":
        return cls(
            schema=str(d.get("schema", RESULT_SCHEMA)),
            task=TaskSpec.from_dict(d["task"]) if d.get("task") else None,
            result=(ResultBody.from_dict(d["result"])
                    if d.get("result") else None),
            candidates=[Candidate.from_dict(x)
                        for x in (d.get("candidates") or [])],
            result_digest=str(d.get("result_digest", "")),
        )


def finalize_digest(summary: ResultSummary) -> str:
    """计算并写入 ``result_digest``（对排除该字段的整份摘要规范化哈希）。"""
    body = summary.to_dict()
    body.pop("result_digest", None)
    digest = _sha256_text(canonical_json(body))
    summary.result_digest = digest
    return digest


def compute_result_digest(summary_dict: dict[str, Any]) -> str:
    body = dict(summary_dict)
    body.pop("result_digest", None)
    return _sha256_text(canonical_json(body))


def dump_summary(summary: ResultSummary, path: "str | Path") -> Path:
    """写结果摘要 JSON（0600）；写前校验 ``result_digest`` 与内容一致。"""
    p = Path(path)
    expected = compute_result_digest(summary.to_dict())
    if summary.result_digest != expected:
        raise ValueError("result_digest 与摘要内容不一致（先 finalize_digest）")
    p.write_text(json.dumps(summary.to_dict(), ensure_ascii=False,
                            indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass
    return p


def load_summary(path: "str | Path") -> ResultSummary:
    """读结果摘要 JSON；若带 ``result_digest`` 则核对与内容一致（fail-closed）。"""
    p = Path(path)
    d = json.loads(p.read_text(encoding="utf-8"))
    s = ResultSummary.from_dict(d)
    if s.result_digest:
        expected = compute_result_digest(d)
        if s.result_digest != expected:
            raise ValueError(
                "result_digest 与摘要内容不一致（摘要被改动）")
    return s
