"""C 批统一交付格式 v2 的单一定义、表驱动校验与自检 CLI（stdlib-only）。

字段名/类型/枚举/必需性/说明只在 FIELD 表写一次；render_* 与 validate_* 都读它。
模块只用标准库、无包内依赖：复制本文件为 input/selfcheck.py 后
`python -I selfcheck.py` 以 __main__ 运行同一批校验函数；宿主汇总/限定语在
delivery_host.py，不在复制件中。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

DELIVERY_FORMAT_VERSION = 2
RESULT_SUMMARY_SCHEMA_V2 = "simpraxis.product.result_summary.v2"
AGGREGATE_SCHEMA = "simpraxis.product.aggregate.v1"
OUTCOMES = ("success", "failure", "unknown")
PROOF_GOALS = ("functional", "research", "paper_claim")
WORK_KINDS = ("adaptation", "research", "implementation")
COMPONENT_ORIGINS = ("upstream", "modified", "independent", "substitute",
                     "missing")
COMPARISON_VALUES = ("same", "different", "unknown")
MEDIA_KINDS = ("image", "video")
EXTRA_FIELD_TYPES = ("string", "number", "integer", "boolean", "array",
                     "object")
CANDIDATE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,48}$")
UTC_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")


def _f(name, typ, required=True, *, enum=None, item=None, desc="", **kw):
    d = {"name": name, "type": typ, "required": required, "enum": enum,
         "item": item, "desc": desc}
    d.update(kw)
    return d


# ---- 唯一字段表：名称/类型/枚举/必需性/说明 ------------------------------
COMPARISON_FIELDS = [
    _f("data", "string", enum=COMPARISON_VALUES, desc="数据同口径"),
    _f("metric", "string", enum=COMPARISON_VALUES, desc="指标同口径"),
    _f("budget", "string", enum=COMPARISON_VALUES, desc="预算同口径"),
]
COMPONENT_FIELDS = [
    _f("name", "string", nonempty=True, desc="组件名"),
    _f("origin", "string", enum=COMPONENT_ORIGINS, desc="组件来源"),
]
MEASUREMENT_FIELDS = [
    _f("name", "string", nonempty=True, desc="测量名"),
    _f("value", "number", desc="有限数值"),
    _f("unit", "string", nonempty=True, desc="单位"),
    _f("source", "string", nonempty=True, desc="来源 sim/measured/derived"),
]
EPISODE_FIELDS = [
    _f("episode_id", "string", nonempty=True, desc="非空、文件内唯一"),
    _f("condition", "object", scalar_map=True, desc="扁平标量条件对象"),
    _f("outcome", "string", enum=OUTCOMES, desc="回合结果"),
    _f("measurements", "array", item=MEASUREMENT_FIELDS, desc="测量数组"),
    _f("media", "array", item=_f("path", "string", rel_path=True),
       desc="媒体相对路径数组"),
    _f("sampled_at", "string", utc=True, desc="ISO8601 UTC(...Z)"),
    _f("rerun_of", "string", required=False, nonempty=True,
       desc="可选：指向已有主回合；归求解者复跑"),
]
MEDIA_ITEM_FIELDS = [
    _f("kind", "string", enum=MEDIA_KINDS, desc="媒体类型"),
    _f("path", "string", nonempty=True, rel_path=True, desc="相对 /work 路径"),
    _f("caption", "string", desc="图注"),
    _f("what_it_shows", "string", desc="展示说明"),
]
CANDIDATE_FIELDS = [
    _f("id", "string", nonempty=True, pattern=CANDIDATE_ID_RE,
       desc="仅允许 [A-Za-z0-9_.-]，长度 1–48 字符，唯一"),
    _f("title", "string", desc="标题"),
    _f("problem", "string", desc="问题/症状"),
    _f("approach", "string", desc="做法"),
    _f("applicable_conditions", "string", desc="适用条件"),
    _f("failed_attempts", "string", desc="失败尝试"),
    _f("limitations", "string", desc="限制"),
    _f("content", "string", nonempty=True, desc="完整知识正文"),
    _f("entry", "string", required=False, rel_path=True, desc="入口文件"),
    _f("files", "array", required=False,
       item=_f("path", "string", rel_path=True), desc="可复用文件数组"),
]
KB_USAGE_FIELDS = [
    _f("source_id", "string", nonempty=True, desc="KB 来源 id"),
    _f("used", "boolean", desc="是否实际使用"),
    _f("how", "string", desc="使用方式"),
]
CLAIM_FIELDS = [
    _f("id", "string", nonempty=True, desc="claim id，唯一"),
    _f("statement", "string", nonempty=True, desc="主张文本"),
    _f("proof_goal", "string", enum=PROOF_GOALS, desc="不得低于宿主下限"),
    _f("work", "array", item=_f("kind", "string", enum=WORK_KINDS),
       desc="适配/实验研究/补实现可多选"),
    _f("source", "string", desc="论文版本与节/图/表（可空）"),
    _f("components", "array", item=COMPONENT_FIELDS, desc="组件来源列表"),
    _f("comparison", "object", fields=COMPARISON_FIELDS, desc="对照条件"),
    _f("evidence", "array", item=_f("ev", "string"), desc="证据引用数组"),
]
SUMMARY_FIELDS = [
    _f("schema", "string", enum=(RESULT_SUMMARY_SCHEMA_V2,), desc="格式版本"),
    _f("answer", "string", nonempty=True, desc="直接答案/结论"),
    _f("limits", "array", item=_f("s", "string"), desc="限制列表"),
    _f("unknowns", "array", item=_f("s", "string"), desc="未知项列表"),
    _f("rerun_entry", "string", desc="相对 /work 命令或空串"),
    _f("media", "array", item=MEDIA_ITEM_FIELDS, desc="媒体列表"),
    _f("candidates", "array", item=CANDIDATE_FIELDS, desc="候选列表"),
    _f("kb_usage", "array", item=KB_USAGE_FIELDS, desc="KB 使用记录"),
    _f("claims", "array", item=CLAIM_FIELDS, desc="主张列表"),
]
EXTRA_FIELD_FIELDS = [
    _f("path", "string", nonempty=True, desc="点号字段路径"),
    _f("type", "string", enum=EXTRA_FIELD_TYPES, desc="字段类型"),
    _f("unit", "string", required=False, nullable=True, desc="单位或 null"),
    _f("required", "boolean", desc="是否必需"),
    _f("example", "any", desc="示例值（生成接口样例用）"),
    _f("formula", "string", required=False, desc="可选公式"),
    _f("tolerance", "any", required=False, desc="可选容差"),
    _f("denominator", "string", required=False, desc="可选分母说明"),
]
PLAN_CELL_FIELDS = [
    _f("key", "object", scalar_map=True, desc="条件键值"),
    _f("n_main", "integer", min=1, desc="主回合数"),
]
PLAN_REQ_FIELDS = [
    _f("name", "string", nonempty=True, desc="必需测量名"),
    _f("unit", "string", nonempty=True, desc="必需测量单位"),
    _f("formula", "string", required=False, desc="可选公式"),
    _f("tolerance", "any", required=False, desc="可选容差"),
]
EPISODE_PLAN_FIELDS = [
    _f("no_episodes", "boolean", desc="是否无回合概念"),
    _f("reason", "string", required=False, nonempty=True,
       desc="no_episodes=true 时必填原因"),
    _f("conditions", "array", required=False, item=PLAN_CELL_FIELDS,
       desc="各条件格 n_main"),
    _f("required_measurements", "array", required=False, item=PLAN_REQ_FIELDS,
       desc="必需测量 name+unit"),
]
BASELINE_FIELDS = [
    _f("comparison", "object", required=False, fields=COMPARISON_FIELDS,
       desc="设计声明的对照条件"),
    _f("components", "array", required=False, item=COMPONENT_FIELDS,
       desc="设计声明的组件来源"),
]
SELF_REPORTED_HOST_FIELDS = (
    "n_episodes_total", "denominators", "roles", "aggregate", "files",
    "media_bindings", "episodes_total")


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and \
        math.isfinite(float(v))


def _rel_ok(rel) -> bool:
    return isinstance(rel, str) and bool(rel.strip()) and \
        not rel.startswith("/") and ".." not in Path(rel).parts


def _scalar_map(cond) -> bool:
    if not isinstance(cond, Mapping):
        return False
    for k, v in cond.items():
        if not isinstance(k, str) or not k:
            return False
        if isinstance(v, float) and not math.isfinite(v):
            return False
        if not (isinstance(v, bool) or isinstance(v, (str, int, float))):
            return False
    return True


def _utc_ok(v) -> bool:
    if not isinstance(v, str) or not UTC_ISO_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def _issue(cls, path, message):
    return {"class": cls, "path": path, "message": message}


def condition_key(cond) -> str:
    return json.dumps(dict(cond), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_value(v, spec, path, issues):
    typ = spec["type"]
    if v is None:
        if not spec.get("nullable"):
            issues.append(_issue("format", path, "不能为 null"))
        return
    if typ == "string":
        if not isinstance(v, str):
            issues.append(_issue("format", path, "必须为 string"))
            return
        if spec.get("nonempty") and not v.strip():
            issues.append(_issue("format", path, "不能为空"))
        if spec.get("enum") and v not in spec["enum"]:
            issues.append(_issue("format", path,
                                 "枚举非法：" + "|".join(spec["enum"])))
        if spec.get("rel_path") and v and not _rel_ok(v):
            issues.append(_issue("format", path, "须为工作区相对路径"))
        if spec.get("utc") and v and not _utc_ok(v):
            issues.append(_issue("format", path, "须为 ISO8601 UTC ...Z"))
        if spec.get("pattern") and v and not spec["pattern"].match(v):
            issues.append(_issue("format", path,
                                 "格式不符：" + spec["pattern"].pattern))
    elif typ == "number":
        if not _finite(v):
            issues.append(_issue("format", path, "必须为有限 number"))
    elif typ == "integer":
        if not isinstance(v, int) or isinstance(v, bool):
            issues.append(_issue("format", path, "必须为 integer"))
        elif spec.get("min") is not None and v < spec["min"]:
            issues.append(_issue("format", path, f"须 >= {spec['min']}"))
    elif typ == "boolean":
        if not isinstance(v, bool):
            issues.append(_issue("format", path, "必须为 boolean"))
    elif typ == "object":
        if spec.get("scalar_map"):
            if not _scalar_map(v):
                issues.append(_issue("format", path, "必须为扁平标量对象"))
        elif not isinstance(v, Mapping):
            issues.append(_issue("format", path, "必须为 object"))
        elif spec.get("fields"):
            _validate_fields(v, spec["fields"], path, issues)
    elif typ == "array":
        if not isinstance(v, list):
            issues.append(_issue("format", path, "必须为 array"))
        elif isinstance(spec.get("item"), list):
            for i, x in enumerate(v):
                if not isinstance(x, Mapping):
                    issues.append(_issue("format", f"{path}[{i}]",
                                         "数组元素必须为 object"))
                else:
                    _validate_fields(x, spec["item"], f"{path}[{i}]", issues)
        elif isinstance(spec.get("item"), Mapping):
            for i, x in enumerate(v):
                _validate_value(x, spec["item"], f"{path}[{i}]", issues)


def _validate_fields(obj, fields, base, issues):
    for spec in fields:
        name, path = spec["name"], f"{base}.{spec['name']}"
        if name not in obj or (obj.get(name) is None and
                               not spec["required"]):
            if spec["required"]:
                issues.append(_issue("format", path, "缺少必需字段"))
            continue
        _validate_value(obj.get(name), spec, path, issues)


def _type_desc(spec):
    t = spec["type"]
    if isinstance(spec.get("item"), list):
        t += " of {" + ",".join(f["name"] for f in spec["item"]) + "}"
    elif isinstance(spec.get("item"), Mapping):
        t += "[" + _type_desc(spec["item"]) + "]"
    elif spec.get("enum"):
        t += "(" + "|".join(spec["enum"]) + ")"
    if not spec["required"]:
        t += " 可选"
    return t


def _fields_text(fields, indent="  "):
    out = []
    for f in fields:
        extra = (" " + f["desc"]) if f.get("desc") else ""
        if f.get("scalar_map"):
            extra += " [扁平标量对象]"
        if f.get("rel_path"):
            extra += " [相对 /work]"
        out.append(f"{indent}- `{f['name']}`: {_type_desc(f)}{extra}")
    return "\n".join(out)


# ---- 跨记录规则（手写）：声明、唯一性、rerun_of、plan 计数 ----------------

def _decl_validate(obj, fields, base):
    issues = []
    if not isinstance(obj, Mapping):
        return [_issue("instrument", base, "必须为 object")]
    _validate_fields(obj, fields, base, issues)
    for x in issues:
        x["class"] = "instrument"
    return issues


def validate_episode_plan_declaration(plan):
    base = "public_contract.episode_plan"
    issues = _decl_validate(plan, EPISODE_PLAN_FIELDS, base)
    if issues:
        return issues
    if plan["no_episodes"] is True:
        if not str(plan.get("reason") or "").strip():
            issues.append(_issue("instrument", base + ".reason",
                                 "no_episodes=true 须给原因"))
        if plan.get("conditions"):
            issues.append(_issue("instrument", base + ".conditions",
                                 "no_episodes=true 不得声明条件格"))
        return issues
    conds, reqs = plan.get("conditions") or [], \
        plan.get("required_measurements") or []
    if not conds:
        issues.append(_issue("instrument", base + ".conditions",
                             "有回合任务须声明非空条件格"))
    if not reqs:
        issues.append(_issue("instrument", base + ".required_measurements",
                             "有回合任务须声明必需测量"))
    cells = [condition_key(c["key"]) for c in conds
             if isinstance(c, Mapping) and isinstance(c.get("key"), Mapping)]
    if len(cells) != len(set(cells)):
        issues.append(_issue("instrument", base + ".conditions",
                             "存在重复条件格"))
    names = [r.get("name") for r in reqs if isinstance(r, Mapping)]
    if len(names) != len(set(names)):
        issues.append(_issue("instrument", base + ".required_measurements",
                             "存在重复测量名"))
    return issues


def validate_extra_fields_declaration(extra):
    if extra is None:
        return []
    if not isinstance(extra, list):
        return [_issue("instrument", "public_contract.extra_fields",
                       "必须为 array")]
    issues = []
    for i, f in enumerate(extra):
        issues.extend(_decl_validate(
            f, EXTRA_FIELD_FIELDS, f"public_contract.extra_fields[{i}]"))
    return issues


def validate_claim_baseline_declaration(baseline):
    base = "public_contract.claim_baseline"
    issues = _decl_validate(baseline, BASELINE_FIELDS, base)
    if issues:
        return issues
    per = baseline.get("per_claim")
    if per is None:
        return []
    if not isinstance(per, Mapping):
        return [_issue("instrument", base + ".per_claim", "必须为 object")]
    for cid, b in per.items():
        issues.extend(_decl_validate(
            b, BASELINE_FIELDS, f"{base}.per_claim.{cid}"))
    return issues


def validate_episode_records(records):
    issues, ids = [], {}
    for i, rec in enumerate(records):
        base = f"records/episodes.jsonl[{i}]"
        if not isinstance(rec, Mapping):
            issues.append(_issue("format", base, "回合记录必须为 object"))
            continue
        _validate_fields(rec, EPISODE_FIELDS, base, issues)
        eid = rec.get("episode_id")
        if isinstance(eid, str) and eid.strip():
            if eid in ids:
                issues.append(_issue("format", base + ".episode_id",
                                     f"episode_id 重复：{eid}"))
            else:
                ids[eid] = rec
        meas = rec.get("measurements")
        if isinstance(meas, list):
            units = {}
            for m in meas:
                if isinstance(m, Mapping) and isinstance(m.get("name"), str) \
                        and isinstance(m.get("unit"), str):
                    units.setdefault(m["name"], set()).add(m["unit"])
            for nm, us in units.items():
                if len(us) > 1:
                    issues.append(_issue(
                        "format", base + ".measurements",
                        f"同名测量单位不一致：{nm}: {sorted(us)}"))
    for i, rec in enumerate(records):
        if not isinstance(rec, Mapping) or rec.get("rerun_of") is None:
            continue
        base = f"records/episodes.jsonl[{i}].rerun_of"
        ro = rec.get("rerun_of")
        if not isinstance(ro, str) or not ro.strip():
            continue
        tgt = ids.get(ro)
        if tgt is None:
            issues.append(_issue("format", base,
                                 f"rerun_of 指向不存在回合 {ro}"))
        elif tgt.get("rerun_of") is not None:
            issues.append(_issue("format", base, "rerun_of 必须指向主回合"))
        elif _scalar_map(rec.get("condition")) and \
                _scalar_map(tgt.get("condition")) and \
                condition_key(rec["condition"]) != \
                condition_key(tgt["condition"]):
            issues.append(_issue("format", base, "rerun_of 条件与主回合不同"))
    return issues


def validate_episode_plan_against_records(main_records, plan):
    out = {"ok": False, "missing_cells": [], "extra_cells": [],
           "count_errors": [], "missing_measurements": [], "unit_errors": [],
           "no_episodes_ok": None, "issues": []}
    decl = validate_episode_plan_declaration(plan)
    if decl:
        out["issues"].extend(decl)
        return out
    if plan["no_episodes"] is True:
        if main_records:
            out["extra_cells"].append({"episodes": len(main_records)})
            out["issues"].append(_issue(
                "observation", "records/episodes.jsonl",
                "no_episodes 任务不得有回合记录"))
        out["no_episodes_ok"] = out["ok"] = not main_records
        return out
    expected = {condition_key(c["key"]): c for c in plan["conditions"]}
    groups = {}
    for rec in main_records:
        ck = condition_key(rec.get("condition") or {})
        groups.setdefault(ck, []).append(rec)
        if ck not in expected:
            out["extra_cells"].append(rec.get("condition"))
            out["issues"].append(_issue(
                "observation", f"episode:{rec.get('episode_id')}",
                "条件格未在 episode_plan 声明"))
    for ck, cell in expected.items():
        recs, want = groups.get(ck, []), int(cell["n_main"])
        if len(recs) < want:
            out["missing_cells"].append(
                {"condition": cell["key"], "expected": want,
                 "found": len(recs)})
        if len(recs) != want:
            out["count_errors"].append(
                {"condition": cell["key"], "expected": want,
                 "found": len(recs)})
            out["issues"].append(_issue(
                "observation", "episode_plan",
                f"条件格 {ck} 期望 {want} 条主回合，实得 {len(recs)}"))
        for rec in recs:
            eid = rec.get("episode_id")
            by = {}
            for m in rec.get("measurements") or []:
                if isinstance(m, Mapping) and isinstance(m.get("name"), str):
                    by.setdefault(m["name"], []).append(str(m.get("unit")))
            for req in plan["required_measurements"]:
                nm, unit = req["name"], req["unit"]
                if nm not in by:
                    out["missing_measurements"].append(
                        {"episode_id": eid, "name": nm})
                    out["issues"].append(_issue(
                        "observation", f"episode:{eid}.measurements",
                        f"缺少必需测量：{nm}"))
                elif any(u != unit for u in by[nm]):
                    out["unit_errors"].append(
                        {"episode_id": eid, "name": nm, "expected": unit,
                         "found": by[nm]})
                    out["issues"].append(_issue(
                        "observation", f"episode:{eid}.measurements.{nm}",
                        f"单位不符：期望 {unit}，实得 {by[nm]}"))
    out["ok"] = not out["issues"]
    return out


def validate_summary_doc(doc, *, proof_goal_min=None, require_candidates=True):
    if not isinstance(doc, Mapping):
        return [_issue("format", "result_summary.json", "必须为 object")], []
    issues, warnings = [], []
    _validate_fields(doc, SUMMARY_FIELDS, "result_summary", issues)
    cands = doc.get("candidates")
    if require_candidates and isinstance(cands, list) and not cands:
        issues.append(_issue("format", "result_summary.candidates",
                             "candidates 不得为空"))
    for fld in ("candidates", "claims"):
        items = doc.get(fld)
        if not isinstance(items, list):
            continue
        seen = set()
        for i, it in enumerate(items):
            cid = it.get("id") if isinstance(it, Mapping) else None
            if isinstance(cid, str):
                if cid in seen:
                    issues.append(_issue(
                        "format", f"result_summary.{fld}[{i}].id",
                        f"id 重复：{cid}"))
                seen.add(cid)
    claims = doc.get("claims")
    if isinstance(claims, list) and proof_goal_min in PROOF_GOALS:
        for i, c in enumerate(claims):
            pg = c.get("proof_goal") if isinstance(c, Mapping) else None
            if pg in PROOF_GOALS and \
                    PROOF_GOALS.index(pg) < PROOF_GOALS.index(proof_goal_min):
                issues.append(_issue(
                    "format", f"result_summary.claims[{i}].proof_goal",
                    f"proof_goal 低于宿主下限 {proof_goal_min}"))
        if proof_goal_min == "paper_claim" and not claims:
            issues.append(_issue(
                "format", "result_summary.claims",
                "CLAIMS_EMPTY_FOR_PAPER_CLAIM: 未声明主张，复现未验证"))
    for k in SELF_REPORTED_HOST_FIELDS:
        if k in doc:
            warnings.append(f"ignored self-reported host field: {k}")
    return issues, warnings


def validate_workspace(workspace, public_contract=None, *,
                       proof_goal_min=None, require_candidates=True):
    """读原件并执行全部公开格式/观测校验（自检与宿主共用）。"""
    ws = Path(workspace)
    issues, warnings, files = [], [], []
    body = public_contract or {}
    if isinstance(body.get("public_contract"), Mapping) and \
            "episode_plan" not in body:
        body = body["public_contract"]
    rec_path = ws / "records" / "episodes.jsonl"
    records = []
    if not rec_path.is_file():
        issues.append(_issue("format", "records/episodes.jsonl", "文件缺失"))
    else:
        raw = rec_path.read_bytes()
        files.append({"path": "records/episodes.jsonl", "bytes": len(raw),
                      "sha256": _sha(raw), "role": "records"})
        for ln, line in enumerate(
                raw.decode("utf-8", errors="replace").splitlines(), 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except ValueError as exc:
                issues.append(_issue("format",
                                     f"records/episodes.jsonl[{ln}]",
                                     f"非法 JSON：{exc}"))
    issues.extend(validate_episode_records(records))
    for rec in records:
        if isinstance(rec, Mapping) and "role" in rec:
            warnings.append(
                f"ignored solver-reported role for episode "
                f"{rec.get('episode_id')}")
    plan = body.get("episode_plan") if isinstance(body, Mapping) else None
    if public_contract is None:
        plan_check = {"ok": None, "issues": []}
    elif plan is None:
        plan_check = {"ok": False, "issues": [_issue(
            "instrument", "public_contract.episode_plan",
            "public_contract 缺 episode_plan")]}
    else:
        plan_check = validate_episode_plan_against_records(
            [r for r in records if isinstance(r, Mapping) and
             r.get("rerun_of") is None], plan)
        if plan.get("no_episodes") is True:
            note = ws / "records" / "NO_EPISODES.md"
            if not note.is_file() or not note.read_text(
                    encoding="utf-8", errors="replace").strip():
                plan_check["issues"].append(_issue(
                    "format", "records/NO_EPISODES.md",
                    "no_episodes 任务须有非空原因文件"))
                plan_check["ok"] = False
    issues.extend(plan_check["issues"])
    sum_path = ws / "result_summary.json"
    summary = None
    if not sum_path.is_file():
        issues.append(_issue("format", "result_summary.json", "文件缺失"))
    else:
        raw = sum_path.read_bytes()
        files.append({"path": "result_summary.json", "bytes": len(raw),
                      "sha256": _sha(raw), "role": "summary"})
        try:
            summary = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            issues.append(_issue("format", "result_summary.json",
                                 f"非法 JSON：{exc}"))
    if summary is not None:
        pmin = proof_goal_min or (body.get("proof_goal_min")
                                  if isinstance(body, Mapping) else None)
        s_iss, s_warn = validate_summary_doc(
            summary, proof_goal_min=pmin,
            require_candidates=require_candidates)
        issues.extend(s_iss)
        warnings.extend(s_warn)
    bindings = {}

    def add_media(eid, rel):
        if not _rel_ok(rel):
            return
        p = ws / rel
        if not p.is_file() or p.is_symlink():
            issues.append(_issue("observation", f"episode:{eid}.media",
                                 f"媒体缺失或符号链接：{rel}"))
            return
        bindings.setdefault(rel, [])
        if eid not in bindings[rel]:
            bindings[rel].append(eid)
        raw = p.read_bytes()
        files.append({"path": rel, "bytes": len(raw), "sha256": _sha(raw),
                      "role": "media"})

    for rec in records:
        if isinstance(rec, Mapping):
            for rel in rec.get("media") or []:
                add_media(str(rec.get("episode_id")), rel)
    if isinstance(summary, Mapping):
        for i, m in enumerate(summary.get("media") or []):
            if isinstance(m, Mapping) and isinstance(m.get("path"), str):
                rel = m["path"]
                if _rel_ok(rel):
                    p = ws / rel
                    if not p.is_file() or p.is_symlink():
                        issues.append(_issue(
                            "observation", f"result_summary.media[{i}]",
                            f"媒体缺失或符号链接：{rel}"))
                    else:
                        raw = p.read_bytes()
                        files.append({"path": rel, "bytes": len(raw),
                                      "sha256": _sha(raw), "role": "media"})
        for i, c in enumerate(summary.get("candidates") or []):
            if not isinstance(c, Mapping):
                continue
            paths = list(c.get("files") or [])
            if c.get("entry"):
                paths.append(c["entry"])
            for rel in paths:
                if not isinstance(rel, str) or not _rel_ok(rel):
                    continue
                p = ws / rel
                if not p.is_file() or p.is_symlink():
                    issues.append(_issue(
                        "format", f"result_summary.candidates[{i}].files",
                        f"候选文件缺失或符号链接：{rel}"))
                else:
                    raw = p.read_bytes()
                    files.append({"path": rel, "bytes": len(raw),
                                  "sha256": _sha(raw), "role": "candidate"})
    media_bindings = []
    for rel, eids in sorted(bindings.items()):
        raw = (ws / rel).read_bytes()
        media_bindings.append({"path": rel, "episode_ids": eids,
                               "sha256": _sha(raw), "exists": True})
        if len(eids) > 1:
            issues.append(_issue("observation", f"media:{rel}",
                                 f"同一媒体绑定多个回合：{eids}"))
    return {"records": records, "summary": summary,
            "episode_plan_check": plan_check, "issues": issues,
            "warnings": warnings, "files": files,
            "media_bindings": media_bindings}


# ---- 说明文字（与校验同读一张表）------------------------------------------

def render_solve_format_text():
    return f"""【交付格式 v{DELIVERY_FORMAT_VERSION}（由 delivery_format 字段表生成）】
