"""阶段级投影审计（计划 §0.3 新增第 1 条 / AC-03 / AC-04）。

S2i 的 E5 事故（d_set 机制描述未送达 actor → actor 靠参数名猜机制而失败）在
战役域会发生在**任一阶段**。本模块在每次 actor 触点**发请求前**做逐字段核对：
阶段任务书（`campaigns.stage_brief`）与登记规格的全字段必须**逐值**出现在
实际请求里；缺字段/值漂移 = 投递缺陷（仪器侧，前置拦截，不占 actor 首败）。

审计口径：

* 期望面 = ``expected_stage_request(campaign, stage_key, **payload)``——由宿主
  按单一真值构造（登记规格 + 阶段任务书 + 该阶段产物）；
* 实际面 = 即将写入 ``request.json`` 的 dict；
* ``audit_stage_request`` 递归比较 dict/list/标量，返回 ``problems``（路径级）；
* ``approved=False`` 时执行器必须 **BLOCKED_INSTRUMENT** 停轮（不发给 actor）。

纯函数、零联网、零付费。
"""
from __future__ import annotations

from typing import Any, Mapping

from .campaigns import REASON_CODES, registered_spec, stage_brief

__all__ = ["audit_stage_request", "expected_stage_request", "project_fields",
           "brief_coverage"]

_MAX_PROBLEMS = 64


def _canon(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _canon(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    return value


def _diff(expected: Any, actual: Any, path: str,
          out: "list[dict[str, Any]]") -> None:
    if len(out) >= _MAX_PROBLEMS:
        return
    if isinstance(expected, Mapping):
        if not isinstance(actual, Mapping):
            out.append({"path": path or "$", "kind": "type",
                        "expected": "object", "actual": type(actual).__name__})
            return
        for key in expected:
            child = f"{path}.{key}" if path else str(key)
            if key not in actual:
                out.append({"path": child, "kind": "missing",
                            "expected": _canon(expected[key]), "actual": None})
            else:
                _diff(expected[key], actual[key], child, out)
        return
    if isinstance(expected, (list, tuple)):
        if not isinstance(actual, (list, tuple)):
            out.append({"path": path, "kind": "type", "expected": "list",
                        "actual": type(actual).__name__})
            return
        if len(expected) != len(actual):
            out.append({"path": f"{path}.length", "kind": "length",
                        "expected": len(expected), "actual": len(actual)})
        for i, (e, a) in enumerate(zip(expected, actual)):
            _diff(e, a, f"{path}[{i}]", out)
        return
    if _canon(expected) != _canon(actual):
        out.append({"path": path or "$", "kind": "mismatch",
                    "expected": _canon(expected), "actual": _canon(actual)})


def audit_stage_request(stage_key: str, expected: Mapping[str, Any],
                        actual: Mapping[str, Any]) -> dict[str, Any]:
    """逐字段核对；返回 ``{approved, stage, problems}``。"""
    problems: "list[dict[str, Any]]" = []
    _diff(dict(expected), dict(actual), "", problems)
    return {"approved": not problems, "stage": stage_key,
            "problems": problems,
            "checks": _count_paths(expected),
            "category": "instrument" if problems else "",
            "attribution": "instrument" if problems else "actor"}


def _count_paths(value: Any) -> int:
    if isinstance(value, Mapping):
        return sum(1 + _count_paths(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return sum(_count_paths(v) for v in value)
    return 1


def expected_stage_request(campaign: Mapping[str, Any], stage_key: str,
                           **payload: Any) -> dict[str, Any]:
    """构造某阶段的期望请求面（单一真值；run_campaign 实际发送前审计它）。

    ``payload`` 必须给出该阶段产物（如 K1 的 ``study_plan``、K3 的
    ``plan``、K8 的 ``confirm_result``）；缺失即 KeyError——宿主构造错误
    应当 fail-fast，不得静默省略字段。
    """
    brief = stage_brief(campaign, stage_key)
    reg = registered_spec(campaign)
    if stage_key == "K1":
        body = {"experiment_spec": reg}
    elif stage_key == "K3":
        body = {"batch_plan": payload["plan"]}
    elif stage_key == "K4":
        body = {"run_manifest": payload["manifest"]}
    elif stage_key == "K5":
        body = {"analysis_program": payload["program"]}
    elif stage_key == "freeze":
        body = {"analysis_result": payload["analysis_result"],
                "expected_criteria": {
                    "freeze_criteria": payload["freeze_criteria"],
                    "confirm_criteria": payload["confirm_criteria"]}}
    elif stage_key == "K7":
        body = {"confirm_plan": payload["frozen_plan"]}
    elif stage_key == "confirm":
        body = {"confirm_result": payload["confirm_result"]}
    elif stage_key == "K8":
        body = {"confirm_result": payload["confirm_result"]}
    else:
        raise KeyError(f"未知 S2j 阶段：{stage_key}")
    body["stage_brief"] = brief
    # Gate 理由码随任务书送达（AC-04）：只有 freeze/confirm 阶段带 reason_codes。
    if stage_key in ("freeze", "confirm"):
        codes = brief.get("reason_codes") or []
        for code in codes:
            if code not in REASON_CODES:
                raise KeyError(f"理由码未预注册：{code}")
    return body


#: 每阶段验收函数强制、且必须在阶段任务书中显式列出的字段。
REQUIRED_BRIEF_FIELDS = {
    "K1": ("conditions", "n_block", "hypothesis", "primary_contrast",
           "freeze_criteria", "confirm_criteria", "plan_sha256", "study"),
}


def brief_coverage(campaign: Mapping[str, Any], stage_key: str) -> dict[str, Any]:
    """阶段任务书是否显式覆盖验收函数强制的字段（brief 完备性，非送达性）。"""
    brief = stage_brief(campaign, stage_key)
    text = " ".join(str(x) for x in (brief.get("outputs") or [])) + " " + \
        " ".join(str(x) for x in (brief.get("acceptance") or []))
    required = REQUIRED_BRIEF_FIELDS.get(stage_key, ())
    missing = [f for f in required if f not in text]
    return {"approved": not missing, "stage": stage_key, "missing": missing,
            "required": list(required)}


def project_fields(registered: Mapping[str, Any],
                   delivered: Mapping[str, Any]) -> dict[str, Any]:
    """登记规格全字段 vs actor 实收面（逐项核对；用于 K1 的 E5 型前置拦截）。"""
    problems: "list[dict[str, Any]]" = []
    _diff(dict(registered), dict(delivered), "", problems)
    return {"approved": not problems, "problems": problems,
            "category": "instrument" if problems else "",
            "attribution": "instrument" if problems else "actor"}
