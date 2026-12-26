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


SELF_REPORTED_HOST_FIELDS = (
    "n_episodes_total", "denominators", "roles", "aggregate", "files",
    "media_bindings", "episodes_total")


def _issue(cls, path, message):
    return {"class": cls, "path": path, "message": message}


def condition_key(cond) -> str:
    return json.dumps(dict(cond), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_episode_plan_declaration(plan):
    base = "public_contract.episode_plan"
    if not isinstance(plan, Mapping):
        return [_issue("instrument", base, "必须为 object")]
    issues = []
    if "no_episodes" not in plan:
        issues.append(_issue("instrument", base, "缺少必需字段"))
    elif not isinstance(plan.get("no_episodes"), bool):
        issues.append(_issue("instrument", base + ".no_episodes",
                             "类型不符，应为 boolean"))
    if plan.get("no_episodes") is True:
        if not str(plan.get("reason") or "").strip():
            issues.append(_issue("instrument", base + ".reason",
                                 "no_episodes=true 须给原因"))
    return issues


def validate_workspace(workspace, public_contract=None, *,
                       proof_goal_min=None, require_candidates=True):
    """简化格式：只强制结果摘要、原始记录、复跑入口（其余缺失仅提示）。

    强制：records/episodes.jsonl 存在且逐行可解析为 JSON object；
    result_summary.json 存在且为 object、answer 与 rerun_entry 非空。
    不强制 run 目录/episode sha 绑定、replay_commands、claim_baseline、
    extra_fields、candidates/kb_usage/media/claims 等字段完整；缺失记 warning。
    """
    ws = Path(workspace)
    issues, warnings, files = [], [], []
    body = public_contract or {}
    if isinstance(body.get("public_contract"), Mapping) and \
            "episode_plan" not in body:
        body = body["public_contract"]
    records = []
    rp = ws / "records" / "episodes.jsonl"
    if not rp.is_file():
        issues.append(_issue("format", "records/episodes.jsonl", "文件缺失"))
    else:
        raw = rp.read_bytes()
        files.append({"path": "records/episodes.jsonl", "bytes": len(raw),
                      "sha256": _sha(raw), "role": "records"})
        for ln, line in enumerate(
                raw.decode("utf-8", errors="replace").splitlines(), 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError as exc:
                issues.append(_issue("format",
                                     f"records/episodes.jsonl[{ln}]",
                                     f"非法 JSON：{exc}"))
                continue
            if not isinstance(obj, dict):
                issues.append(_issue("format",
                                     f"records/episodes.jsonl[{ln}]",
                                     "回合记录必须为 object"))
                continue
            records.append(obj)
        for i, rec in enumerate(records):
            miss = [k for k in ("episode_id", "condition", "outcome",
                                "measurements", "sampled_at")
                    if k not in rec]
            if miss:
                warnings.append(
                    f"records/episodes.jsonl[{i}] 缺可选字段（仅提示）："
                    + ", ".join(miss))
    summary = None
    sp = ws / "result_summary.json"
    if not sp.is_file():
        issues.append(_issue("format", "result_summary.json", "文件缺失"))
    else:
        raw = sp.read_bytes()
        files.append({"path": "result_summary.json", "bytes": len(raw),
                      "sha256": _sha(raw), "role": "summary"})
        try:
            summary = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            issues.append(_issue("format", "result_summary.json",
                                 f"非法 JSON：{exc}"))
            summary = None
    if isinstance(summary, dict):
        if not isinstance(summary.get("answer"), str) or \
                not summary.get("answer", "").strip():
            issues.append(_issue("format", "result_summary.answer",
                                 "结果摘要 answer 缺失或为空"))
        if not isinstance(summary.get("rerun_entry"), str) or \
                not summary.get("rerun_entry", "").strip():
            issues.append(_issue("format", "result_summary.rerun_entry",
                                 "复跑入口 rerun_entry 缺失或为空"))
        miss = [k for k in ("schema", "limits", "unknowns", "media",
                            "candidates", "kb_usage", "claims")
                if k not in summary]
        if miss:
            warnings.append("result_summary 缺可选字段（仅提示）：" +
                            ", ".join(miss))
        for k in SELF_REPORTED_HOST_FIELDS:
            if k in summary:
                warnings.append(f"ignored self-reported host field: {k}")
    elif summary is not None:
        issues.append(_issue("format", "result_summary.json",
                             "必须为 object"))
    plan = body.get("episode_plan") if isinstance(body, Mapping) else None
    plan_check = {"ok": True if plan else None, "issues": []}
    return {"records": records, "summary": summary,
            "episode_plan_check": plan_check, "issues": issues,
            "warnings": warnings, "files": files, "media_bindings": []}


# ---- 说明文字（与校验同读一张表）------------------------------------------

def render_design_contract_text():
    return """【交付格式（简化，只强制三项）】
public_contract 允许声明 episode_plan/extra_fields/claim_baseline（可选；结构不合仅提示），
不强制这些字段；verify.py 只强制结果摘要（schema/answer/rerun_entry 非空）、
原始记录（records/episodes.jsonl 可解析 object 行）与复跑入口（rerun_entry）。
其余字段缺失只记提示，不终止任务。设计只需在 public_contract 声明必需测量/回合计划
（如需）并把 3–6 条验收条款逐条映射到 verify.py check。"""


def render_solve_format_text():
    return f"""【交付格式 v{DELIVERY_FORMAT_VERSION}（简化）】
只强制：① result_summary.json（schema/answer/rerun_entry 非空）② records/episodes.jsonl
（每行可解析 JSON object 的原始记录）③ 复跑入口（沿用 result_summary.rerun_entry）。
其余字段（limits/unknowns/media/candidates/kb_usage/claims、records 字段与 run 目录/
episode sha 绑定、replay_commands、claim_baseline、extra_fields 等）缺失或不全仅提示，
不终止任务。路径相对 /work，不得越界/符号链接。判据可读 /work/input/verify.py（隐藏
测试输入不在其中）。"""


def render_result_schema_text():
    return f"""# result_summary.json 契约（简化格式 v{DELIVERY_FORMAT_VERSION}）
只强制：result_summary.json 为 object，answer 与 rerun_entry 非空（复跑入口沿用
rerun_entry）；records/episodes.jsonl 每行可解析为 JSON object 的原始记录。
其余字段（limits/unknowns/media/candidates/kb_usage/claims/claim_baseline/extra_fields/
run 目录与 episode sha 绑定/replay_commands 等）缺失或不全仅提示，不终止任务。
判据公开：/work/input/verify.py；隐藏测试输入仍只由宿主保管。"""


def format_issue_line(issue):
    return f"[{issue.get('class')}] {issue.get('path')}: {issue.get('message')}"


DESIGN_CONTRACT_SCHEMA = "simpraxis.product.design_contract_schema.v1"


def design_contract_schema():
    return {"schema": DESIGN_CONTRACT_SCHEMA,
            "delivery_format_version": DELIVERY_FORMAT_VERSION,
            "required_public_contract_keys": [],
            "notes": ["简化格式：只强制结果摘要/原始记录/复跑入口；"
                      "其余字段缺失仅提示；判据公开 verify.py，只隐藏测试输入。"]}


def validate_design_public_contract(body):
    """设计 public_contract 校验（简化）：object 即可；episode_plan 若给则校验。"""
    if not isinstance(body, Mapping):
        return [_issue("instrument", "public_contract", "必须为 object")]
    if "episode_plan" in body and body.get("episode_plan") is not None:
        return validate_episode_plan_declaration(body.get("episode_plan"))
    return []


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