1) `records/episodes.jsonl` 一行一回合（只写观测不写统计）：
{_fields_text(EPISODE_FIELDS)}
   measurements 每项：
{_fields_text(MEASUREMENT_FIELDS, "   ")}
   无回合任务须空文件 + 非空 `records/NO_EPISODES.md`。
2) `result_summary.json`：
{_fields_text(SUMMARY_FIELDS)}
   嵌套字段：
{_fields_text(MEDIA_ITEM_FIELDS, "   - media:")}
{_fields_text(CANDIDATE_FIELDS, "   - candidates:")}
{_fields_text(KB_USAGE_FIELDS, "   - kb_usage:")}
{_fields_text(CLAIM_FIELDS, "   - claims:")}
{_fields_text(COMPONENT_FIELDS, "      components:")}
{_fields_text(COMPARISON_FIELDS, "      comparison:")}
3) 设计会话在 PUBLIC_CONTRACT.json 声明并冻结 `episode_plan`：
{_fields_text(EPISODE_PLAN_FIELDS)}
   `extra_fields` 数组项：
{_fields_text(EXTRA_FIELD_FIELDS)}
   与 `claim_baseline`（comparison/components 设计基准；求解者只能降级）。
   不得自报总数/分母/角色/哈希/aggregate 等宿主字段（忽略并记提示）；
   全部路径相对 /work，不得越界/符号链接；完成前运行 `python -I input/selfcheck.py`。"""


def render_result_schema_text():
    return f"""# result_summary.json 契约（宿主统一交付格式 v{DELIVERY_FORMAT_VERSION}）
