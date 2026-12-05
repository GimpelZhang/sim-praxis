"""S2-B1 验收四层之①：物理状态判据（主判据；计划 §0.2/§3.0-0.2）。

从仿真器状态直接判读——**不看画面、不问模型**。每 attempt 产出结构化
success record（四字段，计划原文）：

    {object_displacement, final_pose_in_region,
     penetration_violations, trajectory_complete}

阈值在预注册按链钉死（校准跑期间用 ``StateThresholds`` 默认值，LOCK 冻结后
不得漂移，计划 §6.8）。RoboCasa / IsaacLab 适配器只做**字段搬运**，真实读取
发生在宿主执行面（``run_closedloop``）；本模块保持零重依赖、可单测。
"""
from __future__ import annotations

import dataclasses
import math
from typing import Any, Iterable, Mapping, Sequence

SCHEMA = "simpraxis.s2b1.acceptance_state.v1"

#: 四字段单一真值（判据件/loop_result 只认这四个键）。
RECORD_KEYS: "tuple[str, ...]" = (
    "object_displacement",
    "final_pose_in_region",
    "penetration_violations",
    "trajectory_complete",
)


@dataclasses.dataclass(frozen=True)
class StateThresholds:
    """状态判据阈值（校准期默认值；LOCK 后冻结）。"""

    min_displacement: float = 0.05        # m：物体至少移动这么多才算"动了"
    pose_tolerance: float = 0.05          # m：末位姿距目标区中心容差
    max_penetration: float = 0.005        # m：允许的最大接触穿透
    min_trajectory_steps: int = 1         # 轨迹至少这么多步（防脚本回放空转）

    def as_dict(self) -> "dict[str, Any]":
        return dataclasses.asdict(self)


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        raise ValueError(f"维度不一致：{len(a)} vs {len(b)}")
    return math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a, b)))


def build_record(*, initial_position: Sequence[float],
                 final_position: Sequence[float],
                 target_position: Sequence[float],
                 max_penetration: float,
                 trajectory_steps: int,
                 trajectory_complete: bool,
                 thresholds: "StateThresholds | None" = None) -> "dict[str, Any]":
    """由状态读数构造四字段 record（纯函数；不做 success 判定）。"""
    th = thresholds or StateThresholds()
    if trajectory_steps < 0:
        raise ValueError("trajectory_steps 不得为负")
    record = {
        "object_displacement": round(_dist(initial_position, final_position), 9),
        "final_pose_in_region": bool(
            _dist(final_position, target_position) <= th.pose_tolerance),
        "penetration_violations": int(float(max_penetration) > th.max_penetration),
        "trajectory_complete": bool(trajectory_complete),
    }
    # 四字段之外只放非判据元数据，避免消费者误读。
    record["_meta"] = {
        "schema": SCHEMA,
        "final_distance": round(_dist(final_position, target_position), 9),
        "max_penetration": float(max_penetration),
        "trajectory_steps": int(trajectory_steps),
        "thresholds": th.as_dict(),
    }
    return record


def evaluate(record: Mapping[str, Any],
             thresholds: "StateThresholds | None" = None) -> "dict[str, Any]":
    """按四字段判 success；缺字段/类型错 fail-closed 抛错。"""
    th = thresholds or StateThresholds()
    missing = [k for k in RECORD_KEYS if k not in record]
    if missing:
        raise ValueError(f"success record 缺字段：{missing}")
    disp = float(record["object_displacement"])
    checks = {
        "displacement_ok": disp >= th.min_displacement,
        "pose_ok": bool(record["final_pose_in_region"]),
        "penetration_ok": int(record["penetration_violations"]) == 0,
        "trajectory_ok": (bool(record["trajectory_complete"])
                          and int((record.get("_meta") or {}).get(
                              "trajectory_steps", 0)) >= th.min_trajectory_steps),
    }
    return {
        "schema": SCHEMA,
        "success": all(checks.values()),
        "checks": checks,
        "record": {k: record[k] for k in RECORD_KEYS},
        "thresholds": th.as_dict(),
    }


def record_from_robocasa(obs: Mapping[str, Any],
                         thresholds: "StateThresholds | None" = None) -> "dict[str, Any]":
    """RoboCasa 适配器：从宿主采集的 obs 字段搬运（不依赖 robosuite 运行时）。

    必需键：``object_pos_init`` / ``object_pos_final`` / ``target_pos`` /
    ``max_penetration`` / ``trajectory_steps`` / ``trajectory_complete``。
    """
    return build_record(
        initial_position=obs["object_pos_init"],
        final_position=obs["object_pos_final"],
        target_position=obs["target_pos"],
        max_penetration=float(obs["max_penetration"]),
        trajectory_steps=int(obs["trajectory_steps"]),
        trajectory_complete=bool(obs["trajectory_complete"]),
        thresholds=thresholds)


def record_from_isaaclab(state: Mapping[str, Any],
                         thresholds: "StateThresholds | None" = None) -> "dict[str, Any]":
    """IsaacLab 适配器：sim state API 采集后的同形字段搬运。"""
    return build_record(
        initial_position=state["object_pos_init"],
        final_position=state["object_pos_final"],
        target_position=state["target_pos"],
        max_penetration=float(state["max_penetration"]),
        trajectory_steps=int(state["trajectory_steps"]),
        trajectory_complete=bool(state["trajectory_complete"]),
        thresholds=thresholds)


def agreement(actor_claim: Any, evaluation: Mapping[str, Any]) -> "dict[str, Any]":
    """自主判断准确率单次计量：actor 自评 vs 宿主状态真值（AC-04）。"""
    if not isinstance(actor_claim, bool):
        raise ValueError(f"actor_claim 必须是布尔：{actor_claim!r}")
    host = bool(evaluation["success"])
    return {
        "schema": SCHEMA,
        "actor_claim": actor_claim,
        "host_success": host,
        "agree": actor_claim == host,
        "failure_class": None if actor_claim == host else "JUDGE_MISMATCH",
    }


def judge_accuracy(pairs: Iterable[Mapping[str, Any]]) -> "dict[str, Any]":
    """汇总自主判断准确率；空集报 ``n=0``（不得补零冒充）。"""
    n = agree = 0
    for pair in pairs:
        if "agree" not in pair:
            raise ValueError("pair 缺 agree 字段；先过 agreement()")
        n += 1
        agree += bool(pair["agree"])
    return {
        "schema": SCHEMA,
        "n": n,
        "agree": agree,
        "rate": (agree / n) if n else None,
    }
