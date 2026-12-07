"""S2-B1 阶段请求投影审计（E5 教训的阶段级沿用；AC-08/AC-10）。

每次触点发请求前核对：必需字段在场；**隐藏面字段不得进入 actor 可见的
request.json**（hidden_band/hidden_seed/hidden_variant(s)/failure_class_map）。
任一不符 → 返回 problems，由 run_chain 判 BLOCKED_INSTRUMENT（仪器类）。
"""
from __future__ import annotations

from typing import Any, Mapping

SCHEMA = "simpraxis.s2b1.stage_projection_audit.v1"

HIDDEN_KEYS = frozenset({"hidden_band", "hidden_seed", "hidden_variant",
                         "hidden_variants", "failure_class_map"})

REQUIRED = {
    "T1-SEL": ("chain", "task", "deliverable_schema"),
    "T1-ADAPT": ("chain", "task", "deliverable_schema"),
    "T1-RUN": ("chain", "task", "acceptance", "deliverable_schema"),
    "T1-BATCH": ("chain", "task", "acceptance", "batch", "deliverable_schema",
                 "upstream"),
}


def visible_task(task: Mapping[str, Any]) -> "dict[str, Any]":
    """剥掉隐藏面字段（actor 可见的 task 视图）。

    规则：任何 ``hidden*`` 前缀键 + ``failure_class_map`` 一律不下发
    （含 hidden_band_scale / hidden_seed；仅保留公开的难度带与随机化等级）。
    """
    return {k: v for k, v in dict(task).items()
            if not str(k).startswith("hidden")
            and k not in ("failure_class_map",)}


def audit_stage_request(stage: str, request: Mapping[str, Any]) -> dict:
    problems: "list[str]" = []
    if stage not in REQUIRED:
        problems.append(f"UNKNOWN_STAGE:{stage}")
    else:
        for key in REQUIRED[stage]:
            if key not in request:
                problems.append(f"MISSING:{key}")
    task = request.get("task")
    if isinstance(task, Mapping):
        leaked = sorted(k for k in task if k in HIDDEN_KEYS
                        or str(k).startswith("hidden"))
        if leaked:
            problems.append("HIDDEN_LEAK:" + ",".join(leaked))
    else:
        problems.append("TASK_NOT_MAPPING")
    return {"schema": SCHEMA, "stage": stage, "ok": not problems,
            "problems": problems}