- `result_summary.json` 字段：
{_fields_text(SUMMARY_FIELDS)}
- 嵌套字段：
{_fields_text(MEDIA_ITEM_FIELDS, "  media")}
{_fields_text(CANDIDATE_FIELDS, "  candidates")}
{_fields_text(KB_USAGE_FIELDS, "  kb_usage")}
{_fields_text(CLAIM_FIELDS, "  claims")}
{_fields_text(COMPONENT_FIELDS, "    components")}
{_fields_text(COMPARISON_FIELDS, "    comparison")}
- `records/episodes.jsonl` 字段：
{_fields_text(EPISODE_FIELDS)}
{_fields_text(MEASUREMENT_FIELDS, "  measurements")}
- 公开契约 `episode_plan`（冻结）：
{_fields_text(EPISODE_PLAN_FIELDS)}
- `extra_fields` 数组项：
{_fields_text(EXTRA_FIELD_FIELDS)}
- `claim_baseline`：设计会话声明的 comparison/components 基准（求解者只能降级，
  宿主取较差）；对照条件与组件来源默认应由宿主独立检查核实。
- 宿主产出 `derived/aggregate.json`（只读挂载），角色由宿主指定（求解者自报
  无效）；路径均相对 /work，越界/符号链接/缺失按观测错误拒绝。
