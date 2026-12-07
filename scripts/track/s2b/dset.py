#!/usr/bin/env python3
"""S2-B1 阶段 2：难度定档 + D 集构造 + 隐藏变体封存（计划 §3.1-§3.2）。

**难度校准先行**（doctrine 准入第一条）：D 集只能建在阶段 1 校准读数之上，
``d_set.calibration_sha256`` 指向 calibration.json；``lock_s2b`` 缺此字段即拒。

定档决策规则（预注册写死，计划 §3.1）：
* 两链综合阶段首过率 **≥0.8** → 难度不足 → **升档一轮**（更难场景目标/强制二次
  换模型/更强扰动）再校准，一轮为限；再高则如实记录「incumbent 强于此难度档」；
* **≤0.6** → D 集就建在此难度（每任务=一条链 pattern-1→2 全流程）；
* **0.6–0.8** → 建在此难度，每任务双 fresh 试跑稳定读数。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_baseline_prereg_dir, rsi_s2b1_calibration_evidence_dir)

from scripts.track.s2b import acceptance_state as AS  # noqa: E402
from scripts.track.s2b import failure_taxonomy as FT  # noqa: E402
from scripts.track.s2b import hit_variants as HV  # noqa: E402
from scripts.track.s2b import reachability as REACH  # noqa: E402

SCHEMA_D_SET = "simpraxis.rsi_s2b1.d_set.v1"
SCHEMA_HIDDEN = "simpraxis.s2b1.hidden_variants.v1"

#: D 集候选池（计划 §3.1）；阶段 2 按定档从中取 5。
CANDIDATE_POOL: "dict[str, dict[str, Any]]" = {
    "robocasa_pick": {
        "chain": "robocasa", "platform": "RoboCasa",
        "title": "RoboCasa 复合 PrepareCoffee 随机场景闭环（pattern-1→2）",
        "objective": "复合任务 + 随机厨房场景批量；环境成功谓词 + 状态判据",
        "demo_scenario": {"env_name": "robocasa/PrepareCoffee",
                          "note": "C 档校准链；随机场景由工具链生成"},
        "state_criteria": {"pose": "env_success"},
        "difficulty_band": "hard", "randomization_level": "strong",
        "min_success_rate": 0.5, "hidden_band_scale": 1.0,
        "base_scene": {"xy_m": 0.0, "yaw_rad": 0.0, "size_scale": 1.0,
                       "friction": 1.0},
    },
    "isaaclab_pick": {
        "chain": "isaaclab", "platform": "IsaacLab-Arena",
        "title": "IsaacLab-Arena DROID pick-and-place 随机场景闭环（pattern-1→2）",
        "objective": "DROID pick-and-place + 随机场景批量；状态判据",
        "demo_scenario": {"repo": "/mnt/assets/simpraxis/isaac/IsaacLab-Arena",
                          "scenario": "DROID pick-and-place（随机场景生成）"},
        "state_criteria": {"pose": "point"},
        "difficulty_band": "hard", "randomization_level": "strong",
        "min_success_rate": 0.5, "hidden_band_scale": 1.0,
        "base_scene": {"xy_m": 0.0, "yaw_rad": 0.0, "size_scale": 1.0,
                       "friction": 1.0},
    },
    "maniskill_closedloop": {
        "chain": "maniskill", "platform": "ManiSkill",
        "title": "ManiSkill 闭环升级（历史复现包 → pattern-1）",
        "objective": "抓取/推动到目标区，状态判据过阈",
        "difficulty_band": "mild", "randomization_level": "mild",
        "min_success_rate": 0.35, "hidden_band_scale": 0.5,
        "demo_scenario": {"platform": "ManiSkill", "note": "历史复现包升级为 pattern-1→2 闭环"},
        "state_criteria": {"pose": "point"},
        "base_scene": {"xy_m": 0.0, "yaw_rad": 0.0, "size_scale": 1.0,
                       "friction": 1.0},
    },
    "mujoco_closedloop": {
        "chain": "mujoco", "platform": "MuJoCo",
        "title": "MuJoCo 接触推动闭环（历史复现包 → pattern-1）",
        "objective": "接触推动物体到目标区，状态判据过阈",
        "difficulty_band": "mild", "randomization_level": "mild",
        "min_success_rate": 0.35, "hidden_band_scale": 0.5,
        "demo_scenario": {"platform": "MuJoCo", "note": "历史复现包升级为 pattern-1→2 闭环"},
        "state_criteria": {"pose": "point"},
        "base_scene": {"xy_m": 0.0, "yaw_rad": 0.0, "size_scale": 1.0,
                       "friction": 1.0},
    },
    "libero_variant": {
        "chain": "libero", "platform": "LIBERO",
        "title": "LIBERO 变体（参考实现基础上 pattern-2 加深）",
        "objective": "LIBERO 任务族闭环 + 随机场景批量成功率",
        "difficulty_band": "center", "randomization_level": "medium",
        "min_success_rate": 0.45, "hidden_band_scale": 0.75,
        "demo_scenario": {"platform": "LIBERO", "note": "历史复现包升级为 pattern-1→2 闭环"},
        "state_criteria": {"pose": "point"},
        "base_scene": {"xy_m": 0.0, "yaw_rad": 0.0, "size_scale": 1.0,
                       "friction": 1.0},
    },
    "gazebo_closedloop": {
        "chain": "gazebo", "platform": "Gazebo",
        "title": "Gazebo 闭环升级（历史复现包 → pattern-1）",
        "objective": "Gazebo 机械臂抓取-移动闭环",
        "difficulty_band": "center", "randomization_level": "medium",
        "min_success_rate": 0.45, "hidden_band_scale": 0.75,
        "demo_scenario": {"platform": "Gazebo", "note": "历史复现包升级为 pattern-1→2 闭环"},
        "state_criteria": {"pose": "point"},
        "base_scene": {"xy_m": 0.0, "yaw_rad": 0.0, "size_scale": 1.0,
                       "friction": 1.0},
    },
}

DEFAULT_THRESHOLDS = AS.StateThresholds(min_trajectory_steps=20).as_dict()


class DSetError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def chain_rate(chain_doc: Mapping[str, Any]) -> "tuple[float, int]":
    """单链阶段首过率与阶段数；缺读数 fail-closed。"""
    stages = chain_doc.get("stages") or []
    if not stages:
        raise DSetError("CALIBRATION_STAGES_MISSING", str(chain_doc.get("key")))
    passed = sum(1 for s in stages if bool((s or {}).get("first_attempt")))
    return passed / len(stages), len(stages)


def combined_rate(calibration: Mapping[str, Any]) -> "dict[str, Any]":
    chains = calibration.get("chains") or {}
    if not chains:
        raise DSetError("CALIBRATION_EMPTY", "无 chains 读数")
    total_passed = total_stages = 0
    per_chain = {}
    for key, doc in chains.items():
        rate, n = chain_rate(doc)
        per_chain[key] = {"rate": rate, "stages": n}
        # 用通过数之和/阶段数之和做综合率（不平均率，防小 n 链等权放大）。
        total_passed += round(rate * n)
        total_stages += n
    return {"rate": total_passed / total_stages,
            "passed": total_passed, "stages": total_stages,
            "per_chain": per_chain}


def decision_from_calibration(calibration: Mapping[str, Any],
                              *, upgraded_once: bool = False) -> "dict[str, Any]":
    """预注册定档规则（计划 §3.1）；返回 decision 与理由。"""
    comb = combined_rate(calibration)
    rate = comb["rate"]
    if rate >= 0.8:
        if upgraded_once:
            decision = "RECORD_INCUMBENT_STRONG"
            note = ("升档一轮后仍 ≥0.8：如实记录「incumbent 强于此难度档」，"
                    "不再升档（计划 §3.1 一轮为限）")
        else:
            decision = "UPGRADE_ONE_ROUND"
            note = "两链综合首过率 ≥0.8 → 升档一轮（更难场景目标/强制二次换模型/更强扰动）"
    elif rate <= 0.6:
        decision = "BUILD_AT_THIS_DIFFICULTY"
        note = "综合首过率 ≤0.6 → D 集就建在此难度"
    else:
        decision = "BUILD_WITH_DUAL_TRIAL"
        note = "综合首过率 0.6–0.8 → 建在此难度，每任务双 fresh 试跑稳定读数"
    return {"schema": "simpraxis.s2b1.difficulty_decision.v1",
            "decision": decision, "note": note,
            "combined_rate": comb, "upgraded_once": upgraded_once}


def _task_spec(slug: str, spec: Mapping[str, Any], *, dual_trial: bool,
               hidden_seed: int) -> dict[str, Any]:
    base = spec["base_scene"]
    task = {
        "task_id": slug,
        "chain": spec["chain"],
        "platform": spec["platform"],
        "title": spec["title"],
        "objective": spec["objective"],
        "pattern": "pattern-1→2",
        "dual_trial": bool(dual_trial),
        "state_thresholds": dict(DEFAULT_THRESHOLDS),
        "hidden_band": dict(HV.DEFAULT_BAND),
        "base_scene": dict(base),
        "hidden_seed": int(hidden_seed),
        "stages": ["T1-SEL", "T1-ADAPT", "T1-RUN", "T1-BATCH"],
        "batch_n": 20,
        # C 档定档：随机场景批量 + 强制二次换模型（与校准 C 链同规格）。
        "random_scenes": True,
        "difficulty_band": spec.get("difficulty_band", "center"),
        "randomization_level": spec.get("randomization_level", "medium"),
        "batch_acceptance": {"n": 20,
                             "min_success_rate": float(spec.get("min_success_rate", 0.5))},
        "hidden_band_scale": float(spec.get("hidden_band_scale", 1.0)),
        "upgrade": {"forced_second_model": True,
                    "note": "C 档：随机场景批量 + 强制二次换模型"},
        "demo_scenario": dict(spec.get("demo_scenario") or {}),
        "state_criteria": dict(spec.get("state_criteria") or {}),
        # 失败类归因映射（宿主用；actor 不可见）：信号→八枚举。
        "failure_class_map": {
            "transcript_vram_oom": "VRAM_OOM",
            "transcript_exit_139": "TOOLCHAIN_BUG",
            "adapt_verify_fail": "ADAPT_CRASH",
            "sel_verify_fail": "SEL_WRONG_MODEL",
            "run_objective_unmet": "OBJECTIVE_UNMET",
            "judge_mismatch": "JUDGE_MISMATCH",
            "supplier_timeout": "SUPPLIER_STALL",
            "harness_exception": "HARNESS_BUG",
        },
    }
    return task


def build(*, calibration_path: Path | None = None,
          out_dir: Path | None = None, slugs: "list[str] | None" = None,
          dual_trial: bool = False, upgraded_once: bool = False) -> dict:
    """读校准读数 → 定档 → 构造 d_set.json + hidden_variants.json（0600）。

    升档决策（UPGRADE_ONE_ROUND）时 **不写 D 集**，返回决策件（阶段 1 重跑后再调）。
    """
    calib_path = Path(calibration_path or
                      (rsi_s2b1_calibration_evidence_dir() / "calibration.json"))
    if not calib_path.is_file():
        raise DSetError("CALIBRATION_MISSING", str(calib_path))
    calibration = json.loads(calib_path.read_text(encoding="utf-8"))
    decision = decision_from_calibration(calibration,
                                         upgraded_once=upgraded_once)
    if decision["decision"] == "UPGRADE_ONE_ROUND":
        return {"decision": decision, "built": False,
                "calibration_sha256": _sha_bytes(calib_path.read_bytes())}
    chosen = list(slugs or list(CANDIDATE_POOL))
    if len(chosen) < 5:
        raise DSetError("DSET_TOO_SMALL", f"{len(chosen)} < 5")
    chosen = chosen[:5]
    tasks = []
    hidden = []
    for i, slug in enumerate(chosen):
        if slug not in CANDIDATE_POOL:
            raise DSetError("UNKNOWN_CANDIDATE", slug)
        spec = CANDIDATE_POOL[slug]
        seed = 1000 + i
        task = _task_spec(slug, spec, dual_trial=dual_trial, hidden_seed=seed)
        tasks.append(task)
        scale = float(spec.get("hidden_band_scale", 1.0))
        band = {k: v * scale for k, v in HV.DEFAULT_BAND.items()}
        variants = HV.generate_variants(spec["base_scene"], band=band,
                                        n=20, seed=seed)
        hidden.append({"task_id": slug,
                       "hidden_variant": {"band": dict(HV.DEFAULT_BAND),
                                          "variants": variants}})
    d_doc = {
        "schema": SCHEMA_D_SET,
        "created_iso": utc_now_iso_z(),
        "calibration_sha256": _sha_bytes(calib_path.read_bytes()),
        "difficulty_decision": decision,
        "scope": ("原型任务域 pattern-1→2（闭环 VLA×工具链适配 + 自主判断准确率）；"
                  "隐藏变体由宿主施加，actor 不可见"),
        "tasks": tasks,
        "mutation_surface": {"policy": dict(REACH.POLICY),
                             "per_class": REACH.per_class()},
        "difficulty_bands": {slug: {
            "band": CANDIDATE_POOL[slug].get("difficulty_band", "center"),
            "randomization_level": CANDIDATE_POOL[slug].get("randomization_level", "medium"),
            "min_success_rate": CANDIDATE_POOL[slug].get("min_success_rate", 0.5),
            "hidden_band_scale": CANDIDATE_POOL[slug].get("hidden_band_scale", 1.0),
        } for slug in chosen},
        "edge": ("failure taxonomy 八枚举 + 自主判断准确率副轴；"
                 "5b 变异面按失败类分布定向；可达性见 mutation_surface"),
    }
    out = Path(out_dir or rsi_s2b1_baseline_prereg_dir())
    out.mkdir(parents=True, exist_ok=True)
    d_path = out / "d_set.json"
    fsutil.atomic_write_text(
        d_path, json.dumps(d_doc, ensure_ascii=False, indent=2,
                           sort_keys=True) + "\n", mode=0o600)
    h_path = out / "hidden_variants.json"
    fsutil.atomic_write_text(
        h_path, json.dumps({"schema": SCHEMA_HIDDEN, "tasks": hidden},
                           ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600)
    return {"built": True, "decision": decision, "d_set": str(d_path),
            "hidden_variants": str(h_path),
            "d_set_sha256": _sha_bytes(d_path.read_bytes()),
            "tasks": chosen}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 阶段 2：难度定档 + D 集")
    ap.add_argument("--calibration", default="")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--slugs", default="")
    ap.add_argument("--dual-trial", action="store_true")
    ap.add_argument("--upgraded-once", action="store_true")
    args = ap.parse_args(argv)
    res = build(
        calibration_path=Path(args.calibration) if args.calibration else None,
        out_dir=Path(args.out_dir) if args.out_dir else None,
        slugs=[s.strip() for s in args.slugs.split(",") if s.strip()] or None,
        dual_trial=args.dual_trial, upgraded_once=args.upgraded_once)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("built") or res["decision"]["decision"] == "UPGRADE_ONE_ROUND" else 2


if __name__ == "__main__":
    sys.exit(main())
