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


# ===========================================================================
# C 批：统一交付格式 v2（单一定义、宿主汇总、限定语与自检；stdlib-only）
# 上方 result_summary.v1 三对象旧模型由 G4 于 C4 退休；下方为本批唯一交付格式。
# ===========================================================================
import math
import re
from datetime import datetime
from typing import Mapping

DELIVERY_FORMAT_VERSION = 2
RESULT_SUMMARY_SCHEMA_V2 = "simpraxis.product.result_summary.v2"
AGGREGATE_SCHEMA = "simpraxis.product.aggregate.v1"

OUTCOMES = ("success", "failure", "unknown")
PROOF_GOALS = ("functional", "research", "paper_claim")
WORK_KINDS = ("adaptation", "research", "implementation")
COMPONENT_ORIGINS = ("upstream", "modified", "independent", "substitute",
                     "missing")
COMPARISON_VALUES = ("same", "different", "unknown")
COMPARISON_RANK = {"same": 0, "different": 1, "unknown": 2}
ORIGIN_RANK = {"upstream": 0, "modified": 1, "independent": 2,
               "substitute": 3, "missing": 4}
PROOF_GOAL_RANK = {"functional": 0, "research": 1, "paper_claim": 2}
MEDIA_KINDS = ("image", "video")
EXTRA_FIELD_TYPES = ("string", "number", "integer", "boolean", "array",
                     "object")
CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,48}$")
UTC_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")

DELIVERY_FORMAT = {
    "version": DELIVERY_FORMAT_VERSION,
    "result_summary_schema": RESULT_SUMMARY_SCHEMA_V2,
    "aggregate_schema": AGGREGATE_SCHEMA,
    "episode_fields": [
        ("episode_id", "string（非空、文件内唯一）", True),
        ("condition", "object（键 string，值 string/number/bool）", True),
        ("outcome", "enum " + "|".join(OUTCOMES), True),
        ("measurements", "array of {name:string, value:number, "
                         "unit:string, source:string}", True),
        ("media", "array of string（相对 /work 路径）", True),
        ("sampled_at", "string（ISO8601 UTC，...Z）", True),
        ("rerun_of", "string 或省略/null（指向已有主回合 episode_id，"
                     "条件须相同；角色归求解者复跑、不进主分母）", False),
    ],
    "summary_fields": [
        ("schema", RESULT_SUMMARY_SCHEMA_V2, True),
        ("answer", "string（非空）", True),
        ("limits", "array[string]", True),
        ("unknowns", "array[string]", True),
        ("rerun_entry", "string（相对 /work 命令或空串）", True),
        ("media", "array of {kind:image|video, path, caption, "
                  "what_it_shows}", True),
        ("candidates", "array of {id(^[A-Za-z0-9_.-]{1,48}$), title, "
                       "problem, approach, applicable_conditions, "
                       "failed_attempts, limitations, content, entry?, "
                       "files[]}", True),
        ("kb_usage", "array of {source_id, used:bool, how}", True),
        ("claims", "array of claim 对象（见下）", True),
    ],
    "claim_fields": [
        ("id", "string（非空、唯一）", True),
        ("statement", "string（非空）", True),
        ("proof_goal", "enum " + "|".join(PROOF_GOALS), True),
        ("work", "array of " + "|".join(WORK_KINDS), True),
        ("source", "string（可空）", True),
        ("components", "array of {name, origin:" +
                       "|".join(COMPONENT_ORIGINS) + "}", True),
        ("comparison", "{data, metric, budget}，各为 " +
                       "|".join(COMPARISON_VALUES), True),
        ("evidence", "array[string]", True),
    ],
    "extra_fields_item": "{path, type:" + "|".join(EXTRA_FIELD_TYPES) +
                         ", unit, required, example, formula?, tolerance?, "
                         "denominator?}",
    "episode_plan": "{no_episodes:bool, conditions:[{key:{...}, n_main:int}],"
                    " required_measurements:[{name, unit, formula?, "
                    "tolerance?}], reason?(no_episodes=true 时必填)}",
}


def _is_finite_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and \
        math.isfinite(float(v))


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _rel_path_ok(rel: Any) -> bool:
    if not isinstance(rel, str) or not rel.strip() or rel.startswith("/"):
        return False
    p = Path(rel)
    return ".." not in p.parts and not p.is_absolute()


def _issue(cls: str, path: str, message: str) -> dict[str, Any]:
    return {"class": cls, "path": path, "message": message}


