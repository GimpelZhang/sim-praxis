"""C 批宿主侧：汇总（不复制进会话；限定语/检查分类在 C2/C3 接入）。"""
from __future__ import annotations

from typing import Mapping

from orchestrator.product.delivery_format import (
    AGGREGATE_SCHEMA, DELIVERY_FORMAT_VERSION, condition_key,
    validate_workspace)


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
        n = {k: r.get(k) for k in ("episode_id", "condition", "outcome",
                                   "measurements", "media", "sampled_at",
                                   "rerun_of")}
        n["role"] = role
        norm.append(n)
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
            n = {k: r.get(k) for k in ("episode_id", "condition", "outcome",
                                       "measurements", "media", "sampled_at",
                                       "rerun_of")}
            n["role"] = hr["role"]
            host.append(n)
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


def aggregate_issues(aggregate, cls):
    return [x for x in (aggregate.get("issues") or [])
            if isinstance(x, Mapping) and x.get("class") == cls]
