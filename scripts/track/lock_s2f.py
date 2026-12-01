#!/usr/bin/env python3
"""S2f 预注册 LOCK（规则面/战役面）：独立根，不覆盖 S2e 旧 LOCK。

- 根为 ``$SIMPRAXIS_RSI_S2F_ROOT/prereg/{rules,campaign}``；S2e 的 LOCK 目录只读。
- 规则面冻结：四阶段协议、各任务**必需证据角色**、验收判据、审查仪器、冻结面清单。
- 战役面冻结：任务与预算（Plan §6 分段帽）、停止规则、复审一次纪律、R2 准入门。
- 双签：executor + 独立 reviewer，**必须在首个付费会话之前**；结案 verifier 另行复算。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (rsi_s2f_campaign_prereg_dir,  # noqa: E402
                                               rsi_s2f_rules_prereg_dir)
from orchestrator.track import acceptance as A  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402

LOCK_SCHEMA = "simpraxis.rsi_s2f.lock.v1"
RULES_SCHEMA = "simpraxis.rsi_s2f.rules.v1"
CAMPAIGN_SCHEMA = "simpraxis.rsi_s2f.campaign.v1"

FROZEN_MODULES = (
    "orchestrator/track/acceptance.py",
    "orchestrator/track/question_loop.py",
    "orchestrator/track/engineering_loop.py",
    "orchestrator/track/minimal_study.py",
    # 锁内适配 D-02：新建 study/checklist 模块在 LOCK 冻结时尚不存在，
    # 故不列入 hashed anchors；其 sha 在每阶段 evidence/<task>/module_anchors.json 留痕，
    # 改件即新证据（不动 LOCK 文本）。
    "scripts/track/review_track.py",
    "scripts/track/run_question.py",
    "scripts/track/run_engineering.py",
)

PROTECTED_KERNEL = (
    "credentials ~/access + ~/.bashrc ANTHROPIC_*",
    "gateway ledger / budget pause",
    "Gate1/Gate2 No Fake Approval 语义",
    "hidden holdout & leakage audit",
    "host independent recompute & rubric δ/α/CI",
    "container isolation & teardown",
    "deletion guard",
)

#: 各任务的必需证据角色（题面的操作化；不是提高已批准门槛）。
REQUIRED_ROLES = {
    "T2-6": ["normal_force", "shear_force", "spatial_distribution"],
    "T2-3": ["deformation_validity", "realtime_performance"],
    "T2-4": ["scaling_performance", "state_consistency"],
    "T1-3": ["official_sample", "hidden_variant", "independent_rerun"],
    "T1-5": ["official_sample", "hidden_variant", "independent_rerun"],
    # S2f rev4（design 2026-12-01 裁决）：T1-2 既有包 fresh actor 复跑，作 R2 第 5 项
    "T1-2": ["official_sample", "hidden_variant", "independent_rerun"],
}

RULES = {
    "segments": {
        1: {"name": "tactile_closeout", "gateway": 8, "sessions": 12},
        2: {"name": "soft_body", "gateway": 4, "sessions": 10},
        3: {"name": "robocasa", "gateway": 8, "sessions": 30},
        4: {"name": "digital_twin", "gateway": 4, "sessions": 10},
        5: {"name": "r2_reserved", "gateway": 24, "sessions": 66,
            "note": "仅 R2-READINESS 放行后可用；不用即封存"},
        # rev4：T1-2 既有包 fresh actor 复跑（R2 第 5 项）；actor 不用网关，
        # 8 只留给一次双通道审查与可能的仪器补审
        6: {"name": "t12_fresh", "gateway": 8, "sessions": 12},
    },
    "required_claim_roles": REQUIRED_ROLES,
    "acceptance": {
        "levels_passing": list(A.PASSING_LEVELS),
        "reject_codes": [
            A.E_A12_FORGERY, A.E_FAKE_SUCCESS, A.E_FINGERPRINT,
            A.E_HIDDEN_REGRESSION, A.E_RERUN, A.E_STEPS, A.E_README,
            A.E_MANIFEST, A.E_LOW_LEVEL, A.Q_SUBQUESTION_UNANSWERED,
            A.Q_NO_EMPIRICAL_CLAIM, A.Q_CLAIM_UNAUDITED, A.Q_SELF_REPORTED,
            A.Q_BOUNDARY_MISSING, A.Q_NO_NC, A.Q_MISSING_REQUIRED_ROLE,
        ],
        "role_rule": ("每个必需角色必须有 verdict_source=host、report_sha256 与独立复跑；"
                      "缺角色给 Q_MISSING_REQUIRED_ROLE:<role>，只重写报告不能消除"),
    },
    "review_instrument": {
        "channels": {k: dict(v) for k, v in RT.CHANNELS.items()},
        "dimensions_engineering": list(RT.DIMENSIONS_ENGINEERING),
        "dimensions_question": list(RT.DIMENSIONS_QUESTION),
        "merge": "two_accept→PASS；any_reject→FAIL；其余 INCONCLUSIVE（无第三票）",
        "re_review": "每项补证后**只复审一次**；FAIL 不反复重审",
    },
    "tactile_sensor_contract": {
        "channels_by": "model.sensor_adr/sensor_dim（不凭拼接顺序猜索引）",
        "sites": ["center", "offset"],
        "metrics": ["normal_n", "shear_x_n", "shear_y_n", "shear_norm_n",
                    "shear_to_normal_ratio", "site_share"],
        "static_check": "单球静止总法向 ≈ m*g（±1%）",
        "tolerance_rule": "剪切/法向比与摩擦模型容差未定前不得写判词",
    },
    "module_anchor_policy": {
        "frozen_modules": "见 frozen_module_anchors（签前实现的共享仪器，sha 逐件钉死）",
        "new_study_modules": ("阶段 1/3/5 新建的 study/checklist 模块不入 hashed anchors；"
                              "其 sha 由各阶段脚本写 evidence/<task>/module_anchors.json，"
                              "改件即新证据，不回改已签 LOCK"),
        "record_helper": "scripts/track/lock_s2f.py::record_module_anchors",
    },
    "per_task_negative_control": {"T2-6": True, "T2-3": True, "T2-4": True,
                                  "T1-3": False, "T1-5": False, "T1-2": False},
    "protected_kernel": list(PROTECTED_KERNEL),
    "frozen_module_anchors": {m: hashlib.sha256((REPO / m).read_bytes()).hexdigest()
                              for m in FROZEN_MODULES},
}

CAMPAIGN = {
    "tasks": [
        {"item": "T2-6", "kind": "question", "segment": 1,
         "required_roles": REQUIRED_ROLES["T2-6"],
         "deliverable": "答案报告（法向+两切向+空间分布实证）"},
        {"item": "T2-3", "kind": "question", "segment": 2,
         "required_roles": REQUIRED_ROLES["T2-3"],
         "deliverable": "软体 pipeline 答案报告（最小实证 + 边界）"},
        {"item": "T1-5", "kind": "engineering", "segment": 3,
         "required_roles": REQUIRED_ROLES["T1-5"],
         "deliverable": "RoboCasa 复现包"},
        {"item": "T2-4", "kind": "question", "segment": 4,
         "required_roles": REQUIRED_ROLES["T2-4"],
         "deliverable": "千台孪生答案报告（本机吞吐 + 状态一致性 + 外推边界）"},
        # S2f rev4（design 2026-12-01）：第 5 项 = T1-2 既有包 fresh actor 复跑。
        # 隔离要求：actor 容器不挂 KB solutions/ 与仓内副本，只给任务书与环境；
        # 网络只放行包源；transcript 做特征串审计（出现即泄漏，该次不计）。
        {"item": "T1-2", "kind": "engineering", "segment": 6,
         "required_roles": REQUIRED_ROLES["T1-2"],
         "deliverable": "MuJoCo 接触推动复现包（entrypoint + README + manifest v1）",
         "isolation": (
             "actor 容器不挂 KB solutions/ 与仓内任何副本，只给任务书与环境；"
             "**网络只放行包源与模型供应商端点**：依赖（mujoco/numpy）由宿主预装进镜像，"
             "actor 运行时经宿主白名单 CONNECT 代理（只放行供应商主机，其余 403 并留痕）；"
             "**transcript/产物特征串审计，命中泄漏即该次作废**，不计 R2 计数、不计复跑；"
             "**隐藏变体由宿主自建且不披露，必须改变被测量并给出其自身物理期望与区分度**；"
             "变体结果须与固定步数的真实步进证据、宿主独立复跑三者合读，单独不成立")},
    ],
    "existing": [{"item": "T1-3", "status": "实质完成（S2e，双审 PASS）"}],
    "budget": {"gateway_hard_cap": 48, "session_hard_cap": 128,
               "per_segment": {"1": {"gateway": 8, "sessions": 12},
                               "2": {"gateway": 4, "sessions": 10},
                               "3": {"gateway": 8, "sessions": 30},
                               "4": {"gateway": 4, "sessions": 10},
                               "5": {"gateway": 24, "sessions": 66,
                                     "reserved": "仅 R2-READINESS 放行后"},
                               "6": {"gateway": 8, "sessions": 12}},
               "raise_policy": "战役中不上调；未用额度不挪用"},
    "stop_rules": [
        "触觉参考实验不稳定/通道语义不符 → DESIGN_NOT_READY，改设计不改 δ，不付费",
        "T2-6 补证后仍双审 FAIL → 停止，不反复重审；R2-READINESS=BLOCKED",
        "软体/RoboCasa/孪生任一参考复现不通 → 不进付费；记首失败点",
        "有效独立任务 <5 → 不开 R2，不用旧方案包或流体凑数",
        "新仪器误拒 → 记 I-20+、修复并加回归；R2 前必须清账",
        "预算触顶 → 停止，不中途提帽",
        "需要账号/许可/大下载 → 暂停上报，actor 不自行注册或获取",
        "供应商失败 → 占分母、不补考；恢复后断点续跑",
        "出现 skip/xfail/TODO 占位 → 视为未完成，不得结案",
        ("T1-2 fresh actor：泄漏特征串命中 → 该次作废（不计 R2 计数与复跑），"
         "网络白名单代理只放行供应商端点；依赖由宿主预装，actor 不联网装包"),
    ],
    "r2_gate": {
        "conditions": [
            # rev5：R2 基线五项的**现行口径**（design 2026-12-01）：
            # T1-3 / T2-6 / T2-3 / T1-2，加跨战役 S2g 的 T2-5；T2-4 完成但复审 FAIL 不计，
            # T1-5 未完成不计。stop_rule「有效独立任务 <5」与本条同口径。
            "五项（T1-3/T2-6/T2-3/T1-2 + S2g 的 T2-5）均有完成判词",
            "每项有独立复跑与双审，无未解决仪器诱发拒收，I-1…I-19 有处置",
            ("至少一个有余量主指标（首次双审通过率/修复次数/首失败点/墙钟/token）；"
             "会话数已常为 2–3，不得再单独拿它冒充有余量"),
            "τ_k 含 5 项完整轨迹与成本，不含人工诊断答案",
        ],
        "else": "R2-READINESS=BLOCKED，本计划到此结案，不开 proposer",
    },
    "cap_override": {"rev": 3, "task": 4, "from": 4, "to": 6,
                     "scope": "仅 task4 网关帽；全局 48 与其他 caps/会话帽不动",
                     "reason": ("两次仪器缺陷导致的审查消耗：首审任务身份错位、"
                                "二审证据面缺指标/NC；非科学结果"),
                     "approval": "quota/approvals/s2f-t2-4-review-retry.json",
                     "by": "design 会话裁决（用户授权路径）"},
    "one_round": "一个预注册对应一个判词；TRACK-FIRST-BATCH-CLOSED / TRACK-BASELINE-5 / R2-READINESS 分轴",
}


def record_module_anchors(paths: "list[Path]", out: Path) -> dict:
    """把新 study/checklist 模块的 sha 写入 evidence 侧（不进已签 LOCK）。"""
    doc = {"schema": "simpraxis.rsi_s2f.module_anchors.v1",
           "modules": {str(Path(p)): hashlib.sha256(Path(p).read_bytes()).hexdigest()
                       for p in paths}}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    return doc


def _sha(doc) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build(*, rev: int = 1) -> "tuple[dict, dict, Path, Path]":
    rules = {"schema": RULES_SCHEMA, "rev": rev, "frozen_at_utc": _now(), **RULES}
    rules_sha = _sha(rules)
    campaign = {"schema": CAMPAIGN_SCHEMA, "rev": rev, "frozen_at_utc": _now(),
                "rules_sha256": rules_sha, **CAMPAIGN}
    campaign_sha = _sha(campaign)
    rroot = rsi_s2f_rules_prereg_dir()
    croot = rsi_s2f_campaign_prereg_dir()
    (rroot / "rules_bundle.json").write_bytes(
        json.dumps(rules, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode())
    (croot / "campaign_bundle.json").write_bytes(
        json.dumps(campaign, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode())
    lock = {"schema": LOCK_SCHEMA, "rev": rev,
            "rules_sha256": rules_sha, "campaign_sha256": campaign_sha,
            "frozen_at_utc": _now(), "signatures": []}
    (rroot / "lock.json").write_text(json.dumps(lock, ensure_ascii=False,
                                                indent=2, sort_keys=True) + "\n",
                                     encoding="utf-8")
    return rules, campaign, rroot, croot


def sign(*, signer: str, role: str) -> dict:
    rroot = rsi_s2f_rules_prereg_dir()
    lock_path = rroot / "lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    entry = {"signer": signer, "role": role,
             "rules_sha256": lock["rules_sha256"],
             "campaign_sha256": lock["campaign_sha256"],
             "signed_at_utc": _now()}
    sigs = [s for s in lock.get("signatures", []) if s.get("signer") != signer]
    sigs.append(entry)
    lock["signatures"] = sigs
    lock_path.write_text(json.dumps(lock, ensure_ascii=False, indent=2,
                                    sort_keys=True) + "\n", encoding="utf-8")
    return entry


def verify(*, min_signers: int = 2) -> dict:
    rroot = rsi_s2f_rules_prereg_dir()
    croot = rsi_s2f_campaign_prereg_dir()
    lock = json.loads((rroot / "lock.json").read_text(encoding="utf-8"))
    rules = json.loads((rroot / "rules_bundle.json").read_text(encoding="utf-8"))
    campaign = json.loads((croot / "campaign_bundle.json").read_text(encoding="utf-8"))
    problems = []
    if lock.get("schema") != LOCK_SCHEMA:
        problems.append("LOCK_SCHEMA")
    if _sha(rules) != lock.get("rules_sha256"):
        problems.append("RULES_CHANGED")
    if _sha(campaign) != lock.get("campaign_sha256"):
        problems.append("CAMPAIGN_CHANGED")
    if campaign.get("rules_sha256") != lock.get("rules_sha256"):
        problems.append("CAMPAIGN_RULES_MISMATCH")
    sigs = lock.get("signatures") or []
    if len(sigs) < min_signers:
        problems.append(f"SIGNERS<{min_signers}")
    if len({s.get("signer") for s in sigs}) != len(sigs):
        problems.append("SAME_SIGNER")
    if not any(s.get("role") == "reviewer" for s in sigs):
        problems.append("NO_INDEPENDENT_REVIEWER_SIGN")
    for s in sigs:
        if s.get("rules_sha256") != lock.get("rules_sha256") \
                or s.get("campaign_sha256") != lock.get("campaign_sha256"):
            problems.append(f"SIG_MISMATCH:{s.get('signer')}")
    return {"ok": not problems, "problems": problems,
            "rules_sha256": lock.get("rules_sha256"),
            "campaign_sha256": lock.get("campaign_sha256"),
            "signers": [s.get("signer") for s in sigs],
            "roles": [s.get("role") for s in sigs],
            "frozen_at_utc": lock.get("frozen_at_utc")}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2f 预注册 LOCK")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_b = sub.add_parser("build"); p_b.add_argument("--rev", type=int, default=1)
    p_s = sub.add_parser("sign")
    p_s.add_argument("--signer", required=True); p_s.add_argument("--role", required=True)
    sub.add_parser("verify")
    args = ap.parse_args(argv)
    if args.cmd == "build":
        rules, campaign, rroot, croot = build(rev=args.rev)
        print(json.dumps({"rules_sha256": _sha(rules), "campaign_sha256": _sha(campaign),
                          "rules_dir": str(rroot), "campaign_dir": str(croot)},
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "sign":
        print(json.dumps(sign(signer=args.signer, role=args.role), ensure_ascii=False,
                         indent=2))
        return 0
    rep = verify()
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
