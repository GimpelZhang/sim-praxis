#!/usr/bin/env python3
"""R2'''-CAMPAIGN-LOCK（5b proposer；独立预注册）。

依据：rev5 判词 `HEADROOM_AVAILABLE`（首过 4/5，阶段分布 K1:1）+ Gate1 真人
飞书卡（thread `rsi-s2j-5b-gate1-20261205T1855Z`，approve/choice=0，card_form，
空意见经 design 裁定接受；Gate2 必须非空意见）。

5b 实验：**配对确认** H''' 两臂（baseline K1 模板 vs candidate K1 模板），
变异面严格限定为 K1 触点模板/字段清单；维护者不写候选代码。proposer 三件套
（机制假设 / 预测签名 / 限变异面 diff）由独立 proposer 产出；宿主判据、预算、
其他阶段模板不动。

预算：2920 预留 task 6（proposer 12 网关/24 会话）、task 7（确认 40/100）；
硬帽 100/294 不上调。产出：``prereg/campaign/{d_set,h_set(0600),rules_bundle,
lock}.json``。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2j_campaign_prereg_dir, rsi_s2j_root)
from orchestrator.track import s2i_admission as ADM  # noqa: E402
from scripts.track.s2j import campaigns as C  # noqa: E402

SCHEMA_RULES = "simpraxis.rsi_s2j.campaign_rules.v1"
SCHEMA_LOCK = "simpraxis.rsi_s2j.campaign_lock.v1"

FROZEN_MODULES = (
    "scripts/track/s2j/campaigns.py",
    "scripts/track/s2j/stage_acceptance.py",
    "scripts/track/s2j/stage_projection_audit.py",
    "scripts/track/s2j/run_campaign.py",
    "scripts/track/s2j/precheck_s2j.py",
    "scripts/track/s2j/lock_s2j.py",
    "scripts/track/s2j/lock_campaign_5b.py",
    "scripts/track/s2j/platform_char.py",
    "scripts/track/s2j/robocasa_probe.py",
    "scripts/track/s2j/engines.py",
    "scripts/track/s2j/live_actor.py",
    "scripts/track/s2j/propose_5b.py",
    "scripts/track/s2j/run_confirm_5b.py",
    "scripts/track/s2j/run_live.py",
    "scripts/track/s2j/analyze_headroom_s2j.py",
    "scripts/verification/check_s2j_closure.py",
    "orchestrator/hk/skills.py",
    "orchestrator/hk/contracts.py",
    "orchestrator/hk/guards.py",
    "orchestrator/hk/verdicts.py",
    "orchestrator/hk/touchpoints.py",
    "orchestrator/track/s2i_admission.py",
    "orchestrator/track/session_runner.py",
)

GATE_ARTIFACTS = (
    "closeout/verdict.json",
    "closeout/signs.json",
    "evidence/stage/closure_judge.json",
    "evidence/stage/h5_checklist.json",
    "evidence/stage/headroom_judgment.json",
    "evidence/stage/precheck.json",
    "evidence/stage/MS3_K1_delivery_audit.json",
)

BASELINE_VERDICT_SHA = \
    "2c08238260c144426f05889f161b48f894205d08336aaf0ae8422ccb87b379b0"
BASELINE_LOCK_SHA = \
    "94b2acdbe1743dc60f8c2e4e918515bf5639943337b877c66dd61133b78215ab"

GATE1 = {
    "thread": "rsi-s2j-5b-gate1-20261205T1855Z",
    "message_id": "om_x100b7e03d6dd60b4cf52ce1ed2c437a",
    "decision": "approve",
    "choice": 0,
    "source": "card_form",
    "operator_open_id": "ou_a8b9d50c9b14342babd94465e54e2759",
    "human_notes": "",
    "empty_notes_accepted_by_design": True,
    "accept_rationale": (
        "二元卡（P1 开 5b / P2 封存）真实点击 approve+choice=0，operator open_id "
        "在档；空意见不产生歧义。design 2026-12-05 裁定接受。"),
    "gate2_opinion_rule": (
        "Gate2 卡 approve/reject 必须带非空 human_notes；空意见的 Gate2 卡按无效"
        "处理并重发（写进 5b 预注册）。"),
}

PRECONDITIONS = [
    {"id": "P2", "item": "loop_result.cost_usd 缺失哨兵改 null（USD UNKNOWN 不补零）",
     "status": "implemented", "evidence": "run_campaign ActorAdapter.cost_known"},
    {"id": "P3", "item": "确定性平台零宽 CI → INCONCLUSIVE 口径固化",
     "status": "frozen_note", "evidence": "classify_v2 lo==hi→INCONCLUSIVE；claim 轴不作支持/否证"},
    {"id": "P4", "item": "MS3 确认容差/分辨力：claim 轴标非 claim-bearing，只计首过",
     "status": "frozen_note", "evidence": "MS3 tolerance ~19%；5b 判据只用首过/阶段首败"},
    {"id": "P5", "item": "会话账口径：stage 会话 vs launches 分列",
     "status": "implemented", "evidence": "evidence/stage/session_accounting.json"},
]

#: P1（宿主 K1 brief 补 plan_sha256/study）**不进配对两臂**：它与候选变异
#: 作用于同一缺口，入两臂会使基线臂被治好、候选无增量。延后为 post-5b
#: 维护路径（仅 Gate2 reject 候选后由维护者关闭该缺口，不作 R2 自改主张）。
POST_5B_MAINTENANCE = [
    {"id": "P1", "item": "K1 stage_brief outputs/acceptance 显式列 plan_sha256/study",
     "trigger": "仅 Gate2 reject 候选后启用；两臂均使用 rev5 原版 K1 brief",
     "status": "deferred_post_5b",
     "evidence": "campaigns.stage_brief K1 + brief_coverage（代码保留，5b 不启用）"},
]

#: 功率：5 对、每战役滑失率约 20%；基线 1/5 vs 候选 0/5 单侧精确 p=0.5。
POWER = {
    "n_pairs": 5,
    "failure_rate_per_campaign": 0.20,
    "permutation_p_if_baseline_1_candidate_0": 0.5,
    "choice": "a_5_pairs_with_power_qualifier",
    "note": ("5 对下 1 vs 0 的单侧精确符号/置换 p=0.5（双侧 1.0）；"
             "8–10 对在 20% 率下期望仅 1.6–2.0 次基线失败，仍不足显著；"
             "任何显著性主张需新预注册更大 n。"),
    "interpretation": ("null ≠ 候选有害；此功率下多数真效应场景也会测出 null。"
                       "候选 0/5 且基线 ≥1/5 仅作描述性支持，不作显著性主张；"
                       "8–10 对在 20% 率下仍不足显著（期望仅 1.6–2.0 次基线"
                       "失败）；任何显著性主张需另立更大 n 的新预注册。"),
}

VARIATION_SURFACE = {
    "stage": "K1",
    "allowed_candidate_files": ["k1_template.py"],
    "allowed_symbols": ["K1_INSTRUCTIONS", "K1_FIELD_ORDER"],
    "must_not_change": [
        "宿主代码/判据/阈值/预算",
        "K3/K4/K5/K6/K7/K8 触点模板",
        "campaigns d_set/h_set/隐藏变体",
        "模型 ID（硬规则 1）",
    ],
    "note": "维护者不写候选代码；候选由独立 proposer 产出，宿主只做协议校验与配对运行。",
}

PROPOSER_PROTOCOL = {
    "three_pieces": ["mechanism_hypothesis", "prediction_signature",
                     "variation_diff"],
    "candidate_dir": "evidence/campaigns/5b/<candidate_id>/candidate/",
    "candidate_files": ["proposal.json", "k1_template.py"],
    "maintainer_writes_candidate": False,
    "fresh_proposer": True,
    "diff_scope": "只允许 k1_template.py 的 K1_INSTRUCTIONS/K1_FIELD_ORDER",
}

CONFIRMATION_PROTOCOL = {
    "h_set": "H''' = MS1..MS5（五战役）",
    "arms": ["baseline_k1", "candidate_k1"],
    "fresh_actor_per_arm": True,
    "independent_rerun": True,
    "gate2": "真人飞书卡，approve/reject 必须非空意见",
    "accept_rule": (
        "描述性判据：candidate 臂 K1 首败数=0/5 且其他阶段 **actor 首败**=0"
        "（仪器类不计）且 final DONE=5/5；baseline 臂应复现 rev5 原条件"
        "（K1 首败 ≥1/5）。若 baseline 0/5 或 candidate ≥1/5 → "
        "null/inconclusive，Gate2 不得声称候选有效；单侧 p=0.5，"
        "null 不等于候选有害。"),
    "no_cherry_pick": "两臂结果一经双审判过不重跑取优；superseded 只归档。",
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha_file(p: Path) -> str:
    return _sha_bytes(p.read_bytes())


def _canon(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _frozen_anchors() -> dict:
    return {rel: _sha_file(REPO / rel) for rel in FROZEN_MODULES}


def _artifact_shas() -> dict:
    out = {}
    for rel in GATE_ARTIFACTS:
        p = rsi_s2j_root() / rel
        if p.is_file():
            out[rel] = _sha_file(p)
    return out


def visible_d_set() -> dict:
    return {
        "schema": "simpraxis.rsi_s2j.campaign_d_set.v1",
        "scope": ("R2''' 认知链多 Stage 战役（宿主执行引擎跑批量）；5b 配对确认"
                  "变异面=K1 触点模板/字段清单"),
        "baseline": {
            "verdict_path": "closeout/verdict.json",
            "verdict_sha256": BASELINE_VERDICT_SHA,
            "lock_rules_sha256": BASELINE_LOCK_SHA,
            "lock_superseded": True,
            "superseded_reason": ("5b 前置（成本哨兵/覆盖函数/候选支持）推进了代码，"
                                  "rev5 基线锁冻结模块漂移属预期；rev5 判词保持历史，"
                                  "5b 两臂在当前代码 + rev5 原版 K1 brief 上配对"),
            "headroom": "HEADROOM_AVAILABLE（首过 4/5，阶段分布 K1:1）",
        },
        "gate1": dict(GATE1),
        "preconditions": [dict(x) for x in PRECONDITIONS],
        "post_5b_maintenance": [dict(x) for x in POST_5B_MAINTENANCE],
        "power": dict(POWER),
        "variation_surface": dict(VARIATION_SURFACE),
        "proposer_protocol": dict(PROPOSER_PROTOCOL),
        "confirmation_protocol": dict(CONFIRMATION_PROTOCOL),
        "campaigns": [
            {"id": c["id"], "platform": c["platform"],
             "registered_spec": C.registered_spec(c)}
            for c in C.CAMPAIGNS],
        "gate2_opinion_rule": GATE1["gate2_opinion_rule"],
    }


def sealed_h_set(d_set_sha: str) -> dict:
    doc = {
        "schema": "simpraxis.rsi_s2j.campaign_h_set.v1",
        "d_set_sha256": d_set_sha,
        "h_set": list(C.CAMPAIGN_IDS),
        "hidden_variants": {c["id"]: dict(c["hidden_variant"])
                            for c in C.CAMPAIGNS},
        "baseline_observation": {
            "first_pass_count": 4, "n_campaigns": 5,
            "stage_failure_distribution": {"K1": 1},
            "k1_first_failure_count": 1,
            "other_stage_first_failure_count": 0,
            "final_done_count": 5,
        },
        "prediction_signature": {
            "candidate_k1_first_failure_count": 0,
            "candidate_other_stage_first_failure_count": 0,
            "candidate_final_done_count": 5,
            "baseline_no_regression": True,
        },
        "accept_rule": CONFIRMATION_PROTOCOL["accept_rule"],
    }
    gen = REPO / "scripts/track/s2j/campaigns.py"
    return ADM.stamp_reference(doc, generator_path=gen,
                               params={"frozen_sha_of": "campaigns.py",
                                       "campaigns": list(C.CAMPAIGN_IDS),
                                       "gate1_thread": GATE1["thread"]})


def build(rev: int = 1) -> dict:
    base = rsi_s2j_campaign_prereg_dir()
    base.mkdir(parents=True, exist_ok=True)
    d_doc = visible_d_set()
    d_path = base / "d_set.json"
    d_path.write_text(json.dumps(d_doc, ensure_ascii=False, indent=2,
                                 sort_keys=True) + "\n", encoding="utf-8")
    d_sha = _sha_file(d_path)
    h_doc = sealed_h_set(d_sha)
    h_path = base / "h_set.json"
    ADM.write_criteria_guarded(h_path, h_doc,
                               anchor_path=base / ".criteria_anchor.json",
                               anchored_keys=["h_set", "prediction_signature"])
    os.chmod(h_path, 0o600)
    h_sha = _sha_file(h_path)
    rules = {
        "schema": SCHEMA_RULES, "rev": rev, "frozen_at_utc": _now(),
        "scope": ("R2''' 5b proposer 配对确认（变异面=K1 触点模板/字段清单；"
                  "维护者不写候选代码）"),
        "baseline": {
            "verdict_sha256": BASELINE_VERDICT_SHA,
            "lock_rules_sha256": BASELINE_LOCK_SHA,
            "lock_superseded": True,
            "superseded_reason": ("5b 前置推进代码导致 rev5 冻结模块漂移；"
                                  "rev5 判词历史保留，5b 两臂在当前代码 + "
                                  "rev5 原版 K1 brief 上配对"),
            "headroom": "HEADROOM_AVAILABLE（首过 4/5，K1:1）",
        },
        "gate1": dict(GATE1),
        "preconditions": [dict(x) for x in PRECONDITIONS],
        "post_5b_maintenance": [dict(x) for x in POST_5B_MAINTENANCE],
        "power": dict(POWER),
        "variation_surface": dict(VARIATION_SURFACE),
        "proposer_protocol": dict(PROPOSER_PROTOCOL),
        "confirmation_protocol": dict(CONFIRMATION_PROTOCOL),
        "d_set_sha256": d_sha, "h_set_sha256": h_sha,
        "frozen_module_anchors": _frozen_anchors(),
        "gate_artifacts_sha256": _artifact_shas(),
        "budget": {
            "hard_cap_gateway": 100, "session_cap": 294,
            "proposer": {"gateway": 12, "sessions": 24, "task": 6},
            "confirm": {"gateway": 40, "sessions": 100, "task": 7},
            "note": "沿 2920 预留；硬帽不上调，未用即封存",
        },
        "stop_rules": [
            "Gate2 真人飞书卡 approve/reject 必须非空意见；空意见按无效重发",
            "候选 diff 只允许 k1_template.py 的 K1_INSTRUCTIONS/K1_FIELD_ORDER；越界即拒",
            "维护者不写候选代码；proposer 为独立 fresh 会话",
            "宿主判据/阈值/预算/其他阶段模板冻结不动",
            "两臂 fresh actor + 独立复跑；不重跑取优，superseded 只归档",
            "供应商停滞语义沿 rev5（连 3 次才 BLOCKED_SUPPLIER；≥2 战役受阻停）",
            "模型变更仍须硬规则 1（本 LOCK 不含任何模型变更）",
        ],
        "accept_rule": CONFIRMATION_PROTOCOL["accept_rule"],
        "limitations": [
            "MS3 确认容差约 19%，claim 轴非 claim-bearing；5b 判据只用首过/阶段首败",
            "MS1/MS5 确定性平台零宽 CI→INCONCLUSIVE；不作支持/否证",
            "USD 仍可能 UNKNOWN（cost_usd=null，不补零）",
        ],
    }
    r_path = base / "rules_bundle.json"
    r_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2,
                                 sort_keys=True) + "\n", encoding="utf-8")
    rules_sha = _sha_bytes(_canon(rules))
    lock = {"schema": SCHEMA_LOCK, "rev": rev,
            "frozen_at_utc": rules["frozen_at_utc"],
            "rules_sha256": rules_sha,
            "signatures": [{"role": "executor", "rules_sha256": rules_sha,
                            "signed_at_utc": _now(), "signer": "s2j-executor"}]}
    (base / "lock.json").write_text(
        json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return {"rules_sha256": rules_sha, "d_set_sha256": d_sha,
            "h_set_sha256": h_sha, "base": str(base), "rev": rev}


def verify() -> dict:
    base = rsi_s2j_campaign_prereg_dir()
    problems: "list[str]" = []
    try:
        rules = json.loads((base / "rules_bundle.json").read_text(encoding="utf-8"))
        lock = json.loads((base / "lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"problems": [f"CAMPAIGN-LOCK 不可读：{exc}"],
                "ready_for_paid": False, "reviewer_signed": False,
                "signers": [], "rules_sha256": ""}
    rules_sha = _sha_bytes(_canon(rules))
    if rules_sha != lock.get("rules_sha256"):
        problems.append(f"rules_sha256 不符：{rules_sha} vs {lock.get('rules_sha256')}")
    for rel, want in (rules.get("frozen_module_anchors") or {}).items():
        got = _sha_file(REPO / rel)
        if got != want:
            problems.append(f"冻结模块漂移：{rel}")
    if _sha_file(base / "d_set.json") != rules.get("d_set_sha256"):
        problems.append("d_set 漂移")
    if _sha_file(base / "h_set.json") != rules.get("h_set_sha256"):
        problems.append("h_set 漂移")
    if oct((base / "h_set.json").stat().st_mode & 0o777) != "0o600":
        problems.append("h_set 权限非 0600")
    try:
        ADM.verify_reference_stamp(
            json.loads((base / "h_set.json").read_text(encoding="utf-8")),
            generator_path=REPO / "scripts/track/s2j/campaigns.py")
    except ADM.ReferenceStampError as exc:
        problems.append(f"h_set stamp 不符：{exc}")
    anchor = base / ".criteria_anchor.json"
    if not anchor.is_file():
        problems.append("缺判据锚点")
    else:
        av = (json.loads(anchor.read_text(encoding="utf-8")).get("values") or {})
        hv = json.loads((base / "h_set.json").read_text(encoding="utf-8"))
        for key in ("h_set", "prediction_signature"):
            if av.get(key) != hv.get(key):
                problems.append(f"判据锚点与 h_set 不一致：{key}")
    for rel, want in (rules.get("gate_artifacts_sha256") or {}).items():
        p = rsi_s2j_root() / rel
        if not p.is_file():
            problems.append(f"闸件缺失：{rel}")
        elif _sha_file(p) != want:
            problems.append(f"闸件漂移：{rel}")
    roles = {s.get("role") for s in lock.get("signatures") or []}
    if "executor" not in roles:
        problems.append("缺 executor 签")
    if not any(s.get("rules_sha256") == rules_sha
               for s in lock.get("signatures") or []):
        problems.append("无签名绑定当前 rules_sha256")
    reviewer_signed = "reviewer" in roles
    return {"problems": problems, "rules_sha256": rules_sha,
            "reviewer_signed": reviewer_signed, "signers": sorted(roles),
            "ready_for_paid": bool(not problems and reviewer_signed)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2'''-CAMPAIGN-LOCK（5b）")
    ap.add_argument("cmd", choices=("build", "verify"))
    ap.add_argument("--rev", type=int, default=1)
    args = ap.parse_args(argv)
    if args.cmd == "build":
        print(json.dumps(build(rev=args.rev), ensure_ascii=False))
        return 0
    res = verify()
    print(json.dumps(res, ensure_ascii=False))
    return 0 if not res["problems"] else 2


if __name__ == "__main__":
    sys.exit(main())