def condition_key(cond: Mapping[str, Any]) -> str:
    return json.dumps(dict(cond), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _valid_condition(cond: Any) -> bool:
    if not isinstance(cond, Mapping):
        return False
    for k, v in cond.items():
        if not isinstance(k, str) or not k:
            return False
        if isinstance(v, bool):
            continue
        if not isinstance(v, (str, int, float)):
            return False
        if isinstance(v, float) and not math.isfinite(v):
            return False
    return True


def _utc_iso_ok(v: Any) -> bool:
    if not isinstance(v, str) or not UTC_ISO_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def validate_episode_plan_declaration(plan: Any) -> list[str]:
    """校验设计会话声明的 episode_plan 结构（设计契约缺陷，非求解者错）。"""
    errs: list[str] = []
    if not isinstance(plan, Mapping):
        return ["episode_plan must be object"]
    no_ep = plan.get("no_episodes")
    if not isinstance(no_ep, bool):
        errs.append("episode_plan.no_episodes must be bool")
    if no_ep is True:
        if not isinstance(plan.get("reason"), str) or \
                not plan.get("reason").strip():
            errs.append("no_episodes plan requires non-empty reason")
        if plan.get("conditions"):
            errs.append("no_episodes plan must not declare conditions")
        return errs
    conds = plan.get("conditions")
    if not isinstance(conds, list) or not conds:
        errs.append("episode_plan.conditions must be non-empty list")
    else:
        seen = set()
        for i, cell in enumerate(conds):
            if not isinstance(cell, Mapping):
                errs.append(f"conditions[{i}] must be object")
                continue
            key = cell.get("key")
            if not _valid_condition(key):
                errs.append(f"conditions[{i}].key invalid")
                continue
            ck = condition_key(key)
            if ck in seen:
                errs.append(f"conditions[{i}] duplicate cell key")
            seen.add(ck)
            n = cell.get("n_main")
            if not _is_int(n) or int(n) < 1:
                errs.append(f"conditions[{i}].n_main must be int >= 1")
    reqs = plan.get("required_measurements")
    if not isinstance(reqs, list) or not reqs:
        errs.append("episode_plan.required_measurements must be non-empty list")
    else:
        names = set()
        for i, req in enumerate(reqs):
            if not isinstance(req, Mapping):
                errs.append(f"required_measurements[{i}] must be object")
                continue
            nm, unit = req.get("name"), req.get("unit")
            if not isinstance(nm, str) or not nm.strip():
                errs.append(f"required_measurements[{i}].name invalid")
            elif nm in names:
                errs.append(f"required_measurements[{i}] duplicate name")
            names.add(nm)
            if not isinstance(unit, str) or not unit.strip():
                errs.append(f"required_measurements[{i}].unit invalid")
            for opt in ("formula", "tolerance"):
                if opt in req and req[opt] is not None and \
                        not isinstance(req[opt], (str, int, float)):
                    errs.append(f"required_measurements[{i}].{opt} invalid")
    return errs


def validate_extra_fields_declaration(extra: Any) -> list[str]:
    errs: list[str] = []
    if extra is None:
        return errs
    if not isinstance(extra, list):
        return ["extra_fields must be array"]
    for i, f in enumerate(extra):
        if not isinstance(f, Mapping):
            errs.append(f"extra_fields[{i}] must be object")
            continue
        for req in ("path", "type", "unit", "required", "example"):
            if req not in f:
                errs.append(f"extra_fields[{i}] missing {req}")
        if "path" in f and (not isinstance(f["path"], str) or
                            not f["path"].strip()):
            errs.append(f"extra_fields[{i}].path invalid")
        if "type" in f and f["type"] not in EXTRA_FIELD_TYPES:
            errs.append(f"extra_fields[{i}].type invalid")
        if "required" in f and not isinstance(f["required"], bool):
            errs.append(f"extra_fields[{i}].required must be bool")
        if "unit" in f and not (f["unit"] is None or
                                isinstance(f["unit"], str)):
            errs.append(f"extra_fields[{i}].unit must be string or null")
    return errs


def validate_claim_baseline_declaration(baseline: Any) -> list[str]:
    errs: list[str] = []
    if not isinstance(baseline, Mapping):
        return ["claim_baseline must be object"]
    def check_one(b: Any, where: str) -> None:
        if not isinstance(b, Mapping):
            errs.append(f"{where} must be object")
            return
        comp = b.get("comparison")
        if comp is not None:
            if not isinstance(comp, Mapping):
                errs.append(f"{where}.comparison must be object")
            else:
                for axis in ("data", "metric", "budget"):
                    v = comp.get(axis)
                    if v is not None and v not in COMPARISON_VALUES:
                        errs.append(f"{where}.comparison.{axis} invalid")
        comps = b.get("components")
        if comps is not None:
            if not isinstance(comps, list):
                errs.append(f"{where}.components must be array")
            else:
                for j, c in enumerate(comps):
                    if not isinstance(c, Mapping) or \
                            not isinstance(c.get("name"), str) or \
                            not c.get("name") or \
                            c.get("origin") not in COMPONENT_ORIGINS:
                        errs.append(f"{where}.components[{j}] invalid")
    check_one(baseline, "claim_baseline")
    per = baseline.get("per_claim")
    if per is not None:
        if not isinstance(per, Mapping):
            errs.append("claim_baseline.per_claim must be object")
        else:
            for cid, b in per.items():
                check_one(b, f"claim_baseline.per_claim[{cid}]")
    return errs


def _validate_measurements(meas: Any, base: str,
                           issues: list[dict[str, Any]]) -> None:
    if not isinstance(meas, list):
        issues.append(_issue("format", base, "measurements must be array"))
        return
    seen: dict[str, str] = {}
    for i, m in enumerate(meas):
        mp = f"{base}[{i}]"
        if not isinstance(m, Mapping):
            issues.append(_issue("format", mp, "measurement must be object"))
            continue
        for k in ("name", "value", "unit", "source"):
            if k not in m:
                issues.append(_issue("format", f"{mp}.{k}",
                                     "measurement missing key"))
        nm = m.get("name")
        if not isinstance(nm, str) or not nm.strip():
            issues.append(_issue("format", f"{mp}.name", "name invalid"))
        if not _is_finite_number(m.get("value")):
            issues.append(_issue("format", f"{mp}.value",
                                 "value must be finite number"))
        unit = m.get("unit")
        if not isinstance(unit, str) or not unit.strip():
            issues.append(_issue("format", f"{mp}.unit", "unit invalid"))
        src = m.get("source")
        if not isinstance(src, str) or not src.strip():
            issues.append(_issue("format", f"{mp}.source", "source invalid"))
        if isinstance(nm, str) and isinstance(unit, str):
            if nm in seen and seen[nm] != unit:
                issues.append(_issue("format", f"{mp}.unit",
                                     "duplicate measurement name with "
                                     "different unit"))
            seen[nm] = unit


def validate_episode_records(records: list[Any]) -> list[dict[str, Any]]:
    """格式校验：记录字段/类型/rerun_of 引用（不含文件存在与 plan）。"""
    issues: list[dict[str, Any]] = []
    ids: dict[str, int] = {}
    for i, rec in enumerate(records):
        base = f"records/episodes.jsonl[{i}]"
        if not isinstance(rec, Mapping):
            issues.append(_issue("format", base, "episode record must be object"))
            continue
        eid = rec.get("episode_id")
        if not isinstance(eid, str) or not eid.strip():
            issues.append(_issue("format", f"{base}.episode_id", "invalid id"))
        elif eid in ids:
            issues.append(_issue("format", f"{base}.episode_id",
                                 f"duplicate episode_id {eid}"))
        else:
            ids[eid] = i
        if not _valid_condition(rec.get("condition")):
            issues.append(_issue("format", f"{base}.condition",
                                 "condition must be flat scalar object"))
        if rec.get("outcome") not in OUTCOMES:
            issues.append(_issue("format", f"{base}.outcome",
                                 "outcome must be one of " +
                                 ",".join(OUTCOMES)))
        _validate_measurements(rec.get("measurements"),
                               f"{base}.measurements", issues)
        media = rec.get("media")
        if not isinstance(media, list):
            issues.append(_issue("format", f"{base}.media",
                                 "media must be array"))
        else:
            for j, rel in enumerate(media):
                if not _rel_path_ok(rel):
                    issues.append(_issue("format", f"{base}.media[{j}]",
                                         "media path must be workspace-relative"))
        if not _utc_iso_ok(rec.get("sampled_at")):
            issues.append(_issue("format", f"{base}.sampled_at",
                                 "sampled_at must be ISO8601 UTC ...Z"))
        if "rerun_of" in rec and rec["rerun_of"] is not None:
            ro = rec["rerun_of"]
            if not isinstance(ro, str) or not ro.strip():
                issues.append(_issue("format", f"{base}.rerun_of",
                                     "rerun_of must be non-empty string or null"))
    by_id = {r.get("episode_id"): r for r in records
             if isinstance(r, Mapping) and isinstance(r.get("episode_id"), str)}
    for i, rec in enumerate(records):
        if not isinstance(rec, Mapping) or rec.get("rerun_of") is None:
            continue
        base = f"records/episodes.jsonl[{i}]"
        ro = rec.get("rerun_of")
        if not isinstance(ro, str) or not ro.strip():
            continue
        target = by_id.get(ro)
        if target is None:
            issues.append(_issue("format", f"{base}.rerun_of",
                                 f"rerun_of references missing episode {ro}"))
        elif target.get("rerun_of") is not None:
            issues.append(_issue("format", f"{base}.rerun_of",
                                 "rerun_of must reference a main episode"))
        elif isinstance(rec.get("condition"), Mapping) and \
                isinstance(target.get("condition"), Mapping) and \
                condition_key(rec["condition"]) != \
                condition_key(target["condition"]):
            issues.append(_issue("format", f"{base}.rerun_of",
                                 "rerun_of condition differs from main episode"))
    return issues


def validate_episode_plan_against_records(
        main_records: list[Mapping[str, Any]], plan: Mapping[str, Any]
) -> dict[str, Any]:
    """按冻结 episode_plan 核缺格/缺数/缺测量/错单位。"""
    out: dict[str, Any] = {
        "ok": False, "missing_cells": [], "extra_cells": [],
        "count_errors": [], "missing_measurements": [], "unit_errors": [],
        "no_episodes_ok": None, "issues": []}
    decl_errs = validate_episode_plan_declaration(plan)
    if decl_errs:
        out["issues"].append(_issue("instrument", "public_contract.episode_plan",
                                    "; ".join(decl_errs[:4])))
        return out
    if plan.get("no_episodes") is True:
        if main_records:
            out["extra_cells"].append({"episodes": len(main_records)})
            out["issues"].append(_issue(
                "observation", "records/episodes.jsonl",
                "no_episodes plan but main episode records exist"))
        out["no_episodes_ok"] = not main_records
        out["ok"] = not main_records
        return out
    expected = {condition_key(c["key"]): c for c in plan["conditions"]}
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for rec in main_records:
        ck = condition_key(rec.get("condition") or {})
        groups.setdefault(ck, []).append(rec)
        if ck not in expected:
            out["extra_cells"].append(rec.get("condition"))
            out["issues"].append(_issue(
                "observation", f"episode:{rec.get('episode_id')}",
                "condition cell not declared in episode_plan"))
    for ck, cell in expected.items():
        recs = groups.get(ck, [])
        want = int(cell["n_main"])
        if len(recs) < want:
            out["missing_cells"].append({"condition": cell["key"],
                                         "expected": want, "found": len(recs)})
        if len(recs) != want:
            out["count_errors"].append({"condition": cell["key"],
                                        "expected": want, "found": len(recs)})
            out["issues"].append(_issue(
                "observation", "episode_plan",
                f"cell {condition_key(cell['key'])} expects {want} main "
                f"episodes, found {len(recs)}"))
        for rec in recs:
            eid = rec.get("episode_id")
            meas = rec.get("measurements") if isinstance(
                rec.get("measurements"), list) else []
            by_name: dict[str, list[str]] = {}
            for m in meas:
                if isinstance(m, Mapping) and isinstance(m.get("name"), str):
                    by_name.setdefault(m["name"], []).append(str(m.get("unit")))
            for req in plan["required_measurements"]:
                nm, unit = req["name"], req["unit"]
                if nm not in by_name:
                    out["missing_measurements"].append(
                        {"episode_id": eid, "name": nm})
                    out["issues"].append(_issue(
                        "observation", f"episode:{eid}.measurements",
                        f"required measurement missing: {nm}"))
                elif any(u != unit for u in by_name[nm]):
                    out["unit_errors"].append({
                        "episode_id": eid, "name": nm,
                        "expected": unit, "found": by_name[nm]})
                    out["issues"].append(_issue(
                        "observation", f"episode:{eid}.measurements.{nm}",
                        f"unit mismatch: expected {unit}, got {by_name[nm]}"))
    out["ok"] = not out["issues"]
    return out


def validate_result_summary_v2(
        doc: Any, public_contract: Mapping[str, Any] | None = None, *,
        proof_goal_min: str | None = None,
        require_candidates: bool = True,
) -> tuple[list[dict[str, Any]], list[str]]:
    """校验 result_summary.json v2 公开格式；返回 (issues, warnings)。"""
    issues: list[dict[str, Any]] = []
    warnings: list[str] = []
    if not isinstance(doc, Mapping):
        return [_issue("format", "result_summary.json",
                       "result_summary must be object")], warnings
    if doc.get("schema") != RESULT_SUMMARY_SCHEMA_V2:
        issues.append(_issue("format", "result_summary.schema",
                             f"schema must be {RESULT_SUMMARY_SCHEMA_V2}"))
    if not isinstance(doc.get("answer"), str) or not doc.get("answer").strip():
        issues.append(_issue("format", "result_summary.answer",
                             "answer must be non-empty string"))
    for k in ("limits", "unknowns"):
        v = doc.get(k)
        if not isinstance(v, list) or any(not isinstance(x, str) for x in v):
            issues.append(_issue("format", f"result_summary.{k}",
                                 f"{k} must be array[string]"))
    if not isinstance(doc.get("rerun_entry"), str):
        issues.append(_issue("format", "result_summary.rerun_entry",
                             "rerun_entry must be string"))
    media = doc.get("media")
    if not isinstance(media, list):
        issues.append(_issue("format", "result_summary.media",
                             "media must be array"))
    else:
        for i, m in enumerate(media):
            mp = f"result_summary.media[{i}]"
            if not isinstance(m, Mapping):
                issues.append(_issue("format", mp, "media item must be object"))
                continue
            if m.get("kind") not in MEDIA_KINDS:
                issues.append(_issue("format", f"{mp}.kind",
                                     "kind must be image|video"))
            if not _rel_path_ok(m.get("path")):
                issues.append(_issue("format", f"{mp}.path",
                                     "path must be workspace-relative"))
            for k in ("caption", "what_it_shows"):
                if not isinstance(m.get(k), str):
                    issues.append(_issue("format", f"{mp}.{k}",
                                         f"{k} must be string"))
    cands = doc.get("candidates")
    if not isinstance(cands, list):
        issues.append(_issue("format", "result_summary.candidates",
                             "candidates must be array"))
    else:
        if require_candidates and not cands:
            issues.append(_issue("format", "result_summary.candidates",
                                 "candidates required but empty"))
        cids = set()
        for i, c in enumerate(cands):
            cp = f"result_summary.candidates[{i}]"
            if not isinstance(c, Mapping):
                issues.append(_issue("format", cp, "candidate must be object"))
                continue
            cid = c.get("id")
            if not isinstance(cid, str) or not CANDIDATE_ID_RE.match(cid):
                issues.append(_issue("format", f"{cp}.id",
                                     "id must match ^[A-Za-z0-9_.-]{1,48}$"))
            elif cid in cids:
                issues.append(_issue("format", f"{cp}.id", "duplicate id"))
            else:
                cids.add(cid)
            for k in ("title", "problem", "approach", "applicable_conditions",
                      "failed_attempts", "limitations", "content"):
                if not isinstance(c.get(k), str):
                    issues.append(_issue("format", f"{cp}.{k}",
                                         f"{k} must be string"))
            if isinstance(c.get("content"), str) and \
                    not c.get("content").strip():
                issues.append(_issue("format", f"{cp}.content",
                                     "content must be non-empty"))
            entry = c.get("entry", "")
            if entry is not None and not isinstance(entry, str):
                issues.append(_issue("format", f"{cp}.entry",
                                     "entry must be string"))
            if isinstance(entry, str) and entry and \
                    not _rel_path_ok(entry):
                issues.append(_issue("format", f"{cp}.entry",
                                     "entry must be workspace-relative"))
            files = c.get("files", [])
            if not isinstance(files, list) or \
                    any(not _rel_path_ok(x) for x in files):
                issues.append(_issue("format", f"{cp}.files",
                                     "files must be array of relative paths"))
    kb = doc.get("kb_usage")
    if not isinstance(kb, list):
        issues.append(_issue("format", "result_summary.kb_usage",
                             "kb_usage must be array"))
    else:
        for i, u in enumerate(kb):
            up = f"result_summary.kb_usage[{i}]"
            if not isinstance(u, Mapping):
                issues.append(_issue("format", up, "kb_usage item must be object"))
                continue
            if not isinstance(u.get("source_id"), str) or \
                    not u.get("source_id").strip():
                issues.append(_issue("format", f"{up}.source_id",
                                     "source_id invalid"))
            if not isinstance(u.get("used"), bool):
                issues.append(_issue("format", f"{up}.used",
                                     "used must be bool"))
            if not isinstance(u.get("how"), str):
                issues.append(_issue("format", f"{up}.how",
                                     "how must be string"))
    claims = doc.get("claims")
    if not isinstance(claims, list):
        issues.append(_issue("format", "result_summary.claims",
                             "claims must be array"))
        claims = []
    seen_ids = set()
    for i, c in enumerate(claims):
        cp = f"result_summary.claims[{i}]"
        if not isinstance(c, Mapping):
            issues.append(_issue("format", cp, "claim must be object"))
            continue
        cid = c.get("id")
        if not isinstance(cid, str) or not cid.strip():
            issues.append(_issue("format", f"{cp}.id", "id invalid"))
        elif cid in seen_ids:
            issues.append(_issue("format", f"{cp}.id", "duplicate claim id"))
        else:
            seen_ids.add(cid)
        if not isinstance(c.get("statement"), str) or \
                not c.get("statement").strip():
            issues.append(_issue("format", f"{cp}.statement",
                                 "statement must be non-empty"))
        if c.get("proof_goal") not in PROOF_GOALS:
            issues.append(_issue("format", f"{cp}.proof_goal",
                                 "proof_goal enum invalid"))
        work = c.get("work")
        if not isinstance(work, list) or \
                any(w not in WORK_KINDS for w in work):
            issues.append(_issue("format", f"{cp}.work", "work enum invalid"))
        if not isinstance(c.get("source"), str):
            issues.append(_issue("format", f"{cp}.source",
                                 "source must be string"))
        comps = c.get("components")
        if not isinstance(comps, list):
            issues.append(_issue("format", f"{cp}.components",
                                 "components must be array"))
        else:
            for j, comp in enumerate(comps):
                if not isinstance(comp, Mapping) or \
                        not isinstance(comp.get("name"), str) or \
                        not comp.get("name") or \
                        comp.get("origin") not in COMPONENT_ORIGINS:
                    issues.append(_issue("format", f"{cp}.components[{j}]",
                                         "component {name, origin} invalid"))
        cmpv = c.get("comparison")
        if not isinstance(cmpv, Mapping):
            issues.append(_issue("format", f"{cp}.comparison",
                                 "comparison must be object"))
        else:
            for axis in ("data", "metric", "budget"):
                if cmpv.get(axis) not in COMPARISON_VALUES:
                    issues.append(_issue("format", f"{cp}.comparison.{axis}",
                                         "comparison enum invalid"))
        ev = c.get("evidence")
        if not isinstance(ev, list) or any(not isinstance(x, str) for x in ev):
            issues.append(_issue("format", f"{cp}.evidence",
                                 "evidence must be array[string]"))
    pmin = proof_goal_min or (public_contract or {}).get("proof_goal_min")
    if pmin:
        if pmin not in PROOF_GOALS:
            issues.append(_issue("instrument", "proof_goal_min",
                                 "invalid proof_goal_min"))
        else:
            for i, c in enumerate(claims):
                if isinstance(c, Mapping) and c.get("proof_goal") in \
                        PROOF_GOAL_RANK and \
                        PROOF_GOAL_RANK[c["proof_goal"]] < \
                        PROOF_GOAL_RANK[pmin]:
                    issues.append(_issue(
                        "format", f"result_summary.claims[{i}].proof_goal",
                        f"proof_goal below host minimum {pmin}"))
            if pmin == "paper_claim" and not claims:
                issues.append(_issue(
                    "format", "result_summary.claims",
                    "CLAIMS_EMPTY_FOR_PAPER_CLAIM: 未声明主张，复现未验证"))
    for k in ("n_episodes_total", "denominators", "roles", "aggregate",
              "files", "media_bindings", "episodes_total"):
        if k in doc:
            warnings.append(f"ignored self-reported host field: {k}")
    return issues, warnings


def _merge_comparison(decl: Mapping[str, Any] | None,
                      rep: Mapping[str, Any] | None
                      ) -> tuple[dict[str, str], bool]:
    decl = decl if isinstance(decl, Mapping) else {}
    rep = rep if isinstance(rep, Mapping) else {}
    eff = {}
    upgraded = False
    for axis in ("data", "metric", "budget"):
        dv = decl.get(axis) if decl.get(axis) in COMPARISON_VALUES else "unknown"
        rv = rep.get(axis) if rep.get(axis) in COMPARISON_VALUES else "unknown"
        if COMPARISON_RANK[rv] < COMPARISON_RANK[dv]:
            upgraded = True
        eff[axis] = max((dv, rv), key=lambda x: COMPARISON_RANK[x])
    return eff, upgraded


def _merge_components(decl: Any, rep: Any
                      ) -> tuple[list[dict[str, Any]], bool]:
    decl_list = decl if isinstance(decl, list) else []
    rep_list = rep if isinstance(rep, list) else []
    dmap = {c.get("name"): c.get("origin") for c in decl_list
            if isinstance(c, Mapping) and isinstance(c.get("name"), str)}
    rmap = {c.get("name"): c.get("origin") for c in rep_list
            if isinstance(c, Mapping) and isinstance(c.get("name"), str)}
    names = list(dmap.keys()) + [n for n in rmap if n not in dmap]
    out = []
    upgraded = False
    for nm in names:
        if nm in dmap:
            dv = dmap[nm] if dmap[nm] in ORIGIN_RANK else "missing"
            rv = rmap.get(nm)
            if rv not in ORIGIN_RANK:
                rv = "missing"
            if ORIGIN_RANK[rv] < ORIGIN_RANK[dv]:
                upgraded = True
            eff = max((dv, rv), key=lambda x: ORIGIN_RANK[x])
        else:
            rv = rmap.get(nm)
            eff = "missing"
            if rv not in (None, "missing"):
                upgraded = True
        out.append({"name": nm, "origin": eff,
                    "declared_origin": dmap.get(nm),
                    "reported_origin": rmap.get(nm)})
    return out, upgraded


def merge_claim_baseline(baseline: Mapping[str, Any] | None,
                         claims: list[Mapping[str, Any]]) -> dict[str, Any]:
    """design 意见 4：设计声明为基准，求解者只能降级，宿主取较差。"""
    warnings: list[str] = []
    effective: list[dict[str, Any]] = []
    per = (baseline or {}).get("per_claim") if isinstance(baseline, Mapping) \
        else {}
    per = per if isinstance(per, Mapping) else {}
    for c in claims:
        if not isinstance(c, Mapping):
            continue
        cid = c.get("id")
        base_one = per.get(cid) if isinstance(per.get(cid), Mapping) else {}
        decl_cmp = dict((baseline or {}).get("comparison") or {}) \
            if isinstance(baseline, Mapping) else {}
        if "comparison" in base_one and isinstance(base_one["comparison"],
                                                   Mapping):
            decl_cmp.update(base_one["comparison"])
        decl_comps = base_one.get("components") if \
            "components" in base_one else (
                baseline.get("components") if isinstance(baseline, Mapping)
                else [])
        eff_cmp, up_cmp = _merge_comparison(decl_cmp, c.get("comparison"))
        eff_comps, up_comp = _merge_components(decl_comps, c.get("components"))
        if up_cmp or up_comp:
            warnings.append(
                f"claim {cid}: solver reported better than declared baseline; "
                "host kept the worse (declared) value")
        item = dict(c)
        item["declared"] = {
            "comparison": {k: (decl_cmp or {}).get(k, "unknown")
                           for k in ("data", "metric", "budget")},
            "components": [dict(x) for x in (decl_comps or [])
                           if isinstance(x, Mapping)]}
        item["reported"] = {"comparison": c.get("comparison"),
                            "components": c.get("components")}
        item["effective"] = {"comparison": eff_cmp, "components": eff_comps}
        effective.append(item)
    return {"effective_claims": effective, "warnings": warnings,
            "baseline_declared": baseline is not None}


def infer_proof_goal_min(statement: str) -> tuple[str, list[str]]:
    """确定性关键词规则；认不准按较严一档 paper_claim。"""
    s = (statement or "").lower()
    paper_re = re.compile(
        r"复现|重现|复刻|还原|论文|原文|原作|原表|原图|作者源码|复现包|同口径|"
        r"同结果|照做|复做|reproduc|replicat|paper|original paper|"
        r"author.{0,20}(?:code|source)")
    research_re = re.compile(
        r"研究|实验|规律|影响|关系|变化|成功率|失败原因|为什么|如何随|对比|比较|"
        r"分析|评估|测什么|门槛|边界|study|research|experiment|analys|evaluat|"
        r"measur|benchmark|sweep|ablation")
    hits = paper_re.findall(s)
    if hits:
        return "paper_claim", hits
    hits = research_re.findall(s)
    if hits:
        return "research", hits
    if not s.strip():
        return "paper_claim", ["empty_statement_strict"]
    return "functional", []


def qualify_claims(claims: list[Mapping[str, Any]], *,
                   proof_goal_min: str = "functional",
                   baseline: Mapping[str, Any] | None = None,
                   aggregate: Mapping[str, Any] | None = None,
                   host_verified_comparison: bool = False,
                   host_verified_claim_ids: tuple[str, ...] = ()
                   ) -> dict[str, Any]:
    """单一限定语函数（报告/真实结果卡/候选共用）。"""
    merged = merge_claim_baseline(baseline, claims)
    eff_claims = merged["effective_claims"]
    warnings = list(merged["warnings"])
    if proof_goal_min == "paper_claim" and not claims:
        return {"text": "未声明主张，复现未验证", "tags": ["paper_claim",
                                                         "unverified"],
                "allowed_reproduction_claim": False, "claims": [],
                "warnings": warnings}
    ind = {}
    if isinstance(aggregate, Mapping):
        ind = aggregate.get("independent_rerun") or {}
    ind_ok = bool(ind.get("present") and ind.get("consistent") is True)
    sentences: list[str] = []
    tags: list[str] = []
    allowed_repro = False
    for c in eff_claims:
        cid = c.get("id")
        pg = c.get("proof_goal")
        if pg == "research":
            sentences.append("研究结论：本单为研究结论，不构成复现主张。")
            tags.append("research")
            continue
        if pg == "functional":
            sentences.append("功能演示结果：本单不构成复现主张。")
            tags.append("functional")
            continue
        eff = c.get("effective") or {}
        cmpv = eff.get("comparison") or {}
        comps = eff.get("components") or []
        if any(cmpv.get(a) != "same" for a in ("data", "metric", "budget")):
            sentences.append(
                "对照条件不一致（data=%s, metric=%s, budget=%s），不构成复现。" %
                (cmpv.get("data"), cmpv.get("metric"), cmpv.get("budget")))
            tags.append("paper_claim_not_same")
        elif any(x.get("origin") in ("missing", "unknown") for x in comps):
            bad = [x.get("name") for x in comps
                   if x.get("origin") in ("missing", "unknown")]
            sentences.append("未验证：组件来源缺失或未知（%s）。" %
                             ", ".join(str(x) for x in bad))
            tags.append("paper_claim_unverified")
        elif any(x.get("origin") in ("independent", "substitute")
                 for x in comps):
            if ind_ok:
                sentences.append(
                    "以独立实现复现了该项结果（不等于恢复作者源码）。")
                tags.append("paper_claim_reproduced_independent")
                allowed_repro = True
            else:
                sentences.append(
                    "以独立/替代实现实现，但独立复跑未验证或不一致，"
                    "不宣称复现。")
                tags.append("paper_claim_independent_unverified")
        else:
            sentences.append("对照条件一致，可复现该项结果。")
            tags.append("paper_claim_reproduced")
            allowed_repro = True
        verified = host_verified_comparison or cid in host_verified_claim_ids
        if not verified:
            sentences.append("注：对照条件与组件来源为设计会话声明，"
                             "宿主未独立核实。")
    seen = set()
    uniq = [s for s in sentences if not (s in seen or seen.add(s))]
    return {"text": " ".join(uniq), "tags": tags,
            "allowed_reproduction_claim": allowed_repro,
            "claims": eff_claims, "warnings": warnings}


def allowed_verifier_fields(public_contract: Mapping[str, Any] | None
                            ) -> set[str]:
    base = {
        "episodes.episode_id", "episodes.condition", "episodes.outcome",
        "episodes.measurements[].name", "episodes.measurements[].value",
        "episodes.measurements[].unit", "episodes.measurements[].source",
        "episodes.media[]", "episodes.sampled_at", "episodes.rerun_of",
        "result_summary.schema", "result_summary.answer",
        "result_summary.limits", "result_summary.unknowns",
        "result_summary.rerun_entry", "result_summary.media[].kind",
        "result_summary.media[].path", "result_summary.media[].caption",
        "result_summary.media[].what_it_shows",
        "result_summary.candidates[].id",
        "result_summary.candidates[].title",
        "result_summary.candidates[].problem",
        "result_summary.candidates[].approach",
        "result_summary.candidates[].applicable_conditions",
        "result_summary.candidates[].failed_attempts",
        "result_summary.candidates[].limitations",
        "result_summary.candidates[].content",
        "result_summary.candidates[].entry",
        "result_summary.candidates[].files[]",
        "result_summary.kb_usage[].source_id",
        "result_summary.kb_usage[].used",
        "result_summary.kb_usage[].how",
        "result_summary.claims[].id", "result_summary.claims[].statement",
        "result_summary.claims[].proof_goal", "result_summary.claims[].work",
        "result_summary.claims[].source",
        "result_summary.claims[].components[].name",
        "result_summary.claims[].components[].origin",
        "result_summary.claims[].comparison.data",
        "result_summary.claims[].comparison.metric",
        "result_summary.claims[].comparison.budget",
        "result_summary.claims[].evidence",
        "aggregate.episode_plan_check", "aggregate.conditions",
        "aggregate.denominators", "aggregate.episode_plan_check.ok",
        "episode_plan.conditions", "episode_plan.required_measurements",
    }
    body = public_contract or {}
    if isinstance(body.get("public_contract"), Mapping) and \
            "episode_plan" not in body:
        body = body["public_contract"]
    for f in body.get("extra_fields") or []:
        if isinstance(f, Mapping) and isinstance(f.get("path"), str):
            base.add(f["path"])
    plan = body.get("episode_plan") if isinstance(body, Mapping) else None
    if isinstance(plan, Mapping):
        for req in plan.get("required_measurements") or []:
            if isinstance(req, Mapping) and isinstance(req.get("name"), str):
                base.add(f"episodes.measurements[].{req['name']}")
    return base


def classify_verifier_checks(
        checks: list[Mapping[str, Any]],
        public_contract: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """按 §3.2 分类 checks；缺分类/format 缺 field/未声明字段 → instrument。"""
    allowed = allowed_verifier_fields(public_contract)
    out: list[dict[str, Any]] = []
    for c in checks:
        if not isinstance(c, Mapping):
            out.append({"class": "instrument", "check_id": None,
                        "reason": "check_not_object"})
            continue
        cid = c.get("id")
        cat = c.get("category")
        if cat not in ("format", "observation", "target"):
            out.append({"class": "instrument", "check_id": cid,
                        "reason": "missing_or_invalid_category",
                        "category": cat})
            continue
        if cat == "format":
            field = c.get("field")
            if not isinstance(field, str) or not field.strip():
                out.append({"class": "instrument", "check_id": cid,
                            "reason": "format_check_missing_field"})
                continue
            if field not in allowed:
                out.append({"class": "instrument", "check_id": cid,
                            "reason": "format_field_not_declared",
                            "field": field})
                continue
        out.append({"class": cat, "check_id": cid,
                    "ok": bool(c.get("ok")),
                    "field": c.get("field")})
    return out


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_aggregate(workspace: "str | Path", *,
                    task_id: str = "",
                    public_contract: Mapping[str, Any] | None = None,
                    host_runs: list[Mapping[str, Any]] | None = None,
                    proof_goal_min: str | None = None,
                    require_candidates: bool = True) -> dict[str, Any]:
    """宿主汇总：读工作区原件，产出 derived/aggregate.json 结构与 issues。"""
    ws = Path(workspace)
    issues: list[dict[str, Any]] = []
    warnings: list[str] = []
    files: list[dict[str, Any]] = []
    body = public_contract or {}
    if isinstance(body.get("public_contract"), Mapping) and \
            "episode_plan" not in body:
        body = body["public_contract"]
    rec_path = ws / "records" / "episodes.jsonl"
    records: list[Any] = []
    if not rec_path.is_file():
        issues.append(_issue("format", "records/episodes.jsonl",
                             "records/episodes.jsonl missing"))
    else:
        try:
            text = rec_path.read_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            text = ""
            issues.append(_issue("format", "records/episodes.jsonl",
                                 f"unreadable: {exc}"))
        for ln, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError as exc:
                issues.append(_issue("format", f"records/episodes.jsonl[{ln}]",
                                     f"invalid JSON: {exc}"))
                continue
            records.append(rec)
        raw = rec_path.read_bytes()
        files.append({"path": "records/episodes.jsonl",
                      "sha256": _sha256_bytes(raw), "bytes": len(raw),
                      "role": "records"})
    issues.extend(validate_episode_records(records))
    rec_by_id: dict[str, Mapping[str, Any]] = {}
    for rec in records:
        if isinstance(rec, Mapping) and isinstance(rec.get("episode_id"), str):
            rec_by_id.setdefault(rec["episode_id"], rec)
    normalized: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        if "role" in rec:
            warnings.append(
                f"ignored solver-reported role for episode "
                f"{rec.get('episode_id')}")
        if rec.get("rerun_of") is not None:
            ro = rec.get("rerun_of")
            target = rec_by_id.get(ro) if isinstance(ro, str) else None
            valid = bool(
                target is not None and target.get("rerun_of") is None and
                isinstance(rec.get("condition"), Mapping) and
                isinstance(target.get("condition"), Mapping) and
                condition_key(rec["condition"]) ==
                condition_key(target["condition"]))
            role = "solver_rerun" if valid else "invalid"
        else:
            role = "main"
        norm = {k: rec.get(k) for k in (
            "episode_id", "condition", "outcome", "measurements", "media",
            "sampled_at", "rerun_of")}
        norm["role"] = role
        normalized.append(norm)
    host_norm: list[dict[str, Any]] = []
    for hr in host_runs or []:
        if not isinstance(hr, Mapping):
            issues.append(_issue("instrument", "host_runs",
                                 "host run entry must be object"))
            continue
        hrole = hr.get("role")
        if hrole not in ("independent_rerun", "hidden"):
            issues.append(_issue("instrument", "host_runs",
                                 "host run role must be independent_rerun|hidden"))
            continue
        recs = hr.get("records")
        if recs is None and isinstance(hr.get("episode"), Mapping):
            recs = [hr["episode"]]
        if not isinstance(recs, list):
            issues.append(_issue("instrument", "host_runs",
                                 "host run records must be array"))
            continue
        for rec in recs:
            if not isinstance(rec, Mapping):
                issues.append(_issue("instrument", "host_runs",
                                     "host record must be object"))
                continue
            norm = {k: rec.get(k) for k in (
                "episode_id", "condition", "outcome", "measurements",
                "media", "sampled_at", "rerun_of")}
            norm["role"] = hrole
            host_norm.append(norm)
    all_norm = normalized + host_norm
    seen_ids: dict[str, int] = {}
    for n in all_norm:
        eid = n.get("episode_id")
        if isinstance(eid, str):
            seen_ids[eid] = seen_ids.get(eid, 0) + 1
    for eid, cnt in seen_ids.items():
        if cnt > 1:
            issues.append(_issue("format", "episode_id",
                                 f"duplicate episode_id across sources: {eid}"))
    main_norm = [n for n in normalized if n["role"] == "main"]
    srerun_norm = [n for n in normalized if n["role"] == "solver_rerun"]
    plan = body.get("episode_plan") if isinstance(body, Mapping) else None
    if public_contract is None:
        plan_check = {"ok": None, "issues": [], "missing_cells": [],
                      "extra_cells": [], "count_errors": [],
                      "missing_measurements": [], "unit_errors": [],
                      "no_episodes_ok": None}
    elif plan is None:
        plan_check = {"ok": False, "issues": [
            _issue("instrument", "public_contract.episode_plan",
                   "episode_plan missing from public_contract")],
            "missing_cells": [], "extra_cells": [], "count_errors": [],
            "missing_measurements": [], "unit_errors": [],
            "no_episodes_ok": None}
        issues.extend(plan_check["issues"])
    else:
        plan_check = validate_episode_plan_against_records(main_norm, plan)
        issues.extend(plan_check["issues"])
        if plan.get("no_episodes") is True:
            note = ws / "records" / "NO_EPISODES.md"
            if not note.is_file() or not note.read_text(
                    encoding="utf-8", errors="replace").strip():
                issues.append(_issue(
                    "format", "records/NO_EPISODES.md",
                    "no_episodes task requires non-empty NO_EPISODES.md"))
                plan_check["ok"] = False
    sum_path = ws / "result_summary.json"
    summary_doc: Any = None
    if not sum_path.is_file():
        issues.append(_issue("format", "result_summary.json",
                             "result_summary.json missing"))
    else:
        try:
            summary_doc = json.loads(sum_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            issues.append(_issue("format", "result_summary.json",
                                 f"invalid JSON: {exc}"))
        raw = sum_path.read_bytes()
        files.append({"path": "result_summary.json",
                      "sha256": _sha256_bytes(raw), "bytes": len(raw),
                      "role": "summary"})
    if summary_doc is not None:
        s_issues, s_warns = validate_result_summary_v2(
            summary_doc, body, proof_goal_min=proof_goal_min,
            require_candidates=require_candidates)
        issues.extend(s_issues)
        warnings.extend(s_warns)
    bindings: dict[str, list[str]] = {}

    def add_media(eid: str, rel: Any, path_base: str) -> None:
        if not isinstance(rel, str):
            return
        if not _rel_path_ok(rel):
            issues.append(_issue("format", f"{path_base}.media",
                                 f"unsafe media path {rel!r}"))
            return
        p = ws / rel
        if not p.is_file() or p.is_symlink():
            issues.append(_issue("observation", f"episode:{eid}.media",
                                 f"media missing or symlink: {rel}"))
            return
        bindings.setdefault(rel, [])
        if eid not in bindings[rel]:
            bindings[rel].append(eid)
        raw = p.read_bytes()
        files.append({"path": rel, "sha256": _sha256_bytes(raw),
                      "bytes": len(raw), "role": "media"})

    for n in all_norm:
        for rel in n.get("media") or []:
            add_media(str(n.get("episode_id")), rel,
                      f"episode:{n.get('episode_id')}")
    if isinstance(summary_doc, Mapping):
        for i, m in enumerate(summary_doc.get("media") or []):
            if isinstance(m, Mapping) and isinstance(m.get("path"), str):
                rel = m["path"]
                if not _rel_path_ok(rel):
                    continue
                p = ws / rel
                if not p.is_file() or p.is_symlink():
                    issues.append(_issue(
                        "observation", f"result_summary.media[{i}]",
                        f"media missing or symlink: {rel}"))
                else:
                    raw = p.read_bytes()
                    files.append({"path": rel, "sha256": _sha256_bytes(raw),
                                  "bytes": len(raw), "role": "media"})
        for i, c in enumerate(summary_doc.get("candidates") or []):
            if not isinstance(c, Mapping):
                continue
            cl = list(c.get("files") or []) + (
                [c.get("entry")] if c.get("entry") else [])
            for rel in cl:
                if not isinstance(rel, str) or not _rel_path_ok(rel):
                    continue
                p = ws / rel
                if not p.is_file() or p.is_symlink():
                    issues.append(_issue(
                        "format", f"result_summary.candidates[{i}].files",
                        f"candidate file missing or symlink: {rel}"))
                else:
                    raw = p.read_bytes()
                    files.append({"path": rel, "sha256": _sha256_bytes(raw),
                                  "bytes": len(raw), "role": "candidate"})
    media_bindings = []
    for rel, eids in sorted(bindings.items()):
        p = ws / rel
        media_bindings.append({"path": rel, "episode_ids": eids,
                               "sha256": _sha256_bytes(p.read_bytes()),
                               "exists": True})
        if len(eids) > 1:
            issues.append(_issue(
                "observation", f"media:{rel}",
                f"media bound to multiple episodes: {eids}"))
    groups: dict[str, list[dict[str, Any]]] = {}
    for n in main_norm:
        ck = condition_key(n.get("condition") or {})
        groups.setdefault(ck, []).append(n)
    conditions = []
    per_cond: dict[str, int] = {}
    for ck in sorted(groups):
        recs = groups[ck]
        by_role: dict[str, int] = {}
        for n in all_norm:
            if condition_key(n.get("condition") or {}) == ck:
                by_role[n["role"]] = by_role.get(n["role"], 0) + 1
        conditions.append({
            "key": recs[0].get("condition") or {},
            "n": len(recs), "denominator": len(recs),
            "n_success": sum(1 for r in recs if r.get("outcome") == "success"),
            "n_failure": sum(1 for r in recs if r.get("outcome") == "failure"),
            "n_unknown": sum(1 for r in recs if r.get("outcome") == "unknown"),
            "by_role": by_role,
        })
        per_cond[ck] = len(recs)
    rerun_mismatches = []
    for n in srerun_norm:
        target = rec_by_id.get(str(n.get("rerun_of")))
        if target is not None and target.get("outcome") != n.get("outcome"):
            rerun_mismatches.append({
                "rerun_id": n.get("episode_id"),
                "rerun_of": n.get("rerun_of"),
                "main_outcome": target.get("outcome"),
                "rerun_outcome": n.get("outcome")})
    ind_recs = [n for n in host_norm if n["role"] == "independent_rerun"]
    ind_mismatches = []
    ind_bound = True
    for n in ind_recs:
        ro = n.get("rerun_of")
        target = rec_by_id.get(str(ro)) if isinstance(ro, str) else None
        if target is None:
            ind_bound = False
            continue
        if target.get("outcome") != n.get("outcome"):
            ind_mismatches.append({
                "rerun_id": n.get("episode_id"), "rerun_of": ro,
                "main_outcome": target.get("outcome"),
                "rerun_outcome": n.get("outcome")})
    independent = {
        "present": bool(ind_recs), "n": len(ind_recs),
        "consistent": bool(ind_recs and ind_bound and not ind_mismatches),
        "mismatches": ind_mismatches,
    }
    roles = {
        "main": len(main_norm),
        "solver_rerun": len(srerun_norm),
        "independent_rerun": len(ind_recs),
        "hidden": len(host_norm) - len(ind_recs),
    }
    invalid_n = sum(1 for n in normalized if n["role"] == "invalid")
    if invalid_n:
        roles["invalid"] = invalid_n
    return {
        "schema": AGGREGATE_SCHEMA,
        "task_id": task_id,
        "delivery_format_version": DELIVERY_FORMAT_VERSION,
        "n_episodes_total": len(main_norm),
        "n_records_total": len(all_norm),
        "roles": roles,
        "conditions": conditions,
        "denominators": {
            "overall_main": len(main_norm),
            "per_condition_main": per_cond,
            "solver_rerun": len(srerun_norm),
            "independent_rerun": len(ind_recs),
            "hidden": len(host_norm) - len(ind_recs)},
        "episode_plan_check": plan_check,
        "rerun_mismatches": rerun_mismatches,
        "independent_rerun": independent,
        "files": files,
        "media_bindings": media_bindings,
        "episodes": all_norm,
        "extra_fields_declared": list(body.get("extra_fields") or [])
        if isinstance(body, Mapping) else [],
        "warnings": warnings,
        "issues": issues,
    }


def aggregate_issues(aggregate: Mapping[str, Any], cls: str) -> list[Any]:
    return [x for x in (aggregate.get("issues") or [])
            if isinstance(x, Mapping) and x.get("class") == cls]


def render_solve_format_text() -> str:
    ep = "\n".join(f"  - `{n}`: {t}" + ("" if r else "（可选）")
                   for n, t, r in DELIVERY_FORMAT["episode_fields"])
    sf = "\n".join(f"  - `{n}`: {t}" for n, t, _ in
                   DELIVERY_FORMAT["summary_fields"])
    cf = "\n".join(f"  - `{n}`: {t}" for n, t, _ in
                   DELIVERY_FORMAT["claim_fields"])
    return f"""【交付格式 v{DELIVERY_FORMAT_VERSION}（由 result_schema 定义生成）】
1) `records/episodes.jsonl`：一行一回合的观测记录，只写观测不写统计：
{ep}
   无回合概念的任务必须为空文件并写非空 `records/NO_EPISODES.md` 说明原因。
2) `result_summary.json`（schema=`{RESULT_SUMMARY_SCHEMA_V2}`）：
{sf}
   `claims[]` 每项：
{cf}
3) 设计会话可在 PUBLIC_CONTRACT.json 声明 `episode_plan`（各条件格主回合数
   `n_main` 与必需测量 `name+unit`）、`extra_fields`（{DELIVERY_FORMAT['extra_fields_item']}）
   和 `claim_baseline`（comparison/components 的设计基准）；求解者只能按公开定义
   与声明字段填写，不得自报总数/分母/角色/哈希/aggregate 等宿主字段（写了会被忽略
   并记提示）；comparison/components 只能降级不能抬高。
4) 全部路径相对 /work；媒体须真实文件且不得越界/符号链接；测量必须带 unit 与
   source，缺了宿主不补不推断。完成前运行 `python -I input/selfcheck.py` 自查，
   一次修完全部公开可见格式错误。"""


def render_result_schema_text() -> str:
    return f"""# result_summary.json 契约（宿主统一交付格式 v{DELIVERY_FORMAT_VERSION}）
- `result_summary.json` 顶层 `schema` 必须为 `{RESULT_SUMMARY_SCHEMA_V2}`；`answer` 非空；
  `limits`/`unknowns` 为字符串数组；`rerun_entry` 为相对 /work 命令或空串。
- `media[]` 每项 `kind=image|video`、`path` 相对 /work、`caption`、`what_it_shows`；
  路径不得绝对/`..`/越界/符号链接，缺失或错绑按观测错误拒绝。
- `candidates[].id` 仅允许 `[A-Za-z0-9_.-]`，长度 1–48 字符；`files[]`/`entry` 必须
  是 /work 内真实常规文件（相对路径、不越界）；`content` 为完整知识正文。
- `claims[]` 每项：`id/statement/proof_goal(functional|research|paper_claim)/
  work(adaptation|research|implementation 可多选)/source/components[{{name,origin}}]/
  comparison{{data,metric,budget}}/evidence[]`；`proof_goal` 不得低于宿主下限；
  comparison/components 以公开契约 `claim_baseline` 为设计声明基准，求解者只能降级。
- `records/episodes.jsonl` 一行一回合：`episode_id/condition/outcome(success|failure|
  unknown)/measurements[{{name,value,unit,source}}]/media[]/sampled_at(ISO8601 Z)`；
  可选 `rerun_of=<主 episode_id>`（须存在且条件相同，记为求解者复跑，不进主分母）。
  无回合任务写空文件 + 非空 `records/NO_EPISODES.md`。
- `episode_plan`（公开契约声明冻结）指定各条件格主回合数与必需测量 name+unit，宿主
  据此核缺格/缺数/错单位；`extra_fields`（{{path,type,unit,required,example,formula?,
  tolerance?,denominator?}}）声明专属字段；未声明字段验收器不得读取。
- 宿主产出 `derived/aggregate.json`（只读挂载）：回合数、各格分母、角色（主/求解者
  复跑/独立复跑/隐藏，宿主指定，求解者自报无效）、文件 sha256 与媒体绑定。
- 自检：`python -I input/selfcheck.py`（单文件标准库，可在空目录独立运行），一次列出
  全部公开可修复的格式/回合/分母/引用/单位错误；检查通过不等于科学通过。"""


SELFCHECK_SPEC = {
    "version": DELIVERY_FORMAT_VERSION,
    "schema": RESULT_SUMMARY_SCHEMA_V2,
    "outcomes": list(OUTCOMES),
    "proof_goals": list(PROOF_GOALS),
    "work_kinds": list(WORK_KINDS),
    "origins": list(COMPONENT_ORIGINS),
    "comparison": list(COMPARISON_VALUES),
    "media_kinds": list(MEDIA_KINDS),
    "extra_types": list(EXTRA_FIELD_TYPES),
    "candidate_id_re": CANDIDATE_ID_RE.pattern,
    "utc_iso_re": UTC_ISO_RE.pattern,
}


SELFCHECK_TEMPLATE = r'''#!/usr/bin/env python3
# SimPraxis delivery self-check (generated from result_schema definition).
# stdlib-only; run: python -I selfcheck.py [workspace] [--contract path]
import json
import math
import re
import sys
from pathlib import Path

SPEC = __SPEC_PY__
ERRS = []


def err(path, msg):
    ERRS.append("%s: %s" % (path, msg))


def rel_ok(rel):
    if not isinstance(rel, str) or not rel.strip() or rel.startswith("/"):
        return False
    return ".." not in Path(rel).parts


def valid_cond(cond):
    if not isinstance(cond, dict):
        return False
    for k, v in cond.items():
        if not isinstance(k, str) or not k:
            return False
        if isinstance(v, bool) or isinstance(v, (str, int, float)):
            if isinstance(v, float) and not math.isfinite(v):
                return False
        else:
            return False
    return True


def ckey(cond):
    return json.dumps(dict(cond), sort_keys=True, separators=(",", ":"))


def check_measurements(meas, base):
    if not isinstance(meas, list):
        err(base, "measurements must be array")
        return
    for i, m in enumerate(meas):
        mp = "%s[%d]" % (base, i)
        if not isinstance(m, dict):
            err(mp, "must be object")
            continue
        for k in ("name", "value", "unit", "source"):
            if k not in m:
                err("%s.%s" % (mp, k), "missing key")
        if not isinstance(m.get("name"), str) or not m["name"].strip():
            err(mp + ".name", "invalid")
        v = m.get("value")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or \
                not math.isfinite(float(v)):
            err(mp + ".value", "must be finite number")
        if not isinstance(m.get("unit"), str) or not m["unit"].strip():
            err(mp + ".unit", "invalid")
        if not isinstance(m.get("source"), str) or not m["source"].strip():
            err(mp + ".source", "invalid")


def load_records(ws):
    p = ws / "records" / "episodes.jsonl"
    recs = []
    if not p.is_file():
        err("records/episodes.jsonl", "file missing")
        return recs
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError as e:
            err("records/episodes.jsonl[%d]" % ln, "invalid JSON: %s" % e)
            continue
        if isinstance(r, dict):
            recs.append(r)
        else:
            err("records/episodes.jsonl[%d]" % ln, "must be object")
    ids = {}
    for i, r in enumerate(recs):
        b = "records/episodes.jsonl[%d]" % i
        eid = r.get("episode_id")
        if not isinstance(eid, str) or not eid.strip():
            err(b + ".episode_id", "invalid id")
        elif eid in ids:
            err(b + ".episode_id", "duplicate id %s" % eid)
        else:
            ids[eid] = r
        if not valid_cond(r.get("condition")):
            err(b + ".condition", "condition must be flat scalar object")
        if r.get("outcome") not in SPEC["outcomes"]:
            err(b + ".outcome", "outcome enum invalid")
        check_measurements(r.get("measurements"), b + ".measurements")
        media = r.get("media")
        if not isinstance(media, list):
            err(b + ".media", "must be array")
        else:
            for j, m in enumerate(media):
                if not rel_ok(m):
                    err("%s.media[%d]" % (b, j), "media path must be relative")
                elif not (ws / m).is_file() or (ws / m).is_symlink():
                    err("%s.media[%d]" % (b, j), "media missing: %s" % m)
        if not isinstance(r.get("sampled_at"), str) or \
                re.match(SPEC["utc_iso_re"], r["sampled_at"]) is None:
            err(b + ".sampled_at", "sampled_at must be ISO8601 UTC ...Z")
        ro = r.get("rerun_of")
        if ro is not None:
            t = ids.get(ro) if isinstance(ro, str) else None
            if not isinstance(ro, str) or not ro.strip():
                err(b + ".rerun_of", "must be non-empty string or null")
            elif t is None:
                err(b + ".rerun_of", "references missing episode %s" % ro)
            elif t.get("rerun_of") is not None:
                err(b + ".rerun_of", "must reference a main episode")
            elif valid_cond(r.get("condition")) and \
                    valid_cond(t.get("condition")) and \
                    ckey(r["condition"]) != ckey(t["condition"]):
                err(b + ".rerun_of", "condition differs from main episode")
    return recs


def check_plan(ws, recs, body):
    if "episode_plan" not in body:
        err("public_contract.episode_plan", "missing from public contract")
        return
    plan = body.get("episode_plan")
    if not isinstance(plan, dict):
        err("episode_plan", "must be object")
        return
    if plan.get("no_episodes") is True:
        note = ws / "records" / "NO_EPISODES.md"
        if not note.is_file() or not note.read_text(
                encoding="utf-8", errors="replace").strip():
            err("records/NO_EPISODES.md", "no_episodes requires reason file")
        if recs:
            err("records/episodes.jsonl", "no_episodes plan but records exist")
        return
    if plan.get("no_episodes") is not False:
        err("episode_plan.no_episodes", "must be bool")
        return
    conds = plan.get("conditions")
    reqs = plan.get("required_measurements")
    if not isinstance(conds, list) or not conds or \
            not isinstance(reqs, list) or not reqs:
        err("episode_plan", "conditions/required_measurements invalid")
        return
    expected = {}
    for c in conds:
        if isinstance(c, dict) and valid_cond(c.get("key")) and \
                isinstance(c.get("n_main"), int) and \
                not isinstance(c.get("n_main"), bool) and c["n_main"] >= 1:
            expected[ckey(c["key"])] = c
        else:
            err("episode_plan.conditions", "invalid cell declaration")
    main = [r for r in recs if r.get("rerun_of") is None]
    groups = {}
    for r in main:
        if valid_cond(r.get("condition")):
            groups.setdefault(ckey(r["condition"]), []).append(r)
    for ck, c in expected.items():
        got = groups.get(ck, [])
        if len(got) != c["n_main"]:
            err("episode_plan", "cell %s expects %d main episodes, found %d" %
                (ck, c["n_main"], len(got)))
        for r in got:
            eid = r.get("episode_id")
            ms = r.get("measurements") if isinstance(
                r.get("measurements"), list) else []
            by = {}
            for m in ms:
                if isinstance(m, dict) and isinstance(m.get("name"), str):
                    by.setdefault(m["name"], []).append(m.get("unit"))
            for req in reqs:
                if isinstance(req, dict):
                    nm, unit = req.get("name"), req.get("unit")
                    if nm not in by:
                        err("episode:%s.measurements" % eid,
                            "required measurement missing: %s" % nm)
                    elif any(u != unit for u in by[nm]):
                        err("episode:%s.measurements.%s" % (eid, nm),
                            "unit mismatch expected %s got %s" %
                            (unit, by[nm]))
    for ck in groups:
        if ck not in expected:
            err("episode_plan", "undeclared condition cell %s" % ck)


def check_summary(ws, contract, body):
    p = ws / "result_summary.json"
    if not p.is_file():
        err("result_summary.json", "file missing")
        return
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        err("result_summary.json", "invalid JSON: %s" % e)
        return
    if not isinstance(d, dict):
        err("result_summary.json", "must be object")
        return
    if d.get("schema") != SPEC["schema"]:
        err("result_summary.schema", "must be %s" % SPEC["schema"])
    if not isinstance(d.get("answer"), str) or not d["answer"].strip():
        err("result_summary.answer", "must be non-empty string")
    for k in ("limits", "unknowns"):
        if not isinstance(d.get(k), list) or \
                any(not isinstance(x, str) for x in d.get(k)):
            err("result_summary." + k, "must be array[string]")
    if not isinstance(d.get("rerun_entry"), str):
        err("result_summary.rerun_entry", "must be string")
    media = d.get("media")
    if not isinstance(media, list):
        err("result_summary.media", "must be array")
    else:
        for i, m in enumerate(media):
            bp = "result_summary.media[%d]" % i
            if not isinstance(m, dict):
                err(bp, "must be object")
                continue
            if m.get("kind") not in SPEC["media_kinds"]:
                err(bp + ".kind", "invalid kind")
            if not rel_ok(m.get("path")):
                err(bp + ".path", "must be relative")
            elif not (ws / m["path"]).is_file() or \
                    (ws / m["path"]).is_symlink():
                err(bp + ".path", "media missing: %s" % m["path"])
            for k in ("caption", "what_it_shows"):
                if not isinstance(m.get(k), str):
                    err(bp + "." + k, "must be string")
    cands = d.get("candidates")
    if not isinstance(cands, list):
        err("result_summary.candidates", "must be array")
    else:
        seen = set()
        for i, c in enumerate(cands):
            bp = "result_summary.candidates[%d]" % i
            if not isinstance(c, dict):
                err(bp, "must be object")
                continue
            cid = c.get("id")
            if not isinstance(cid, str) or \
                    re.match(SPEC["candidate_id_re"], cid) is None:
                err(bp + ".id", "invalid id (1-48 [A-Za-z0-9_.-])")
            elif cid in seen:
                err(bp + ".id", "duplicate id")
            else:
                seen.add(cid)
            for k in ("title", "problem", "approach", "applicable_conditions",
                      "failed_attempts", "limitations", "content"):
                if not isinstance(c.get(k), str):
                    err(bp + "." + k, "must be string")
            if isinstance(c.get("content"), str) and not c["content"].strip():
                err(bp + ".content", "must be non-empty")
            files = c.get("files", [])
            if not isinstance(files, list):
                err(bp + ".files", "must be array")
                files = []
            if c.get("entry"):
                files = list(files) + [c["entry"]]
            for rel in files:
                if not rel_ok(rel):
                    err(bp + ".files", "unsafe path %r" % (rel,))
                elif not (ws / rel).is_file() or (ws / rel).is_symlink():
                    err(bp + ".files", "file missing: %s" % rel)
    kb = d.get("kb_usage")
    if not isinstance(kb, list):
        err("result_summary.kb_usage", "must be array")
    else:
        for i, u in enumerate(kb):
            bp = "result_summary.kb_usage[%d]" % i
            if not isinstance(u, dict):
                err(bp, "must be object")
                continue
            if not isinstance(u.get("source_id"), str) or \
                    not u.get("source_id", "").strip():
                err(bp + ".source_id", "invalid")
            if not isinstance(u.get("used"), bool):
                err(bp + ".used", "must be bool")
            if not isinstance(u.get("how"), str):
                err(bp + ".how", "must be string")
    claims = d.get("claims")
    if not isinstance(claims, list):
        err("result_summary.claims", "must be array")
        claims = []
    seen = set()
    pmin = contract.get("proof_goal_min") if isinstance(contract, dict) else None
    if pmin is None and isinstance(body, dict):
        pmin = body.get("proof_goal_min")
    order = {g: i for i, g in enumerate(SPEC["proof_goals"])}
    for i, c in enumerate(claims):
        bp = "result_summary.claims[%d]" % i
        if not isinstance(c, dict):
            err(bp, "must be object")
            continue
        cid = c.get("id")
        if not isinstance(cid, str) or not cid.strip():
            err(bp + ".id", "invalid")
        elif cid in seen:
            err(bp + ".id", "duplicate")
        else:
            seen.add(cid)
        if not isinstance(c.get("statement"), str) or not c["statement"].strip():
            err(bp + ".statement", "must be non-empty")
        if c.get("proof_goal") not in SPEC["proof_goals"]:
            err(bp + ".proof_goal", "enum invalid")
        elif pmin in order and order[c["proof_goal"]] < order[pmin]:
            err(bp + ".proof_goal", "below host minimum %s" % pmin)
        work = c.get("work")
        if not isinstance(work, list) or \
                any(w not in SPEC["work_kinds"] for w in work):
            err(bp + ".work", "enum invalid")
        if not isinstance(c.get("source"), str):
            err(bp + ".source", "must be string")
        comps = c.get("components")
        if not isinstance(comps, list):
            err(bp + ".components", "must be array")
        else:
            for j, comp in enumerate(comps):
                if not isinstance(comp, dict) or \
                        not isinstance(comp.get("name"), str) or \
                        not comp.get("name") or \
                        comp.get("origin") not in SPEC["origins"]:
                    err("%s.components[%d]" % (bp, j), "invalid")
        cmpv = c.get("comparison")
        if not isinstance(cmpv, dict):
            err(bp + ".comparison", "must be object")
        else:
            for axis in ("data", "metric", "budget"):
                if cmpv.get(axis) not in SPEC["comparison"]:
                    err("%s.comparison.%s" % (bp, axis), "enum invalid")
        ev = c.get("evidence")
        if not isinstance(ev, list) or any(not isinstance(x, str) for x in ev):
            err(bp + ".evidence", "must be array[string]")
    if pmin == "paper_claim" and not claims:
        err("result_summary.claims",
            "CLAIMS_EMPTY_FOR_PAPER_CLAIM: 未声明主张，复现未验证")


def main():
    args = sys.argv[1:]
    ws_arg, contract_path, i = ".", None, 0
    while i < len(args):
        if args[i] == "--contract" and i + 1 < len(args):
            contract_path, i = args[i + 1], i + 2
        else:
            ws_arg, i = args[i], i + 1
    ws = Path(ws_arg)
    contract, body = {}, {}
    cp = Path(contract_path) if contract_path else (
        ws / "input" / "PUBLIC_CONTRACT.json")
    if cp.is_file():
        try:
            contract = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(contract, dict):
                body = contract.get("public_contract", contract)
                if not isinstance(body, dict):
                    body = contract
        except ValueError as e:
            err("contract", "invalid JSON: %s" % e)
    elif contract_path:
        err("contract", "file missing: %s" % cp)
    recs = load_records(ws)
    check_plan(ws, recs, body)
    check_summary(ws, contract, body)
    if ERRS:
        for e in ERRS:
            print("FORMAT ERROR: " + e)
        print("FORMAT CHECK FAILED: %d issue(s)" % len(ERRS))
        return 1
    print("FORMAT OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def render_selfcheck_script() -> str:
    """生成可单文件复制、`python -I` 在空目录运行的标准库自检脚本。"""
    return SELFCHECK_TEMPLATE.replace("__SPEC_PY__", repr(SELFCHECK_SPEC))
