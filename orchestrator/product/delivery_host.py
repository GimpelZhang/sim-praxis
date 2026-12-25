"""C 批宿主侧：汇总（不复制进会话；限定语/检查分类在 C2/C3 接入）。"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Mapping

from orchestrator.product.delivery_format import (
    AGGREGATE_SCHEMA, COMPARISON_VALUES, COMPONENT_ORIGINS,
    DELIVERY_FORMAT_VERSION, PROOF_GOALS, condition_key,
    validate_workspace)


def _norm_record(r, role):
    n = {k: r.get(k) for k in (
        "episode_id", "condition", "outcome", "measurements", "media",
        "sampled_at", "rerun_of")}
    n["role"] = role
    return n


def build_aggregate(workspace, *, task_id="", public_contract=None,
                    host_runs=None, proof_goal_min=None,
                    require_candidates=True):
    """宿主汇总：调用同一 validate_workspace 读原件，产出 aggregate 与 issues。"""
    loaded = validate_workspace(
        workspace, public_contract, proof_goal_min=proof_goal_min,
        require_candidates=require_candidates)
    issues, warnings = list(loaded["issues"]), list(loaded["warnings"])
    records = [r for r in loaded["records"] if isinstance(r, Mapping)]
    by_id = {}
    for r in records:
        if isinstance(r.get("episode_id"), str):
            by_id.setdefault(r["episode_id"], r)
    norm, invalid = [], 0
    for r in records:
        if r.get("rerun_of") is not None:
            tgt = by_id.get(r.get("rerun_of"))
            ok = bool(tgt is not None and tgt.get("rerun_of") is None and
                      isinstance(r.get("condition"), Mapping) and
                      isinstance(tgt.get("condition"), Mapping) and
                      condition_key(r["condition"]) ==
                      condition_key(tgt["condition"]))
            role = "solver_rerun" if ok else "invalid"
            invalid += 0 if ok else 1
        else:
            role = "main"
        norm.append(_norm_record(r, role))
    host = []
    for hr in host_runs or []:
        if not isinstance(hr, Mapping) or hr.get("role") not in (
                "independent_rerun", "hidden"):
            issues.append({"class": "instrument", "path": "host_runs",
                           "message": "host run role must be "
                                      "independent_rerun|hidden"})
            continue
        recs = hr.get("records")
        if recs is None and isinstance(hr.get("episode"), Mapping):
            recs = [hr["episode"]]
        for r in recs or []:
            if not isinstance(r, Mapping):
                issues.append({"class": "instrument", "path": "host_runs",
                               "message": "host record must be object"})
                continue
            host.append(_norm_record(r, hr["role"]))
    all_norm = norm + host
    ids = {}
    for n in all_norm:
        eid = n.get("episode_id")
        if isinstance(eid, str):
            ids[eid] = ids.get(eid, 0) + 1
    for eid, cnt in ids.items():
        if cnt > 1:
            issues.append({"class": "format", "path": "episode_id",
                           "message": f"duplicate episode_id across sources: "
                                      f"{eid}"})
    main = [n for n in norm if n["role"] == "main"]
    srerun = [n for n in norm if n["role"] == "solver_rerun"]
    groups = {}
    for n in main:
        groups.setdefault(condition_key(n.get("condition") or {}),
                          []).append(n)
    conditions, per_cond = [], {}
    for ck in sorted(groups):
        recs = groups[ck]
        by_role = {}
        for n in all_norm:
            if condition_key(n.get("condition") or {}) == ck:
                by_role[n["role"]] = by_role.get(n["role"], 0) + 1
        conditions.append({
            "key": recs[0].get("condition") or {},
            "n": len(recs), "denominator": len(recs),
            "n_success": sum(r.get("outcome") == "success" for r in recs),
            "n_failure": sum(r.get("outcome") == "failure" for r in recs),
            "n_unknown": sum(r.get("outcome") == "unknown" for r in recs),
            "by_role": by_role})
        per_cond[ck] = len(recs)
    rmis = [{"rerun_id": n.get("episode_id"),
             "rerun_of": n.get("rerun_of"),
             "main_outcome": by_id[str(n.get("rerun_of"))].get("outcome"),
             "rerun_outcome": n.get("outcome")}
            for n in srerun if str(n.get("rerun_of")) in by_id and
            by_id[str(n.get("rerun_of"))].get("outcome") != n.get("outcome")]
    ind = [n for n in host if n["role"] == "independent_rerun"]
    ind_bad = []
    for n in ind:
        tgt = by_id.get(str(n.get("rerun_of")))
        if tgt is None:
            ind_bad.append({"rerun_id": n.get("episode_id"),
                            "reason": "missing_main"})
        elif tgt.get("outcome") != n.get("outcome"):
            ind_bad.append({"rerun_id": n.get("episode_id"),
                            "rerun_of": n.get("rerun_of"),
                            "main_outcome": tgt.get("outcome"),
                            "rerun_outcome": n.get("outcome")})
    independent = {"present": bool(ind), "n": len(ind),
                   "consistent": bool(ind and not ind_bad),
                   "mismatches": ind_bad}
    roles = {"main": len(main), "solver_rerun": len(srerun),
             "independent_rerun": len(ind), "hidden": len(host) - len(ind)}
    if invalid:
        roles["invalid"] = invalid
    return {
        "schema": AGGREGATE_SCHEMA,
        "task_id": task_id,
        "delivery_format_version": DELIVERY_FORMAT_VERSION,
        "n_episodes_total": len(main),
        "n_records_total": len(all_norm),
        "roles": roles,
        "conditions": conditions,
        "denominators": {
            "overall_main": len(main), "per_condition_main": per_cond,
            "solver_rerun": len(srerun), "independent_rerun": len(ind),
            "hidden": len(host) - len(ind)},
        "episode_plan_check": loaded["episode_plan_check"],
        "rerun_mismatches": rmis,
        "independent_rerun": independent,
        "files": loaded["files"],
        "media_bindings": loaded["media_bindings"],
        "episodes": all_norm,
        "extra_fields_declared": list(
            (public_contract or {}).get("extra_fields") or [])
        if isinstance(public_contract, Mapping) else [],
        "warnings": warnings,
        "issues": issues,
    }


from orchestrator.product.delivery_format import (
    CANDIDATE_FIELDS, CLAIM_FIELDS, EPISODE_FIELDS, KB_USAGE_FIELDS,
    MEDIA_ITEM_FIELDS, SUMMARY_FIELDS)


def _field_paths(prefix, fields):
    out = set()
    for f in fields:
        p = f"{prefix}.{f['name']}"
        item = f.get("item")
        if isinstance(item, list):
            out |= _field_paths(p + "[]", item)
        elif isinstance(item, Mapping):
            out.add(p + "[]")
        else:
            out.add(p)
        if f.get("fields"):
            out |= _field_paths(p, f["fields"])
    return out


_BASE_FIELDS = (
    _field_paths("episodes", EPISODE_FIELDS) |
    _field_paths("result_summary", SUMMARY_FIELDS) |
    _field_paths("result_summary.candidates[]", CANDIDATE_FIELDS) |
    _field_paths("result_summary.kb_usage[]", KB_USAGE_FIELDS) |
    _field_paths("result_summary.claims[]", CLAIM_FIELDS) |
    {"aggregate.episode_plan_check", "aggregate.conditions",
     "aggregate.denominators", "episode_plan.conditions",
     "episode_plan.required_measurements"})


def allowed_verifier_fields(public_contract=None):
    base = set(_BASE_FIELDS)
    body = public_contract or {}
    if isinstance(body.get("public_contract"), Mapping) and \
            "episode_plan" not in body:
        body = body["public_contract"]
    for f in body.get("extra_fields") or []:
        if isinstance(f, Mapping) and isinstance(f.get("path"), str):
            base.add(f["path"])
    for req in (body.get("episode_plan") or {}).get(
            "required_measurements") or []:
        if isinstance(req, Mapping) and isinstance(req.get("name"), str):
            base.add(f"episodes.measurements[].{req['name']}")
    return base


def sample_format_must_ok_fields(public_contract=None):
    """接口样例必须生成且 format 必须 ok 的字段集合。

    基础格式字段（_BASE_FIELDS）+ episodes.measurements[] 的 extra_fields /
    required_measurements（样例工作区实际生成）；其它已声明但样例不会生成的
    solver_outputs / 非 measurement extra_fields（如 sim_meta.*）不在此列，
    在接口样例上 format ok=false 记 expected_missing_custom_outputs，不作为冻结失败。
    """
    must = set(_BASE_FIELDS)
    body = public_contract or {}
    if isinstance(body.get("public_contract"), Mapping) and \
            "episode_plan" not in body:
        body = body["public_contract"]
    for f in body.get("extra_fields") or []:
        if isinstance(f, Mapping) and isinstance(f.get("path"), str) and \
                f["path"].startswith("episodes.measurements[]."):
            must.add(f["path"])
    for req in (body.get("episode_plan") or {}).get(
            "required_measurements") or []:
        if isinstance(req, Mapping) and isinstance(req.get("name"), str):
            must.add(f"episodes.measurements[].{req['name']}")
    return must


def classify_verifier_checks(checks, public_contract=None):
    """§3.2：缺分类/format 缺 field/未声明字段 → instrument，其余按 category。"""
    allowed = allowed_verifier_fields(public_contract)
    out = []
    for c in checks:
        if not isinstance(c, Mapping):
            out.append({"class": "instrument", "check_id": None,
                        "reason": "check_not_object"})
            continue
        cid, cat = c.get("id"), c.get("category")
        if cat not in ("format", "observation", "target"):
            out.append({"class": "instrument", "check_id": cid,
                        "reason": "missing_or_invalid_category",
                        "category": cat})
        elif cat == "format" and not str(c.get("field") or "").strip():
            out.append({"class": "instrument", "check_id": cid,
                        "reason": "format_check_missing_field"})
        elif cat == "format" and c.get("field") not in allowed:
            out.append({"class": "instrument", "check_id": cid,
                        "reason": "format_field_not_declared",
                        "field": c.get("field")})
        else:
            out.append({"class": cat, "check_id": cid,
                        "ok": bool(c.get("ok")), "field": c.get("field")})
    return out


def build_interface_sample(workspace, public_contract=None):
    """§3.3：按格式定义+extra_fields+episode_plan 生成结构合法占位工作区。"""
    import json
    from pathlib import Path
    from orchestrator.product.delivery_format import RESULT_SUMMARY_SCHEMA_V2
    ws = Path(workspace)
    (ws / "records").mkdir(parents=True, exist_ok=True)
    body = public_contract or {}
    if isinstance(body.get("public_contract"), Mapping) and \
            "episode_plan" not in body:
        body = body["public_contract"]
    plan = body.get("episode_plan") or {}
    req = plan.get("required_measurements") or []
    extra = [f for f in (body.get("extra_fields") or [])
             if str(f.get("path") or "").startswith("episodes.measurements[].")]
    recs = []
    for ci, cell in enumerate(plan.get("conditions") or []):
        if plan.get("no_episodes"):
            break
        for j in range(int(cell.get("n_main") or 0)):
            meas = [{"name": r["name"], "value": 0.0, "unit": r["unit"],
                     "source": "sim"} for r in req]
            for f in extra:
                nm = str(f["path"]).split(".", 1)[1]
                if not any(m["name"] == nm for m in meas):
                    val = 0.0 if f.get("type") in ("number", "integer") \
                        else (True if f.get("type") == "boolean"
                              else "placeholder")
                    meas.append({"name": nm, "value": val,
                                 "unit": f.get("unit") or "1",
                                 "source": "sim"})
            recs.append({"episode_id": f"sample-c{ci}-p{j}",
                         "condition": cell["key"], "outcome": "unknown",
                         "measurements": meas, "media": [],
                         "sampled_at": "2026-01-01T00:00:00Z"})
    (ws / "records" / "episodes.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) +
        ("\n" if recs else ""), encoding="utf-8")
    if plan.get("no_episodes"):
        (ws / "records" / "NO_EPISODES.md").write_text(
            str(plan.get("reason") or "no episodes"), encoding="utf-8")
    bl = body.get("claim_baseline") if isinstance(
        body.get("claim_baseline"), Mapping) else {}
    comp = bl.get("comparison") if isinstance(bl.get("comparison"),
                                              Mapping) else {}
    comps = bl.get("components") or [{"name": "sample",
                                      "origin": "missing"}]
    claims = [{"id": "sample-c1", "statement": "placeholder",
               "proof_goal": body.get("proof_goal_min") or "paper_claim",
               "work": [], "source": "", "components": comps,
               "comparison": {k: comp.get(k, "unknown") for k in
                              ("data", "metric", "budget")},
               "evidence": []}]
    cand = {"id": "sample-c1", "title": "placeholder", "problem": "p",
            "approach": "a", "applicable_conditions": "c",
            "failed_attempts": "f", "limitations": "l",
            "content": "placeholder"}
    summary = {"schema": RESULT_SUMMARY_SCHEMA_V2, "answer": "placeholder",
               "limits": [], "unknowns": [], "rerun_entry": "", "media": [],
               "candidates": [cand], "kb_usage": [], "claims": claims}
    (ws / "result_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    return {"workspace": str(ws), "n_episodes": len(recs)}



_CAND_BODY_KEYS = ("id", "title", "problem", "approach",
                   "applicable_conditions", "failed_attempts", "limitations",
                   "content", "entry")


def candidate_version_digest(cand):
    body = {k: str(cand.get(k, "")) for k in _CAND_BODY_KEYS}
    body["qualification"] = str(cand.get("qualification", ""))
    body["files"] = [
        {"relpath": f.get("relpath", ""), "sha256": f.get("sha256", ""),
         "text_sha256": hashlib.sha256(
             str(f.get("text", "")).encode("utf-8")).hexdigest()
         if "text" in f else str(f.get("text_sha256", ""))}
        for f in (cand.get("files") or []) if isinstance(f, Mapping)]
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def qualify_candidates(candidates, qualification):
    out = []
    for c in candidates:
        if not isinstance(c, Mapping):
            continue
        c2 = dict(c)
        c2["qualification"] = str(qualification)
        c2["candidate_version_digest"] = candidate_version_digest(c2)
        out.append(c2)
    return out


_CMP_RANK = {"same": 0, "different": 1, "unknown": 2}
_ORG_RANK = {"upstream": 0, "modified": 1, "independent": 2,
             "substitute": 3, "missing": 4}


def _merge_comparison(decl, rep):
    decl = decl if isinstance(decl, Mapping) else {}
    rep = rep if isinstance(rep, Mapping) else {}
    eff, upgraded = {}, False
    for axis in ("data", "metric", "budget"):
        dv = decl.get(axis) if decl.get(axis) in COMPARISON_VALUES else "unknown"
        rv = rep.get(axis) if rep.get(axis) in COMPARISON_VALUES else "unknown"
        upgraded = upgraded or _CMP_RANK[rv] < _CMP_RANK[dv]
        eff[axis] = max((dv, rv), key=lambda x: _CMP_RANK[x])
    return eff, upgraded


def _merge_components(decl, rep):
    decl = decl if isinstance(decl, list) else []
    rep = rep if isinstance(rep, list) else []
    dmap = {c.get("name"): c.get("origin") for c in decl
            if isinstance(c, Mapping) and isinstance(c.get("name"), str)}
    rmap = {c.get("name"): c.get("origin") for c in rep
            if isinstance(c, Mapping) and isinstance(c.get("name"), str)}
    out, upgraded = [], False
    for nm in list(dmap) + [n for n in rmap if n not in dmap]:
        if nm in dmap:
            dv = dmap[nm] if dmap[nm] in _ORG_RANK else "missing"
            rv = rmap.get(nm)
            rv = rv if rv in _ORG_RANK else "missing"
            upgraded = upgraded or _ORG_RANK[rv] < _ORG_RANK[dv]
            eff = max((dv, rv), key=lambda x: _ORG_RANK[x])
        else:
            rv, eff = rmap.get(nm), "missing"
            upgraded = upgraded or rv not in (None, "missing")
        out.append({"name": nm, "origin": eff,
                    "declared_origin": dmap.get(nm),
                    "reported_origin": rmap.get(nm)})
    return out, upgraded


def merge_claim_baseline(baseline, claims):
    """设计声明为基准，求解者只能降级，宿主逐维取较差。"""
    warnings, effective = [], []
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
        if isinstance(base_one.get("comparison"), Mapping):
            decl_cmp.update(base_one["comparison"])
        decl_comps = base_one.get("components") if "components" in base_one \
            else ((baseline or {}).get("components") or []
                  if isinstance(baseline, Mapping) else [])
        eff_cmp, up_c = _merge_comparison(decl_cmp, c.get("comparison"))
        eff_comps, up_o = _merge_components(decl_comps, c.get("components"))
        if up_c or up_o:
            warnings.append(f"claim {cid}: solver reported better than "
                            "declared baseline; host kept worse value")
        item = dict(c)
        item["declared"] = {
            "comparison": {k: (decl_cmp or {}).get(k, "unknown")
                           for k in ("data", "metric", "budget")},
            "components": [dict(x) for x in decl_comps
                           if isinstance(x, Mapping)]}
        item["reported"] = {"comparison": c.get("comparison"),
                            "components": c.get("components")}
        item["effective"] = {"comparison": eff_cmp, "components": eff_comps}
        effective.append(item)
    return {"effective_claims": effective, "warnings": warnings,
            "baseline_declared": baseline is not None}


def infer_proof_goal_min(statement):
    s = (statement or "").lower()
    paper = re.compile(
        r"复现|重现|复刻|还原|论文|原文|原作|原表|原图|作者源码|复现包|同口径|"
        r"同结果|照做|复做|reproduc|replicat|paper|original paper|"
        r"author.{0,20}(?:code|source)")
    research = re.compile(
        r"研究|实验|规律|影响|关系|变化|成功率|失败原因|为什么|如何随|对比|比较|"
        r"分析|评估|测什么|门槛|边界|study|research|experiment|analys|evaluat|"
        r"measur|benchmark|sweep|ablation")
    hits = paper.findall(s)
    if hits:
        return "paper_claim", hits
    hits = research.findall(s)
    if hits:
        return "research", hits
    if not s.strip():
        return "paper_claim", ["empty_statement_strict"]
    return "functional", []


def qualify_claims(claims, *, proof_goal_min="functional", baseline=None,
                   aggregate=None, host_verified_comparison=False,
                   host_verified_claim_ids=()):
    merged = merge_claim_baseline(baseline, claims)
    warnings = list(merged["warnings"])
    if not claims:
        txt = ("未声明主张，复现未验证" if proof_goal_min == "paper_claim"
               else "未声明主张（本单不构成复现主张）")
        return {"text": txt, "tags": ["no_claims"],
                "allowed_reproduction_claim": False, "claims": [],
                "warnings": warnings}
    ind = (aggregate or {}).get("independent_rerun") or {}
    ind_ok = bool(ind.get("present") and ind.get("consistent") is True)
    sentences, tags, allowed = [], [], False
    for c in merged["effective_claims"]:
        pg, cid = c.get("proof_goal"), c.get("id")
        if pg == "research":
            sentences.append("研究结论：本单为研究结论，不构成复现主张。")
            tags.append("research")
            continue
        if pg == "functional":
            sentences.append("功能演示结果：本单不构成复现主张。")
            tags.append("functional")
            continue
        eff = c.get("effective") or {}
        cmpv, comps = eff.get("comparison") or {}, eff.get("components") or []
        if any(cmpv.get(a) != "same" for a in ("data", "metric", "budget")):
            sentences.append(
                "对照条件不一致（data=%s, metric=%s, budget=%s），不构成复现。"
                % (cmpv.get("data"), cmpv.get("metric"), cmpv.get("budget")))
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
                sentences.append("以独立实现复现了该项结果"
                                 "（不等于恢复作者源码）。")
                tags.append("paper_claim_reproduced_independent")
                allowed = True
            else:
                sentences.append("以独立/替代实现实现，但独立复跑未验证或"
                                 "不一致，不宣称复现。")
                tags.append("paper_claim_independent_unverified")
        else:
            sentences.append("对照条件一致，可复现该项结果。")
            tags.append("paper_claim_reproduced")
            allowed = True
        if not (host_verified_comparison or cid in host_verified_claim_ids):
            sentences.append("注：对照条件与组件来源为设计会话声明，"
                             "宿主未独立核实。")
    seen = set()
    uniq = [s for s in sentences if not (s in seen or seen.add(s))]
    return {"text": " ".join(uniq), "tags": tags,
            "allowed_reproduction_claim": allowed,
            "claims": merged["effective_claims"], "warnings": warnings}
