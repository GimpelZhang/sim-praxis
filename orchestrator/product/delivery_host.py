"""C 批宿主侧：汇总（不复制进会话；限定语/检查分类在 C2/C3 接入）。"""
from __future__ import annotations

from typing import Mapping

from orchestrator.product.delivery_format import (
    AGGREGATE_SCHEMA, DELIVERY_FORMAT_VERSION, condition_key,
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
    cand = {"id": "sample-c1", "title": "placeholder", "problem": "p",
            "approach": "a", "applicable_conditions": "c",
            "failed_attempts": "f", "limitations": "l",
            "content": "placeholder"}
    summary = {"schema": RESULT_SUMMARY_SCHEMA_V2, "answer": "placeholder",
               "limits": [], "unknowns": [], "rerun_entry": "", "media": [],
               "candidates": [cand], "kb_usage": [], "claims": []}
    (ws / "result_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False), encoding="utf-8")
    return {"workspace": str(ws), "n_episodes": len(recs)}
