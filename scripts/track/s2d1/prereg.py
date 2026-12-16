#!/usr/bin/env python3
"""RSI-S2D1 阶段 0 预注册件生成与校验。"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2d1_prereg_dir  # noqa: E402

from scripts.track.s2d1 import instruments as INS  # noqa: E402
from scripts.track.s2d1 import libero_scenes as LS  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def build_prereg(*, instruments_root: "Path | None" = None) -> "dict[str, Any]":
    iroot = Path(instruments_root) if instruments_root else None
    split_meta = {}
    for name in S.SPLIT_ORDER:
        path = (iroot / "splits" / f"{name}.json") if iroot else None
        split_meta[name] = {
            "seed": S.SPLITS[name]["seed"],
            "n": S.SPLITS[name]["n"],
            "visible_to_proposer": S.SPLITS[name]["visible_to_proposer"],
            "manifest_sha256": _sha(path) if path and path.is_file() else None,
            "provenance": S.SPLITS[name].get("provenance", "new seed"),
        }
    return {
        "schema": S.SCHEMA_PREREG,
        "created_iso": utc_now_iso_z(),
        "campaign": S.CAMPAIGN_ID,
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "plan_path": S.PLAN_PATH,
        "plan_sha256": _sha(Path(S.PLAN_PATH)) if Path(S.PLAN_PATH).is_file() else None,
        "model": {
            "main_chain": "LIBERO libero_spatial variant",
            "main_model_id": S.LIBERO_MODEL_ID,
            "main_model_path": S.LIBERO_MODEL_PATH,
            "main_unnorm_key": S.LIBERO_UNNORM_KEY,
            "main_note": S.LIBERO_MODEL_ASSET_NOTE,
            "secondary_chain": "IsaacLab pick-and-place (non-regression / transfer readout)",
            "secondary_model_id": S.ISAAC_MODEL_ID,
            "secondary_scope_rule": S.ISAAC_SCOPE_RULE,
            "sentinels": S.SENTINEL_CHAINS,
            "sentinel_protocol": S.SENTINEL_PROTOCOL,
            "sentinel_note": S.SENTINEL_NOTE,
            "excluded": ["RoboCasa (模型侧分布偏移，宪法闭合)"],
        },
        "splits": split_meta,
        "split_rule": ("单元 = 场景 × 初始状态变体；dev/validation/report_only 各 20；"
                       "validation 复用 S2B1 公开 seed 20261209；"
                       "disjointness 由 instruments.verify 保证"),
        "randomisation": S.RANDOMISATION,
        "evaluation": {
            "thresholds": S.thresholds(),
            "max_steps": S.MAX_STEPS,
            "num_wait_steps": S.NUM_WAIT_STEPS,
            "trials_per_unit": S.TRIALS_PER_UNIT,
            "max_queries_per_episode": S.MAX_QUERIES_PER_EPISODE,
            "max_queries_per_step": S.MAX_QUERIES_PER_STEP,
            "success_rule": ("trajectory_complete = env_success ∧ displacement≥0.05 ∧ "
                             "dist_target≤0.05 ∧ max_penetration≤0.005 ∧ steps≥20 ∧ "
                             "harness_error is None"),
            "h0_definition": "裸 VLA 闭环：harness_h0 透传模块（每步恰好一次真实前向）",
            "frame_keyframes": list(S.FRAME_KEYFRAMES),
            "validation_baseline_note": S.VALIDATION_BASELINE_NOTE,
        },
        "evolution_spec": {
            "mutable_files": list(S.MUTABLE_FILES),
            "mutable_extra_prefix": S.MUTABLE_EXTRA_PREFIX,
            "max_file_bytes": S.MAX_MUTABLE_FILE_BYTES,
            "max_params_bytes": S.MAX_PARAMS_BYTES,
            "max_total_bytes": S.MAX_HARNESS_TOTAL_BYTES,
            "classes": list(S.EVOLUTION_CLASSES),
            "immutable": list(S.IMMUTABLE_SURFACE),
            "interface": S.HARNESS_INTERFACE_NOTE,
            "m_clear_rule": "每回合重载模块 + 新建 Controller（m_t 回合末清空）",
        },
        "stats_gate": {
            "endpoint": "E1",
            "definition": ("y_u = 两试成功率均值 ∈ {0,0.5,1}; d_u = y_child - y_parent; "
                           "T = Σ d_u; 单元级符号置换精确单侧 p (alpha=0.05, H1 子代更优); "
                           "净翻转 = #(d>0) - #(d<0); 双门槛 p<0.05 且净翻转>=2"),
            "alpha": S.ALPHA,
            "min_net_flip": S.MIN_NET_FLIP,
            "permutation_policy": S.PERMUTATION_POLICY,
            "paired_betting_reserved": S.PAIRED_BETTING_RESERVED,
            "parent_cache_rule": (
                "父代验证读取其自身同 harness sha/同 split 种子双试评测结果（缓存）；"
                "同种子双试确定性已由 AC-05 自检（逐动作逐字节一致）证明。"),
        },
        "e2_rule": S.E2_SIGNATURE_RULE,
        "model_side_rule": S.MODEL_SIDE_RULE,
        "model_side_min_c": S.MODEL_SIDE_MIN_C,
        "endpoints": S.ENDPOINTS,
        "verdicts": list(S.VERDICTS),
        "verdict_rules": S.VERDICT_RULES,
        "blind_classification": {
            "labels": list(S.CLASS_LABELS),
            "rubric": S.CLASS_RUBRIC,
            "decision_rules": S.CLASS_DECISION_RULES,
            "object": "基线 y_parent<1 的单元（dev + validation；report-only 不分类）",
            "isolation": "validation C/M 绝不进入 proposer 输入；proposer 仅见 dev C 清单",
            "freeze_point": "阶段 2 开跑前冻结 review/classified_units.json",
        },
        "rounds": {
            "max_rounds": S.MAX_ROUNDS,
            "stop_after_consecutive_no_inherit": S.STOP_AFTER_CONSECUTIVE_NO_INHERIT,
            "sequence": ["proposer_session", "diff_surface_check", "shadow_gate",
                         "paired_eval_validation", "stats_gate", "sentinel_retest_if_inherit",
                         "inherit_or_retain_record"],
            "shadow_gate": ("固定 dev 冒烟集：全部 dev 基线失败单元（至多 5 个）+ "
                            "固定 3 个 dev 基线成功单元（按 seed 选取）；候选须无 harness "
                            "error、动作有限、成功单元 3/3 保持成功，方过 shadow gate。"),
            "proposer_visible_inputs": [
                "EvolutionSpec 面与接口文档", "当前父代 harness 源码",
                "dev 基线证据（汇总/逐单元日志/关键帧）", "dev C 类失败清单",
                "历史轮 proposal 记录与继承/保留决定（不含 validation 逐单元数据）"],
            "proposer_forbidden_inputs": [
                "validation / report-only manifest 或结果", "validation C/M 分类",
                "/mnt/artifacts/simpraxis/rsi_s2b1/** 与 KB"],
        },
        "budget": S.budget(),
        "session_cap_rule": (
            "planned_total=18 (阶段0 2 + 阶段1 2 + 阶段2 8 + 阶段3 4 + 储备 2); "
            "session_cap=24; actor_session_cap(14)+review_sessions_budget(10)=24; "
            "gateway_cap=60"),
        "report_sections": list(S.REPORT_SECTIONS),
        "kb_recovery": "终版报告与 H_k 产物经用户签收后按硬规则 3 回收 KB（kb_pins 登记）。",
    }


def validate_prereg(prereg: "dict[str, Any]") -> "list[str]":
    problems: "list[str]" = []
    if prereg.get("schema") != S.SCHEMA_PREREG:
        problems.append("schema mismatch")
    if prereg.get("ledger_phase") != S.LEDGER_PHASE:
        problems.append("ledger_phase != 2925")
    if set((prereg.get("splits") or {})) != set(S.SPLIT_ORDER):
        problems.append("splits mismatch")
    b = prereg.get("budget") or {}
    if b != S.budget():
        problems.append("budget != spec.BUDGET")
    if int(b.get("actor_session_cap", 0)) + int(b.get("review_sessions_budget", 0)) != int(b.get("session_cap", -1)):
        problems.append("actor_session_cap + review_sessions_budget != session_cap")
    if prereg.get("model", {}).get("main_model_id") != S.LIBERO_MODEL_ID:
        problems.append("main model id mismatch")
    if prereg.get("stats_gate", {}).get("alpha") != S.ALPHA:
        problems.append("alpha mismatch")
    if prereg.get("stats_gate", {}).get("min_net_flip") != S.MIN_NET_FLIP:
        problems.append("min_net_flip mismatch")
    if prereg.get("model_side_min_c") != S.MODEL_SIDE_MIN_C:
        problems.append("model_side_min_c mismatch")
    return problems


def write_prereg(prereg: "dict[str, Any]", path: Path) -> Path:
    problems = validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    fsutil.ensure_private_dir(Path(path).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(path),
        json.dumps(dict(prereg), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600)
    return Path(path)


def load_prereg(path: Path) -> "dict[str, Any]":
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 预注册件生成")
    ap.add_argument("--out", default=str(
        Path(rsi_s2d1_prereg_dir()) / "S2D1-PREREG.json"))
    args = ap.parse_args(argv)
    from orchestrator.common.runtime_paths import rsi_s2d1_instruments_dir
    prereg = build_prereg(instruments_root=rsi_s2d1_instruments_dir())
    write_prereg(prereg, Path(args.out))
    print(json.dumps({"prereg": args.out,
                      "problems": validate_prereg(prereg),
                      "splits": prereg["splits"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
