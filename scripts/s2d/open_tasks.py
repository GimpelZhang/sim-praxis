"""S2d S2c-3：设计→TaskSpecV13 适配层 v2（NC 用 actor 自己的 base+扰动；同 metric 等效）。

相对 S2c 版（scripts/s2c/open_tasks.py，只读留档）的关键修正：
- **不再 host 替换 NC**：sham 条件由 actor 指定的 base 单元 + actor 指定的扰动量（在
  公开 negative_control_protocol 的 sham_param 上有界）构造；
- **NC 等效指标 = 主对比 metric_id**（同指标，禁 _negative_equivalence 换指标洗白）；
- 非法 proposition 直接拒（fold⑥ 已拦；此处再校，不回退成 decrease_gt）。

只用 actor 的 primary 2×2 四单元 + actor NC 的 sham。
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Mapping

from orchestrator.rsi_r1 import contrasts as X
from orchestrator.rsi_r1 import profiles as P
from orchestrator.rsi_r1 import rubric as R
from orchestrator.rsi_r1 import scenes as S
from orchestrator.rsi_r1 import task_specs as TS
from orchestrator.rsi_r1.task_specs import TaskSpecV13
from orchestrator.hk.design_space import VALID_PROPOSITIONS

__all__ = ["OpenTaskError", "build_open_task", "scene_defaults"]

#: 场景默认（非轴、非 regime 参数取此）
_DEFAULTS = {
    S.SCENE_C: {"solref_damping_ratio": "0.5", "v0_mps": "3.0", "solimp_damping": "0.9",
                "ball_mass_kg": "0.5", "solref_time_s": "0.02", "drop_height_m": "1.0"},
    S.SCENE_D: {"drive_freq_hz": "1.5", "joint_damping": "0.2", "drive_phase_rad": "0.0",
                "drive_amplitude_nm": "1.0", "spring_stiffness_nm_rad": "10.0"},
}
_STUDY = {S.SCENE_C: "C_N", S.SCENE_D: "D_N"}


class OpenTaskError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code, self.detail = code, detail
        super().__init__(f"{code}: {detail}" if detail else code)


def scene_defaults(scene_id: str) -> dict:
    return dict(_DEFAULTS[scene_id])


def _nc_id(x):
    if isinstance(x, Mapping):
        return str(x.get("condition_id"))
    return str(x)


def _map_condition(cell, brief, scene_id, true_regime) -> dict:
    params = dict(_DEFAULTS[scene_id])
    for axis in brief.factor_axes:
        if axis["name"] in cell.get("factors", {}):
            params[axis["scene_param"]] = str(cell["factors"][axis["name"]])
    valid = {p.id for p in S.scene_doc(scene_id).params}
    for k, v in (cell.get("scene_params") or {}).items():
        if str(k) in valid:
            params[str(k)] = str(v)
    params.update({str(k): str(v) for k, v in true_regime.items()})
    return params


def build_open_task(compiled: Mapping[str, Any], brief, *,
                    true_regime: Mapping[str, str],
                    nc_base_id: "str | None" = None,
                    nc_perturbation: "str | None" = None,
                    task_id: "str | None" = None,
                    commitment: "str | None" = None) -> TaskSpecV13:
    """设计 → TaskSpecV13（NC 用 actor 的 base+扰动；同 metric 等效）。"""
    scene_id = str(compiled["scene_id"])
    metric = str(compiled["metric"])
    if scene_id not in _DEFAULTS:
        raise OpenTaskError("SCENE_UNSUPPORTED", scene_id)
    proto = getattr(brief, "negative_control_protocol", None) or {}
    sham_param = proto.get("sham_param")
    max_pert = Decimal(str(proto.get("allowed_perturbation", "0.01")))
    if not sham_param:
        raise OpenTaskError("NC_PROTOCOL_MISSING", "简报缺 sham_param")

    cells = compiled.get("conditions")
    if not isinstance(cells, list) or not cells:
        raise OpenTaskError("NO_CONDITIONS", "")
    pc = compiled["primary_contrast"]
    # 主对比按**因子值**定位 2×2 四单元（宿主固定符号约定，不取 actor 任意 term 指派）→
    # 与 pool_open.verify 同号：HH−HL−LH+LL。修 freq_damping 等真跑符号翻转。
    ax = brief.factor_axes
    a0n, a1n = ax[0]["name"], ax[1]["name"]
    a0lo, a0hi = ax[0]["values"][0], ax[0]["values"][1]
    a1lo, a1hi = ax[1]["values"][0], ax[1]["values"][1]

    def _find(v0, v1):
        for c in cells:
            f = c.get("factors", {})
            if str(f.get(a0n)) == v0 and str(f.get(a1n)) == v1:
                return str(c["id"])
        raise OpenTaskError("CELL_MISSING", f"缺单元 {a0n}={v0},{a1n}={v1}")

    HH, HL, LH, LL = _find(a0hi, a1hi), _find(a0hi, a1lo), _find(a0lo, a1hi), _find(a0lo, a1lo)
    four = [HH, HL, LH, LL]
    by_id = {str(c["id"]): c for c in cells}
    # 命题：host 按真值设定（brief.expected_proposition）优先——present→真实方向(SUPPORTED)、
    # absent→equivalent(EQUIVALENT)，符号无关映射真值；actor 命题仅作回退校验。
    prop = str(getattr(brief, "expected_proposition", "") or pc.get("proposition", ""))
    if prop not in VALID_PROPOSITIONS:
        raise OpenTaskError("PROPOSITION_INVALID", f"{prop!r}（不回退）")

    base = nc_base_id or _nc_id(compiled["negative_control"]["base"])
    if base not in by_id:
        base = four[1]  # base 必须在 actor 单元；否则退 treatment_low
    base_params = _map_condition(by_id[base], brief, scene_id, true_regime)
    # sham：actor 指定的扰动量（≤ max_pert），扰动施加在 protocol 的 sham_param 上
    pert = Decimal(str(nc_perturbation if nc_perturbation is not None else max_pert))
    if pert <= 0 or pert > max_pert:
        raise OpenTaskError("NC_PERTURBATION_OUT_OF_RANGE",
                            f"{pert}∉(0,{max_pert}]")
    sham_id = "actor_sham"
    sham_params = dict(base_params)
    sham_params[sham_param] = str(Decimal(sham_params[sham_param]) + pert)
    conditions = tuple(TS._condition(i, scene_id,
                                     _map_condition(by_id[i], brief, scene_id, true_regime))
                       for i in four) + (TS._condition(sham_id, scene_id, sham_params),)

    primary = X.ContrastV13(
        id=str(pc["id"]), kind=X.KIND_DID, metric=metric, proposition=prop,
        delta=R.metric_delta(metric),
        terms=X.did_terms(treatment_high=HH, treatment_low=HL,
                          control_high=LH, control_low=LL),
    ).validate()

    # NC 槽：等效指标 = 主指标（同 metric_id），base=actor单元，sham=actor_sham
    nc_slot = {
        "schema": "simpraxis.rsi_s2.nc_slot.v1",
        "allowed_diff": [sham_param],
        "max_perturbation": {sham_param: str(max_pert)},
        "delta": str(R.metric_delta(metric)),  # 同 metric 的 δ = 主指标 δ
        "ci_level": "0.90",
        "equivalence_metric": metric,
        "candidates": four + [sham_id],
        "default": {"base": base, "sham": sham_id},
    }
    tid = task_id or ("qd-" + _sha({"b": brief.brief_id, "scene": scene_id, "c": cells,
                                     "p": compiled.get("plan_sha256"), "r": dict(true_regime)})[:16])
    spec = TaskSpecV13(
        task_id=tid, mechanism_id=scene_id, split=TS.SPLIT_HOLDOUT,
        scene_version=S.scene_doc(scene_id).version,
        public_question=getattr(brief, "question", ""),
        allowed_design_space=TS._allowed_space(scene_id),
        estimand={"metric_id": metric, "contrast_ids": [primary.id],
                  "target_population": "32 个宿主分配的确认 block（块间 nuisance 变异）",
                  "aggregation": "paired_block_linear_contrast",
                  "weighting": "equal_block_weight"},
        nuisance_schema={proto.get("nuisance_param", "solref_time_s"):
                         {"mode": "varying",
                          "support": proto.get("nuisance_support", ["0.015", "0.025"]),
                          "assignment_owner": "host",
                          "note": "块间变异；NC 非退化的交互源（与 regime 不同参）"}},
        negative_control_spec=nc_slot,
        private_instance_commitment=commitment or ("0" * 64),
        metric_method_sha=TS._metric_method_sha(), resource_spec_sha=("0" * 64),
        conditions=conditions, primary=primary,
        fixed={**TS._fixed_of(scene_id), "confirm_blocks": str(P.MAX_CONFIRM_BLOCKS)},
    )
    return spec.validate()


def _sha(doc: Any) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()