- 自检：`python -I input/selfcheck.py`（本模块复制件）一次列出所有公开可修复
  格式/回合/分母/引用/单位错误；检查通过不等于科学通过。"""


def format_issue_line(issue):
    return f"[{issue.get('class')}] {issue.get('path')}: {issue.get('message')}"


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    ws_arg, contract_path, i = ".", None, 0
    while i < len(args):
        if args[i] == "--contract" and i + 1 < len(args):
            contract_path, i = args[i + 1], i + 2
        else:
            ws_arg, i = args[i], i + 1
    ws = Path(ws_arg)
    contract = None
    cp = Path(contract_path) if contract_path else (
        ws / "input" / "PUBLIC_CONTRACT.json")
    if cp.is_file():
        try:
            contract = json.loads(cp.read_text(encoding="utf-8"))
        except ValueError as exc:
            print("FORMAT ERROR: [format] contract: 非法 JSON: %s" % exc)
            return 1
    elif contract_path:
        print("FORMAT ERROR: [format] contract: 文件缺失 %s" % cp)
        return 1
    res = validate_workspace(ws, contract, require_candidates=False)
    if res["issues"]:
        for x in res["issues"]:
            print("FORMAT ERROR: " + format_issue_line(x))
        print("FORMAT CHECK FAILED: %d issue(s)" % len(res["issues"]))
        return 1
    print("FORMAT OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
