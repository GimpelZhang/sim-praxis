#!/usr/bin/env python3
"""S2g 预注册 LOCK（T2-5 流体**独立新预注册**；规则面/战役面）。

独立性（2026-12-01 design 裁决与用户授权）：
* 不塞进 S2f LOCK；根为 ``$SIMPRAXIS_RSI_S2G_ROOT/prereg/{rules,campaign}``，
  S2e/S2f 的 LOCK 目录只读；
* **不继承** Task8 的 85% 入杯率目标、8 轮修复帽与其旧证据：本战役没有入杯率指标，
  没有修复轮次配额，只有「一次复审 + 仅仪器缺陷可补审」纪律；
* 新问题实例（溃坝液柱冲刚性桨）、新对照（无流体 / 假载荷 +5%）、新判据（前沿推进 /
  耦合位移 / 载荷差 / 两路 NC）、新预算（2916，网关 24 / 会话 48）、新停止条件；
* 双签：executor + 独立 reviewer，**必须在首个付费会话之前**。

用法：
  python scripts/track/lock_s2g.py build --rev 1
  python scripts/track/lock_s2g.py sign --signer <name> --role executor|reviewer
  python scripts/track/lock_s2g.py verify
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

from orchestrator.common.runtime_paths import (rsi_s2g_campaign_prereg_dir,  # noqa: E402
                                               rsi_s2g_rules_prereg_dir)
from orchestrator.track import acceptance as A  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402

LOCK_SCHEMA = "simpraxis.rsi_s2g.lock.v1"
RULES_SCHEMA = "simpraxis.rsi_s2g.rules.v1"
CAMPAIGN_SCHEMA = "simpraxis.rsi_s2g.campaign.v1"

FROZEN_MODULES = (
    "orchestrator/track/acceptance.py",
    "orchestrator/track/question_loop.py",
    "orchestrator/track/fluid_study.py",   # 本战役的参考正控仪器（LOCK 时已存在）
    "scripts/track/review_track.py",
    "scripts/track/run_question.py",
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

#: T2-5 的必需证据角色（题面三段：如何引入流体动力学 / 如何与刚体高效耦合 / 边界）。
REQUIRED_ROLES = {
    "T2-5": ["fluid_dynamics", "rigid_fluid_coupling", "coupling_efficiency"],
}

RULES = {
    "segments": {
        # design 2026-12-01 裁决：零 LLM 物理段网关帽 0；网关只用于审查校准/双审/补审
        1: {"name": "s2g_fluid", "gateway": 0, "sessions": 24},
        2: {"name": "s2g_review", "gateway": 16, "sessions": 12},
        3: {"name": "s2g_repair", "gateway": 8, "sessions": 12},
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
        "re_review": "补证后**只复审一次**；FAIL 不反复重审；仅仪器缺陷可动用 repair 段",
    },
    "fluid_scene_contract": {
        "instance": "dam_break_rigid_paddle（液柱溃坝冲击水中刚性桨）",
        "scope": ("流体-刚体耦合**最小实证**；不是人形机器人厨房倒水全任务，"
                  "报告必须写清该边界"),
        "metrics": ["front_advance_m", "paddle_dx_m", "realtime_ratio",
                    "steps_per_s", "n_particles"],
        "particle_cap": 20000,
        "sample_size": ("每条件 NB=8 个 block（seed 0..7；初始位置抖动逐 seed 不同、"
                        "±0.5 mm 线性铺开）；无流体/亚阈/灵敏度锚点与主条件同 NB；"
                        "LOCK 冻结样本量，**不得事后补 block**"),
        "two_levels": "液柱高度 0.10 m vs 0.20 m（载荷两水平）",
        "controls": {
            "no_fluid": ("同场景仅刚体 → 位移必须 ≈0（≤1 mm）；"
                         "**只覆盖 paddle_dx_m**，不覆盖 front_advance_m（无流体时前沿无定义）"),
            "subthreshold_load_perturbation": (
                "+5% 液柱高度（0.105 vs 0.100 m）的**亚阈扰动对照**（不是 no-op）→ "
                "位移差 ≤5 mm 等效带，并要求 CI 非退化"),
            "sensitivity_calibration": (
                "+50% 高度（0.15 m）灵敏度锚点 → 位移差必须 >5 mm，"
                "证明亚阈等效带不是空虚判据"),
        },
        "performance_role": ("coupling_efficiency 是**描述性 MEASURED**（中位数+范围/粒子数/"
                             "机型/预热帧/含位置回读的计时口径），不以 >0 冒充「实时/高效」；"
                             "实测实时比 <1 如实登记慢于实时；若要作可证伪主张须另立预注册阈值。"
                             "实时比以 **GPU 计时为主**（部署相关，全部 NB=8 个 seed，median+范围），"
                             "CPU 计时作复现性参照一并报告；两者都 <1"
                             "；实时比=仿真步进总量/同一次运行墙钟，不混用分子分母"),
        "cross_backend_gate": {
            "why": ("GPU 后端的 SPH 归约跨进程不逐位一致（实测 |Δdx|≈1.4e-5 m、"
                    "|Δfront|≈6e-5 m；use_deterministic_algorithms 亦无效），"
                    "故科学比对在 CPU 后端（逐位可复现）进行；性能量在 GPU 上测"),
            "rule": ("GPU 同样跑全部 NB=8 × 五个条件，与 CPU 同 seed 比对："
                     "① 每指标 |GPU−CPU| ≤ 对应 δ 的 1/5（front ≤0.006 m、dx ≤0.002 m，"
                     "理由：后端偏差不足以翻转判词）；② 六个判词（front/couple/contrast/"
                     "nc_nofluid/nc_sub/sensitivity）在 CPU 与 GPU 上完全一致"),
            "fail": ("不满足 → 不得签字；GPU 性能量只能标 UNVALIDATED_BACKEND，"
                     "不得作为耦合效率证据"),
            "rerun": ("独立复跑=新进程直跑 --scene（无缓存、不复用产物），"
                      "全部 CPU block 逐值 1e-9；性能量不参与逐位比对"),
        },
        "frozen_thresholds": {"front_min_m": "0.03", "coupling_min_m": "0.010",
                              "load_diff_min_m": "0.005", "nc_nofluid_m": "0.001",
                              "nc_subthreshold_m": "0.005"},
        "not_inherited": ["Task8 85% 入杯率目标", "Task8 8 轮修复帽",
                          "Task8 壶/杯网格与 run_5 证据"],
        "tolerance_rule": ("判据 δ 由参考正控（宿主零 LLM）定稿并冻结在本 LOCK；"
                           "actor 自报不得替代宿主复算；注释、常量与 LOCK 三处必须一致"),
    },
    "module_anchor_policy": {
        "frozen_modules": "见 frozen_module_anchors（签前实现的共享仪器与参考正控，sha 逐件钉死）",
        "new_study_modules": ("LOCK 后新建的 study/brief 模块不入 hashed anchors；"
                              "其 sha 由各阶段脚本写 evidence/<task>/module_anchors.json，"
                              "改件即新证据，不回改已签 LOCK"),
        "record_helper": "scripts/track/lock_s2f.py::record_module_anchors",
    },
    "per_task_negative_control": {"T2-5": True},
    "protected_kernel": list(PROTECTED_KERNEL),
    "frozen_module_anchors": {m: hashlib.sha256((REPO / m).read_bytes()).hexdigest()
                              for m in FROZEN_MODULES},
}

CAMPAIGN = {
    "tasks": [
        {"item": "T2-5", "kind": "question", "segment": 1,
         "required_roles": REQUIRED_ROLES["T2-5"],
         "deliverable": ("流体仿真答案报告：SPH 引入方式 + 与刚体动力学耦合实证 "
                         "（宿主复算）+ 效率边界（实时比/步每秒/粒子规模）+ 诚实边界")},
    ],
    "new_prereg_rationale": {
        "why": ("T2-5 与 Task8 的流体负结果不同战役：新实例、新对照、新判据、新预算、"
                "新停止条件；不继承 85% 目标与 8 轮帽"),
        "task8_status": "Stage1 诚实负结果结案（只读，不翻案、不复用其证据）",
        "user_authorization": "2026-11-29 用户裁决「流体另立新预注册」",
    },
    "budget": {"gateway_hard_cap": 24, "session_hard_cap": 48,
               "per_segment": {"1": {"gateway": 0, "sessions": 24},
                               "2": {"gateway": 16, "sessions": 12},
                               "3": {"gateway": 8, "sessions": 12}},
               "raise_policy": "战役中不上调；未用额度不挪用；不继承 S2f 的任何帽"},
    "stop_rules": [
        "参考场景不可测或两水平不可区分 → DESIGN_NOT_READY，改设计不改 δ，不付费",
        "双审 FAIL → 停止，不反复重审；仅仪器缺陷可动用 repair 段（一次）",
        "需要账号/许可/大下载 → 暂停上报，actor 不自行注册或获取",
        "供应商失败 → 占分母、不补考；恢复后断点续跑",
        "出现 skip/xfail/TODO 占位 → 视为未完成，不得结案",
        "预算触顶 → 停止，不中途提帽",
        "新仪器误拒 → 记缺陷编号、修复并加回归；结案前必须清账",
        "禁止复用 Task8 的入杯率目标/8 轮修复帽/run_5 证据作为本战役判据",
    ],
    "r2_gate": {
        "counts_toward_r2_baseline": True,
        "conditions": [
            "T2-5 有宿主验收判词（DONE/ACCEPT）",
            "三个必需角色均有 verdict_source=host 的证据与独立复跑",
            "双通道审查 PASS（无未解决仪器诱发拒收）",
            "答案报告含诚实边界（哪些没有实证、哪些是外推）",
        ],
        "else": "T2-5 不计入 R2 基线；R2-READINESS 保持 BLOCKED",
    },
    "one_round": "一个预注册对应一个判词；本战役不设修复轮次配额（不继承 Task8 的 8 轮帽）",
}


def record_module_anchors(paths: "list[Path]", out: Path) -> dict:
    """把 LOCK 后新建模块的 sha 写入 evidence 侧（不进已签 LOCK）。"""
    doc = {"schema": "simpraxis.rsi_s2g.module_anchors.v1",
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
    rroot = rsi_s2g_rules_prereg_dir()
    croot = rsi_s2g_campaign_prereg_dir()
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
    rroot = rsi_s2g_rules_prereg_dir()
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


def check_frozen_anchors(anchors: "dict[str, str]",
                         *, root: "Path | None" = None) -> "list[str]":
    """重算冻结模块锚点：改件/缺件都必须被 verify 发现（reviewer L-INFO 项）。"""
    base = Path(root) if root is not None else REPO
    problems: "list[str]" = []
    for rel, want in sorted((anchors or {}).items()):
        path = base / rel
        if not path.is_file():
            problems.append(f"ANCHOR_MISSING:{rel}")
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != want:
            problems.append(f"ANCHOR_MISMATCH:{rel}")
    return problems


def verify(*, min_signers: int = 2) -> dict:
    rroot = rsi_s2g_rules_prereg_dir()
    croot = rsi_s2g_campaign_prereg_dir()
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
    # 冻结模块锚点逐件重算（LOCK 之后改冻结件必须报出来）
    problems.extend(check_frozen_anchors(rules.get("frozen_module_anchors") or {}))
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
    ap = argparse.ArgumentParser(description="S2g 流体独立预注册 LOCK")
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
