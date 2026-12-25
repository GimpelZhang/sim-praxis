"""C 批统一交付格式 v2 的单一定义、表驱动校验与自检 CLI（stdlib-only）。

字段名/类型/枚举/必需性/说明只在 FIELD 表写一次；render_* 与 validate_* 都读它。
模块只用标准库、无包内依赖：复制本文件为 input/selfcheck.py 后
`python -I selfcheck.py` 以 __main__ 运行同一批校验函数；宿主汇总/限定语在
delivery_host.py，不在复制件中。
"""
from __future__ import annotations

import ast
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
    _f("type", "string", enum=EXTRA_FIELD_TYPES,
       desc="字段类型（仅限下列枚举，不得自造泛型或路径子类型）"),
    _f("unit", "string", required=False, nullable=True, desc="单位"),
    _f("required", "boolean", desc="是否必需"),
    _f("example", "any", desc="示例值（生成接口样例用）"),
    _f("formula", "string", required=False, desc="可选公式"),
    _f("tolerance", "any", required=False, desc="可选容差"),
    _f("denominator", "string", required=False, desc="可选分母说明"),
]
PLAN_CELL_FIELDS = [
    _f("key", "object", scalar_map=True,
       desc="条件键值（扁平标量映射，键为字符串，值为 bool/string/integer/number）"),
    _f("n_main", "integer", min=1, desc="主回合数"),
]
PLAN_REQ_FIELDS = [
    _f("name", "string", nonempty=True, desc="必需测量名"),
    _f("unit", "string", nonempty=True, desc="必需测量单位"),
    _f("formula", "string", required=False, desc="可选公式"),
    _f("tolerance", "any", required=False, desc="可选容差"),
]
EPISODE_PLAN_FIELDS = [
    _f("no_episodes", "boolean",
       desc="是否无回合概念（必填；有回合任务须 false，无回合任务 true 并给 reason）"),
    _f("reason", "string", required=False, nonempty=True,
       desc="no_episodes=true 时必填原因"),
    _f("conditions", "array", required=False, item=PLAN_CELL_FIELDS,
       desc="各条件格 n_main（有回合任务须非空）"),
    _f("required_measurements", "array", required=False, item=PLAN_REQ_FIELDS,
       desc="必需测量 name+unit（有回合任务须非空）"),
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


def _canonical_field_paths(prefix, fields):
    """从 canonical 字段表递归生成 verifier format field 的合法基础路径集合。"""
    out = set()
    for f in fields:
        p = f"{prefix}.{f['name']}"
        item = f.get("item")
        if isinstance(item, list):
            out.add(p)
            out |= _canonical_field_paths(p + "[]", item)
        elif isinstance(item, Mapping):
            # 标量数组：同时接受数组字段本身与元素级 [] 形式
            out.add(p)
            out.add(p + "[]")
        else:
            out.add(p)
        if isinstance(f.get("fields"), list):
            out |= _canonical_field_paths(p, f["fields"])
    return out


def allowed_format_base_fields():
    """宿主与设计会话共享的唯一 allowed_format_base_fields 来源。"""
    return (
        _canonical_field_paths("episodes", EPISODE_FIELDS) |
        _canonical_field_paths("result_summary", SUMMARY_FIELDS) |
        _canonical_field_paths("result_summary.candidates[]",
                               CANDIDATE_FIELDS) |
        _canonical_field_paths("result_summary.kb_usage[]", KB_USAGE_FIELDS) |
        _canonical_field_paths("result_summary.claims[]", CLAIM_FIELDS) |
        {"aggregate.episode_plan_check", "aggregate.conditions",
         "aggregate.denominators", "episode_plan.conditions",
         "episode_plan.required_measurements"})


def allowed_verifier_fields(public_contract=None):
    """format field 允许集合：canonical 基础路径 + extra_fields + required_measurements。"""
    base = set(allowed_format_base_fields())
    body = public_contract or {}
    if isinstance(body, Mapping) and \
            isinstance(body.get("public_contract"), Mapping) and \
            "episode_plan" not in body:
        body = body["public_contract"]
    if isinstance(body, Mapping):
        for f in body.get("extra_fields") or []:
            if isinstance(f, Mapping) and isinstance(f.get("path"), str):
                base.add(f["path"])
        plan = body.get("episode_plan") or {}
        if isinstance(plan, Mapping):
            for req in plan.get("required_measurements") or []:
                if isinstance(req, Mapping) and \
                        isinstance(req.get("name"), str):
                    base.add(f"episodes.measurements[].{req['name']}")
    return base


def _finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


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
        t += " of {" + ", ".join(
            f"{f['name']}: {_type_desc(f)}" for f in spec["item"]) + "}"
    elif isinstance(spec.get("item"), Mapping):
        it = spec["item"]
        inner = _type_desc(it)
        t += "[" + (f"{it['name']}: {inner}" if it.get("name") else inner) + "]"
    elif spec.get("fields"):
        # 通用递归：任何 fields= 子字段表都必须展开（对象含嵌套对象/数组亦然），
        # 避免 render 文本漏掉子字段名/枚举/可选标记导致设计产出被判非法。
        t += " {" + ", ".join(
            f"{f['name']}: {_type_desc(f)}" for f in spec["fields"]) + "}"
    elif spec.get("enum"):
        t += "(" + "|".join(spec["enum"]) + ")"
    if spec.get("scalar_map"):
        t += " [扁平标量对象]"
    if spec.get("min") is not None:
        t += f" >= {spec['min']}"
    if spec["required"]:
        if spec.get("nullable"):
            t += " 必填，可 null"
        else:
            t += " 必填，不可为 null"
    else:
        if spec.get("nullable"):
            t += " 可选，可 null"
        else:
            t += " 可选（null 等同缺省）"
    return t


def _fields_text(fields, indent="  "):
    out = []
    for f in fields:
        extra = (" " + f["desc"]) if f.get("desc") else ""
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
    for label, items, get in (
            ("conditions", conds, lambda c: condition_key(c["key"])
             if isinstance(c.get("key"), Mapping) else None),
            ("required_measurements", reqs, lambda r: r.get("name"))):
        vals = [get(x) for x in items if isinstance(x, Mapping)]
        if len(vals) != len(set(vals)):
            issues.append(_issue("instrument", f"{base}.{label}",
                                 "存在重复项"))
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
    if issues or baseline.get("per_claim") is None:
        return issues
    per = baseline["per_claim"]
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
            for nm, unit in ((r["name"], r["unit"])
                             for r in plan["required_measurements"]):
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
    def _raw_of(rel, role):
        p = ws / rel
        if not p.is_file():
            issues.append(_issue("format", rel, "文件缺失"))
            return None
        raw = p.read_bytes()
        files.append({"path": rel, "bytes": len(raw), "sha256": _sha(raw),
                      "role": role})
        return raw

    records = []
    raw_rec = _raw_of("records/episodes.jsonl", "records")
    if raw_rec is not None:
        for ln, line in enumerate(
                raw_rec.decode("utf-8", errors="replace").splitlines(), 1):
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
    summary = None
    raw_sum = _raw_of("result_summary.json", "summary")
    if raw_sum is not None:
        try:
            summary = json.loads(raw_sum.decode("utf-8"))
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

    def _reg_file(rel, role, cls, base):
        p = ws / rel
        if not p.is_file() or p.is_symlink():
            label = "候选文件" if role == "candidate" else "媒体"
            issues.append(_issue(cls, base, f"{label}缺失或符号链接：{rel}"))
            return False
        raw = p.read_bytes()
        files.append({"path": rel, "bytes": len(raw), "sha256": _sha(raw),
                      "role": role})
        return True

    for rec in records:
        if isinstance(rec, Mapping):
            eid = str(rec.get("episode_id"))
            for rel in rec.get("media") or []:
                if _rel_ok(rel) and _reg_file(
                        rel, "media", "observation", f"episode:{eid}.media"):
                    bindings.setdefault(rel, [])
                    if eid not in bindings[rel]:
                        bindings[rel].append(eid)

    if isinstance(summary, Mapping):
        for i, m in enumerate(summary.get("media") or []):
            if isinstance(m, Mapping) and isinstance(m.get("path"), str) and \
                    _rel_ok(m["path"]):
                _reg_file(m["path"], "media", "observation",
                          f"result_summary.media[{i}]")
        for i, c in enumerate(summary.get("candidates") or []):
            if not isinstance(c, Mapping):
                continue
            paths = list(c.get("files") or [])
            if c.get("entry"):
                paths.append(c["entry"])
            for rel in paths:
                if isinstance(rel, str) and _rel_ok(rel):
                    _reg_file(rel, "candidate", "format",
                              f"result_summary.candidates[{i}].files")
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

def _format_tables_text():
    return f"""`records/episodes.jsonl` 一行一回合（只写观测不写统计）：
{_fields_text(EPISODE_FIELDS)}
  measurements 每项：
{_fields_text(MEASUREMENT_FIELDS, "  ")}
  无回合任务须空文件 + 非空 `records/NO_EPISODES.md`。
`result_summary.json`（schema=`{RESULT_SUMMARY_SCHEMA_V2}`）：
{_fields_text(SUMMARY_FIELDS)}
嵌套字段：
{_fields_text(MEDIA_ITEM_FIELDS, "  media:")}
{_fields_text(CANDIDATE_FIELDS, "  candidates:")}
{_fields_text(KB_USAGE_FIELDS, "  kb_usage:")}
{_fields_text(CLAIM_FIELDS, "  claims:")}
{_fields_text(COMPONENT_FIELDS, "    components:")}
{_fields_text(COMPARISON_FIELDS, "    comparison:")}
公开契约 `episode_plan`（设计声明并冻结）：
{_fields_text(EPISODE_PLAN_FIELDS)}
`extra_fields` 数组项：
{_fields_text(EXTRA_FIELD_FIELDS)}"""


def render_design_contract_text():
    """设计会话的 public_contract 字段规范；与校验器同读 canonical 字段表。"""
    return f"""【交付格式与接口要求（由 delivery_format 字段表生成，唯一规范）
public_contract 必须声明 `episode_plan`、`extra_fields` 与 `claim_baseline`；字段名/类型/形状/枚举/必填性以本段为准，勿自造字段或类型：
`episode_plan`（设计声明并冻结）：
{_fields_text(EPISODE_PLAN_FIELDS)}
`extra_fields` 数组项：
{_fields_text(EXTRA_FIELD_FIELDS)}
`claim_baseline`（设计声明）：
{_fields_text(BASELINE_FIELDS)}
允许的 `extra_fields[].type` 枚举：{"|".join(EXTRA_FIELD_TYPES)}"""


def render_solve_format_text():
    return f"""【交付格式 v{DELIVERY_FORMAT_VERSION}（由 delivery_format 字段表生成）】
{_format_tables_text()}
设计会话在 PUBLIC_CONTRACT.json 声明并冻结 `claim_baseline`（comparison/components
设计基准；求解者只能降级）。不得自报总数/分母/角色/哈希/aggregate 等宿主字段
（会被忽略并记提示）；全部路径相对 /work，不得越界/符号链接；完成前运行
`python -I input/selfcheck.py`。"""


def render_result_schema_text():
    return f"""# result_summary.json 契约（宿主统一交付格式 v{DELIVERY_FORMAT_VERSION}）
{_format_tables_text()}
- `claim_baseline`：设计会话声明的 comparison/components 基准（求解者只能降级，
  宿主取较差）；对照条件与组件来源默认应由宿主独立检查核实。
- 宿主产出只读汇总 `/derived/aggregate.json`（只读挂载），角色由宿主指定（求解者
  自报无效）；路径均相对 /work，越界/符号链接/缺失按观测错误拒绝。
- 自检：`python -I input/selfcheck.py`（本模块复制件）一次列出所有公开可修复
  格式/回合/分母/引用/单位错误；检查通过不等于科学通过。"""


def format_issue_line(issue):
    return f"[{issue.get('class')}] {issue.get('path')}: {issue.get('message')}"


DESIGN_CONTRACT_SCHEMA = "simpraxis.product.design_contract_schema.v1"


def _spec_to_schema(spec):
    """canonical 字段 spec → 机器可读 schema 节点（递归 fields/item）。"""
    out = {
        "name": spec["name"], "type": spec["type"],
        "required": bool(spec["required"]),
        "nullable": bool(spec.get("nullable", False)),
    }
    if spec.get("enum") is not None:
        out["enum"] = list(spec["enum"])
    item = spec.get("item")
    if isinstance(item, list):
        out["item"] = [_spec_to_schema(f) for f in item]
    elif isinstance(item, Mapping):
        out["item"] = _spec_to_schema(item)
    if isinstance(spec.get("fields"), list):
        out["fields"] = [_spec_to_schema(f) for f in spec["fields"]]
    for key in ("scalar_map", "nonempty", "rel_path", "utc", "min"):
        if key in spec and spec.get(key) not in (None, False):
            out[key] = spec[key]
    if spec.get("pattern") is not None:
        out["pattern"] = spec["pattern"].pattern
    if spec.get("desc"):
        out["desc"] = spec["desc"]
    return out


def design_contract_schema():
    """与宿主校验同一 canonical 表生成的 public_contract 机器可读 schema。"""
    pub = {
        "episode_plan": _spec_to_schema(_f(
            "episode_plan", "object", fields=EPISODE_PLAN_FIELDS,
            desc="设计声明并冻结")),
        "extra_fields": _spec_to_schema(_f(
            "extra_fields", "array", required=False, item=EXTRA_FIELD_FIELDS,
            desc="extra_fields 数组项")),
        "claim_baseline": _spec_to_schema(_f(
            "claim_baseline", "object", required=False,
            fields=BASELINE_FIELDS, desc="设计声明的基准")),
    }
    return {
        "schema": DESIGN_CONTRACT_SCHEMA,
        "delivery_format_version": DELIVERY_FORMAT_VERSION,
        "public_contract": pub,
        "allowed_format_base_fields": sorted(allowed_format_base_fields()),
        "allowed_format_fields": {
            "rule": (
                "verify.py check.category=format 的 field 只能是 "
                "allowed_format_base_fields 中的 canonical 路径、"
                "public_contract.extra_fields[].path、或 "
                "episodes.measurements[].<required_measurement.name>；"
                "文件路径不接受（含 / 或 .jsonl/.json 路径形式一律判未声明）。"
            ),
            "canonical_examples": {
                "records/episodes.jsonl.episode_id": "episodes.episode_id",
                "records/episodes.jsonl.measurements.name":
                    "episodes.measurements[].name",
                "records/episodes.jsonl.media": "episodes.media",
                "records/episodes.jsonl.rerun_of": "episodes.rerun_of",
            },
            "derived_from": "delivery_format canonical field tables",
        },
        "required_public_contract_keys": ["episode_plan"],
        "nullable_rules": (
            "required 字段必须出现；required 且 nullable=false 不得为 null；"
            "required 且 nullable=true 允许 null；optional 可省略（null 视为缺省）；"
            "optional 且 nullable=true 允许 null。"
        ),
        "notes": [
            "public_contract.extra_fields[].example 必填且不可为 null：必须给非 null 示例值。",
            "本 schema 由 delivery_format canonical 字段表生成，与宿主 validator 同源。",
        ],
    }


def validate_design_public_contract(body):
    """设计 public_contract 的唯一校验入口（宿主复核与 design_selfcheck 共用）。"""
    if not isinstance(body, Mapping):
        return [_issue("instrument", "public_contract", "必须为 object")]
    issues = []
    if "episode_plan" not in body:
        issues.append(_issue("instrument", "public_contract.episode_plan",
                             "缺少必需字段"))
    else:
        issues.extend(validate_episode_plan_declaration(
            body.get("episode_plan")))
    issues.extend(validate_extra_fields_declaration(body.get("extra_fields")))
    if body.get("claim_baseline") is not None:
        issues.extend(validate_claim_baseline_declaration(
            body.get("claim_baseline")))
    return issues


def _hidden_rel_path_ok(v):
    if not isinstance(v, str) or not v.strip() or v.startswith("/") \
            or "\\" in v:
        return False
    parts = v.split("/")
    return all(p not in ("", ".", "..") for p in parts)


def _hidden_placeholder_ok(tok):
    k = str(tok).strip()
    if k in ("workspace", "hidden_state.json", "hidden_state",
             "hidden_case.json"):
        return True
    if k.startswith("hidden_case."):
        return len(k) > len("hidden_case.")
    if k.startswith("hidden_initial_state."):
        return len(k) > len("hidden_initial_state.")
    return False


def _iter_placeholder_values(proto):
    for key in ("command", "expected_hidden_run_dir_rel"):
        v = proto.get(key)
        if isinstance(v, str):
            yield key, v
        elif isinstance(v, list):
            for i, x in enumerate(v):
                if isinstance(x, str):
                    yield f"{key}[{i}]", x
    steps = proto.get("steps")
    if isinstance(steps, list):
        for i, x in enumerate(steps):
            if isinstance(x, str):
                yield f"steps[{i}]", x
            elif isinstance(x, Mapping):
                for k, v in x.items():
                    if isinstance(v, str):
                        yield f"steps[{i}].{k}", v


_HIDDEN_REF_REAL_KEYS = ("hidden_initial_state", "host_run_protocol",
                         "hidden_checks", "hidden_case", "hidden_cases",
                         "public_expectations")


def resolve_hidden_inputs_reference(hidden, base_dir=None):
    """解析 hidden_inputs（含 source_file 指针），与宿主同一规则。

    返回 (resolved, error)；error={"code","detail","path"} 或 None。
    """
    def err(code, detail, path="hidden_inputs"):
        return None, {"code": code, "detail": detail, "path": path}
    if hidden is None or hidden == {} or hidden == []:
        return err("DESIGN_HIDDEN_INPUTS_MISSING",
                   "acceptance_design.hidden_inputs 缺失/为空")
    if isinstance(hidden, Mapping) and "source_file" in hidden and \
            not any(k in hidden for k in _HIDDEN_REF_REAL_KEYS):
        src = hidden.get("source_file")
        if not isinstance(src, str) or not src or src.startswith("/") or \
                "\\" in src or any(p in ("", ".", "..")
                                    for p in src.split("/")):
            return err("DESIGN_HIDDEN_INPUTS_INVALID",
                       f"hidden_inputs.source_file 非法：{src!r}",
                       "hidden_inputs.source_file")
        base = Path(base_dir) if base_dir is not None else Path(".")
        dres = base.resolve()
        raw_fp = dres / src
        if raw_fp.is_symlink():
            return err("DESIGN_HIDDEN_INPUTS_INVALID",
                       f"hidden_inputs.source_file 非法（符号链接）：{src!r}",
                       "hidden_inputs.source_file")
        fp = raw_fp.resolve(strict=False)
        try:
            fp.relative_to(dres)
        except ValueError:
            return err("DESIGN_HIDDEN_INPUTS_INVALID",
                       f"hidden_inputs.source_file 越界：{src!r}",
                       "hidden_inputs.source_file")
        if not fp.is_file():
            return err("DESIGN_HIDDEN_INPUTS_MISSING",
                       f"hidden_inputs.source_file 缺失/非常规文件：{src!r}",
                       "hidden_inputs.source_file")
        try:
            obj = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return err("DESIGN_HIDDEN_INPUTS_INVALID",
                       f"hidden_inputs.source_file JSON 不可解析：{exc}",
                       "hidden_inputs.source_file")
        if not isinstance(obj, (Mapping, list)) or not obj:
            return err("DESIGN_HIDDEN_INPUTS_INVALID",
                       "source_file 指向的隐藏输入非空对象/列表不成立",
                       "hidden_inputs.source_file")
        return obj, None
    if isinstance(hidden, Mapping) and \
            any(k in hidden for k in ("contains", "held_by_host",
                                      "delivered_to_solver")) and \
            not any(k in hidden for k in _HIDDEN_REF_REAL_KEYS):
        return err("DESIGN_HIDDEN_INPUTS_INVALID",
                   "hidden_inputs 仅含元数据 stub（缺真实隐藏对象；"
                   "请内嵌完整对象或用 source_file 指向 design_out 内 JSON）")
    if not isinstance(hidden, (Mapping, list)) or not hidden:
        return err("DESIGN_HIDDEN_INPUTS_INVALID",
                   "hidden_inputs 必须是非空对象/列表")
    return hidden, None


def validate_hidden_inputs(hidden, base="hidden_inputs"):
    """设计 hidden_inputs 结构与宿主 host_run 规则的一致校验（宿主/自检共用）。"""
    if not isinstance(hidden, Mapping):
        return []
    issues = []
    hi = hidden.get("hidden_initial_state")
    if hi is not None and not isinstance(hi, Mapping):
        issues.append(_issue("instrument", f"{base}.hidden_initial_state",
                             "必须为 object"))
        hi = None
    proto = hidden.get("host_run_protocol")
    if proto is not None and not isinstance(proto, Mapping):
        issues.append(_issue("instrument", f"{base}.host_run_protocol",
                             "必须为 object"))
        proto = None
    proto = proto or {}
    hc_list = hidden.get("hidden_cases")
    if hc_list is not None and not isinstance(hc_list, list):
        issues.append(_issue("instrument", f"{base}.hidden_cases",
                             "必须为 array"))
        hc_list = []
    hc_list = hc_list or []
    runs = proto.get("runs")
    if runs is not None and not isinstance(runs, list):
        issues.append(_issue("instrument",
                             f"{base}.host_run_protocol.runs",
                             "必须为 array"))
        runs = []
    runs = runs or []
    cases_map = hi.get("cases") if isinstance(hi, Mapping) else None
    base_hc = hidden.get("hidden_case")
    if isinstance(base_hc, Mapping):
        for k in ("run_dir_rel", "state_file_rel"):
            if k in base_hc and not _hidden_rel_path_ok(base_hc.get(k)):
                issues.append(_issue(
                    "instrument", f"{base}.hidden_case.{k}",
                    f"须为相对路径基本规则（非空/非绝对/无 ..）：{base_hc.get(k)!r}"))
    if isinstance(cases_map, Mapping) and cases_map:
        metas = {}
        for label, src in (("hidden_cases", hc_list),
                           ("host_run_protocol.runs", runs)):
            seen = set()
            lmetas = {}
            for i, entry in enumerate(src):
                epath = f"{base}.{label}[{i}]"
                if not isinstance(entry, Mapping):
                    issues.append(_issue("instrument", epath,
                                         "必须为 object"))
                    continue
                cid = entry.get("case_id")
                if not isinstance(cid, str) or not cid.strip():
                    issues.append(_issue("instrument", f"{epath}.case_id",
                                         "缺少必需字段 case_id"))
                    continue
                if cid in seen:
                    issues.append(_issue("instrument", epath,
                                         f"同一列表内重复 case_id：{cid!r}"))
                    continue
                seen.add(cid)
                if cid not in cases_map:
                    issues.append(_issue(
                        "instrument", epath,
                        f"case_id {cid!r} 不在 hidden_initial_state.cases 中"))
                for k in ("run_dir_rel", "state_file_rel"):
                    if k in entry and not _hidden_rel_path_ok(entry.get(k)):
                        issues.append(_issue(
                            "instrument", f"{epath}.{k}",
                            f"须为相对路径基本规则（非空/非绝对/无 ..）：{entry.get(k)!r}"))
                lmetas[cid] = dict(entry)
            metas[label] = lmetas
        for cid in sorted(set(metas["hidden_cases"]) &
                          set(metas["host_run_protocol.runs"])):
            a = metas["hidden_cases"][cid]
            b = metas["host_run_protocol.runs"][cid]
            for k in sorted(set(a) & set(b)):
                if k == "case_id":
                    continue
                if a[k] != b[k]:
                    issues.append(_issue(
                        "instrument",
                        f"{base}.host_run_protocol.runs",
                        f"跨表同一 case_id {cid!r} 元数据冲突：{k} "
                        f"{a[k]!r} != {b[k]!r}"))
                    break
    if "expected_hidden_run_dir_rel" in proto:
        v = proto.get("expected_hidden_run_dir_rel")
        if not _hidden_rel_path_ok(v):
            issues.append(_issue(
                "instrument",
                f"{base}.host_run_protocol.expected_hidden_run_dir_rel",
                f"须为相对路径基本规则（非空/非绝对/无 ..）：{v!r}"))
    for key, val in _iter_placeholder_values(proto):
        for tok in re.findall(r"<([^<>]+)>", str(val)):
            if not _hidden_placeholder_ok(tok):
                issues.append(_issue(
                    "instrument", f"{base}.host_run_protocol.{key}",
                    f"未知或未解析占位符：<{tok}>"))
    return issues


def validate_design_document(doc, base_dir=None):
    if not isinstance(doc, Mapping):
        return [_issue("instrument", "acceptance_design", "必须为 object")]
    issues = []
    if "public_contract" not in doc:
        issues.append(_issue("instrument", "public_contract", "缺少必需字段"))
    else:
        issues.extend(validate_design_public_contract(
            doc.get("public_contract")))
    if "hidden_inputs" not in doc or doc.get("hidden_inputs") in (None, {}, []):
        issues.append(_issue("instrument", "hidden_inputs", "缺少必需字段"))
    else:
        resolved, herr = resolve_hidden_inputs_reference(
            doc.get("hidden_inputs"), base_dir)
        if herr is not None:
            issues.append(_issue("instrument", herr["path"], herr["detail"]))
        else:
            issues.extend(validate_hidden_inputs(resolved))
    return issues


_FIELD_PATH_LIKE_RE = re.compile(r"\.jsonl?(?:\.|$)")


def _field_is_path_like(field):
    return "/" in field or "\\" in field or bool(
        _FIELD_PATH_LIKE_RE.search(field))


def static_check_verify_fields(verify_path, public_contract=None):
    """对 verify.py 做 AST 静态检查：field 字面量须为 canonical 声明路径。

    覆盖 dict `"field": "..."`、调用 kwarg `field=...`，以及本地/模块内定义的
    带 `field` 形参函数的位置参数（如嵌套 add(field, msg)）。动态表达式只告警，
    要求改显式 canonical 字符串字面量；宿主 classify 仍是权威判定。
    """
    issues, warnings, literals = [], [], []
    allowed = allowed_verifier_fields(public_contract)
    vp = Path(verify_path)
    try:
        tree = ast.parse(vp.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"issues": [_issue(
            "instrument", "verify.py",
            f"无法静态解析：{type(exc).__name__}: {exc}")],
            "warnings": [], "literals": [], "allowed_fields": sorted(allowed)}

    def check_literal(field, line, context):
        literals.append({"line": line, "field": field, "context": context})
        if _field_is_path_like(field):
            issues.append(_issue(
                "instrument", f"verify.py:{line}",
                f"format field 不得使用文件路径形式：{field!r}（{context}；"
                "文件路径不接受，请用 allowed_format_base_fields 的 canonical 路径）"))
        elif field not in allowed:
            issues.append(_issue(
                "instrument", f"verify.py:{line}",
                f"未声明 format field：{field!r}（{context}；须为 "
                "allowed_format_base_fields/extra_fields/required_measurements "
                "的 canonical 路径）"))

    def handle_value(node, line, context):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                check_literal(node.value, line, context)
            elif node.value is None:
                return
            else:
                warnings.append({
                    "line": line, "context": context,
                    "message": "field 字面量非字符串，无法静态校验"})
        else:
            warnings.append({
                "line": line, "context": context,
                "message": "动态 field 表达式无法静态解析；请使用显式 canonical 字符串字面量"})

    def direct_funcs(body):
        return {n.name: n for n in body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def visit(node, scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            inner = dict(scope)
            inner[node.name] = node
            inner.update(direct_funcs(node.body))
            for stmt in node.body:
                visit(stmt, inner)
            return
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "field":
                    handle_value(kw.value, node.lineno, "kwarg field=")
            if isinstance(node.func, ast.Name):
                sig = scope.get(node.func.id)
                if sig is not None:
                    params = list(getattr(sig.args, "posonlyargs", [])) + \
                        list(getattr(sig.args, "args", []))
                    names = [a.arg for a in params]
                    if "field" in names:
                        idx = names.index("field")
                        if idx < len(node.args):
                            handle_value(node.args[idx], node.lineno,
                                         f"{sig.name} positional field")
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "field":
                    handle_value(v, node.lineno, 'dict "field"')
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, direct_funcs(tree.body))
    return {"issues": issues, "warnings": warnings,
            "literals": literals, "allowed_fields": sorted(allowed)}


def _design_selfcheck_cli(path_str):
    p = Path(path_str)
    if not p.is_file():
        print("DESIGN CONTRACT ERROR: " + format_issue_line(_issue(
            "instrument", "acceptance_design", f"文件缺失 {p}")))
        return 1
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as exc:
        print("DESIGN CONTRACT ERROR: " + format_issue_line(_issue(
            "instrument", "acceptance_design", f"非法 JSON: {exc}")))
        return 1
    issues = validate_design_document(doc, base_dir=p.parent)
    warnings = []
    vp = p.parent / "verify.py"
    if vp.is_file():
        body = doc.get("public_contract") if isinstance(doc, Mapping) else None
        sc = static_check_verify_fields(vp, body)
        issues.extend(sc["issues"])
        warnings.extend(sc["warnings"])
    for w in warnings:
        print("DESIGN CONTRACT WARNING: verify.py:%s: %s（%s）" % (
            w.get("line"), w.get("message"), w.get("context")))
    if issues:
        for x in issues:
            print("DESIGN CONTRACT ERROR: " + format_issue_line(x))
        print("DESIGN CONTRACT CHECK FAILED: %d issue(s)" % len(issues))
        return 1
    print("DESIGN CONTRACT OK")
    return 0


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if "--design-selfcheck" in args:
        idx = args.index("--design-selfcheck")
        rest = args[:idx] + args[idx + 1:]
        path = rest[0] if rest and not rest[0].startswith("--") \
            else "design_out/acceptance_design.json"
        return _design_selfcheck_cli(path)
    contract_path = args[args.index("--contract") + 1] \
        if "--contract" in args and args.index("--contract") + 1 < len(args) \
        else None
    if contract_path:
        args = [a for a in args if a not in ("--contract", contract_path)]
    ws = Path(args[0] if args else ".")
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
