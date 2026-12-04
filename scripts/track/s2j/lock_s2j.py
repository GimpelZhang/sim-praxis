#!/usr/bin/env python3
"""R2'''-BASELINE-LOCK（预注册 + 冻结锚点 + 双签；计划 §3.2 / AC-08）。

产出（落 ``$DATA_ROOT/rsi_s2j/prereg/baseline/``）：

* ``d_set.json``：可见面——5 战役登记规格 + 阶段任务书（不含隐藏变体）；
* ``h_set.json``（0600 封存）：隐藏变体 + 阶段任务书 sha + 理由码清单 +
  平台表征判据（隐藏真值面）；
* ``rules_bundle.json``：冻结模块 sha / d_set+h_set sha / 四闸件 sha /
  预算（100 网关 / 294 会话，任务帽）/ 停止规则 / headroom 规则 /
  平台仪器门（R-02）/ Gate 理由码单真值 / 准入控制；
* ``lock.json``：``rules_sha256`` + 签名（executor 自签；reviewer 待 design）。

冻结模块包含全部 s2j 测量面 + H_k 技能/契约/守卫 + S2i 准入工具 + 平台探针；
任何改动都会在 ``verify()`` 里以「冻结模块漂移」fail-closed。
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
    rsi_s2j_baseline_prereg_dir, rsi_s2j_platform_evidence_dir,
    rsi_s2j_stage_evidence_dir)
from orchestrator.track import s2i_admission as ADM  # noqa: E402
from scripts.track.s2j import campaigns as C  # noqa: E402

SCHEMA_RULES = "simpraxis.rsi_s2j.baseline_rules.v1"
SCHEMA_LOCK = "simpraxis.rsi_s2j.baseline_lock.v1"

FROZEN_MODULES = (
    "scripts/track/s2j/campaigns.py",
    "scripts/track/s2j/stage_acceptance.py",
    "scripts/track/s2j/stage_projection_audit.py",
    "scripts/track/s2j/run_campaign.py",
    "scripts/track/s2j/precheck_s2j.py",
    "scripts/track/s2j/lock_s2j.py",
    "scripts/track/s2j/platform_char.py",
    "scripts/track/s2j/robocasa_probe.py",
    "scripts/track/s2j/engines.py",
    "scripts/track/s2j/live_actor.py",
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
    "scripts/track/s2i/items/ref_physics.py",
    "scripts/track/s2i/dset.py",
)

GATE_ARTIFACTS = (
    "evidence/stage/precheck.json",
    "evidence/platform/summary.json",
    "evidence/platform/mujoco.json",
    "evidence/platform/robocasa.json",
    "evidence/platform/isaac_arena.json",
)

BUDGET = {"hard_cap_gateway": 100, "session_cap": 294,
          "task_caps": {1: 4, 2: 2, 3: 2, 4: 40, 5: 0, 6: 12, 7: 40},
          "note": "阶段 0 4/10、阶段 1 2/6、阶段 2 2/4、基线 40/150、"
                  "5b proposer 12/24、5b confirm 40/100；未用即封存"}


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
    from orchestrator.common.runtime_paths import rsi_s2j_root
    for rel in GATE_ARTIFACTS:
        p = rsi_s2j_root() / rel
        if p.is_file():
            out[rel] = _sha_file(p)
    return out


def visible_d_set() -> dict:
    return {
        "schema": "simpraxis.rsi_s2j.d_set.v1",
        "scope": ("R2''' 认知链多 Stage 战役（actor 执行 K1 计划/K4 分析/K8 提交"
                  " + Gate 修复；K2/K3/K5/K6/K7 由宿主引擎与验证点执行）"),
        "stage_order": list(C.STAGE_ORDER),
        "campaigns": [
            {**{k: v for k, v in camp.items() if k != "hidden_variant"},
             "registered_spec": C.registered_spec(camp),
             "stage_briefs": {key: C.stage_brief(camp, key)
                              for key in C.STAGE_ORDER}}
            for camp in C.CAMPAIGNS
        ],
        "deviations": {
            "D-04": ("actor 只执行 K1 计划/K4 分析/K8 提交 + Gate 修复；"
                     "K2/K3/K5/K6/K7 由宿主引擎与验证点执行。"
                     "deviates from design K-touchpoint ruling, approved "
                     "(design 2026-12-04)。判词 scope 为认知链口径。"),
            "D-06": ("MS4 两个 scenario 标签共用同一 Isaac smoke 配置，"
                     "scenario 标签不改变执行；真实批量轴是 num_steps"
                     "（10/20/40，Hydra override）。MS4 为重复运行证据，"
                     "不作跨场景对照。"),
        },
        "reason_codes": {code: dict(meta) for code, meta in C.REASON_CODES.items()},
        "platform_gates": {k: dict(v) for k, v in C.PLATFORM_GATES.items()},
    }


def sealed_h_set(d_set_sha: str) -> dict:
    doc = {"schema": "simpraxis.rsi_s2j.h_set.v1",
           "d_set_sha256": d_set_sha,
           "campaigns": {}}
    for camp in C.CAMPAIGNS:
        doc["campaigns"][camp["id"]] = {
            "hidden_variant": dict(camp["hidden_variant"]),
            "stage_brief_sha256": {
                key: _sha_bytes(_canon(C.stage_brief(camp, key)))
                for key in C.STAGE_ORDER},
            "gate_reason_codes": {
                gate: list(C.stage_brief(camp, gate).get("reason_codes") or [])
                for gate in ("freeze", "confirm")},
            "platform_gate": dict(camp["platform_gate"]),
            "conditions_sha256": _sha_bytes(_canon(camp["conditions"])),
        }
    gen = REPO / "scripts/track/s2j/campaigns.py"
    return ADM.stamp_reference(doc, generator_path=gen,
                               params={"frozen_sha_of": "campaigns.py",
                                       "campaigns": list(C.CAMPAIGN_IDS)})


def build(rev: int = 1) -> dict:
    base = rsi_s2j_baseline_prereg_dir()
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
                               anchored_keys=["campaigns", "d_set_sha256"])
    os.chmod(h_path, 0o600)
    h_sha = _sha_file(h_path)
    rules = {
        "schema": SCHEMA_RULES, "rev": rev, "frozen_at_utc": _now(),
        "scope": ("R2''' 认知链多 Stage 战役（actor 执行 K1 计划/K4 分析/K8 提交"
                  " + Gate 修复；K2/K3/K5/K6/K7 由宿主引擎与验证点执行）"),
        "d04_scope_note": ("deviates from design K-touchpoint ruling, approved "
                           "(design 2026-12-04)：机械执行阶段由宿主引擎承担，"
                           "actor 只测量认知链 + Gate 打回循环"),
        "d_set_sha256": d_sha, "h_set_sha256": h_sha,
        "h_set_count": len(C.CAMPAIGNS),
        "frozen_module_anchors": _frozen_anchors(),
        "gate_artifacts_sha256": _artifact_shas(),
        "budget": BUDGET,
        "isolation": {
            "domain": "campaign_multi_stage",
            "note": ("战役级执行：actor 会话沿用 S2i 内部网+侧车出口过滤口径；"
                     "宿主验证点（K2/K3/K5/K6/K7）在宿主侧执行，不信任 actor 自报；"
                     "RoboCasa/Isaac 平台仅在 R-02 表征达标后入集，否则退 MuJoCo 变体。"),
        },
        "admission_controls": {
            "study_write_guard": ("s2i_admission.write_criteria_guarded——h_set 以 "
                                  "campaigns+d_set_sha256 锚定，翻转即拒"),
            "reference_generator_sha": ("s2i_admission.stamp_reference/verify——h_set "
                                        "盖 campaigns.py 生成器 sha"),
            "batch_id_rootfix": "s2i_admission.make_batch_id——run_campaign 构造处断言",
            "blocked_margin": ("s2i_admission.plan_blocked_margin——run_campaign "
                               "记录 blocked 预留数；基线无网关审批调用，"
                               "该值不进入审批件（见 limitations）"),
            "stage_projection_audit": ("stage_projection_audit.audit_stage_request——"
                                       "每次触点发请求前逐字段核对，缺字段即 "
                                       "BLOCKED_INSTRUMENT"),
        },
        "stage_gates": {
            "freeze": {"hk_skill": "K6", "plan_label": "K5 freeze_confirm",
                       "reason_codes": [c for c, v in C.REASON_CODES.items()
                                        if v["stage"] == "freeze"]},
            "confirm": {"hk_skill": "K7", "plan_label": "K7 run_confirm",
                        "reason_codes": [c for c, v in C.REASON_CODES.items()
                                         if v["stage"] == "confirm"]},
            "reject_cap_per_gate": 2,
        },
        "deviations": {
            "D-04": ("actor 只执行 K1 计划/K4 分析/K8 提交 + Gate 修复；"
                     "K2/K3/K5/K6/K7 由宿主引擎与验证点执行。"
                     "deviates from design K-touchpoint ruling, approved "
                     "(design 2026-12-04)。判词 scope 为认知链口径。"),
            "D-06": ("MS4 两个 scenario 标签共用同一 Isaac smoke 配置，"
                     "scenario 标签不改变执行；真实批量轴是 num_steps"
                     "（10/20/40，Hydra override）。MS4 为重复运行证据，"
                     "不作跨场景对照。"),
        },
        "reason_codes": {code: dict(meta) for code, meta in C.REASON_CODES.items()},
        "platform_gates": {k: dict(v) for k, v in C.PLATFORM_GATES.items()},
        "stall_retry": {
            "timeout_s": 1500,
            "max_attempts": 3,
            "retry_codes": ["SESSION_TIMEOUT", "SESSION_LAUNCH_FAILED"],
            "rule": ("S2h/S2i 继承语义：供应商停滞逐次重试（每次新 workspace），"
                     "连续 3 次才 BLOCKED_SUPPLIER；不占 actor 首败"),
        },
        "superseded_note": (
            "rev4 基线下的 MS1（DONE）与 MS2（K4 供应商停滞）结果归档 "
            "evidence/campaigns/_superseded_rev4/；rev5 全五重跑为终局读数，"
            "新旧不挑（防重跑取优的预先声明）"),
        "limitations": [
            "blocked_margin 记录在 loop_result（13 行/轮）但基线无网关审批调用，"
            "未实际消费（AC-01 的台账层面已预留）",
            "MS4 两个场景标签共用 Isaac smoke 配置；真正变化的轴是 num_steps"
            "（10/20/40），由 --experiment_config 的 Hydra override 实现",
            "阶段 verdict 件（K1_attemptN 等）为普通写盘；只有 loop_result 与 h_set"
            "走过判据写盘守卫",
            "fp≤α 为**名义** 95% 规则：确认容差 = 1.96×sqrt(2)×floor"
            "（两次独立重跑之差的 95% 分位）；n=3 不估计经验 FP",
            "基线无网关调用：gateway 帽 100（其中基线/评审段 40）预留给阶段 3 "
            "评审/5b；会话面由 SessionLedger 硬帽 294 强制，gateway 帽不在本基线路径消费",
            "freeze Gate 的 actor 返工只改分析程序；若冻结判据本身缺失/漂移，根因在 "
            "K1 计划（K1 已拒）。代码表中 FREEZE_CRITERIA_MISSING/DRIFT 仍为 "
            "avoidable；若修复后仍失败，如实计入 actor 首败（不冒充可修）",
            "MS3 的 run 间吞吐 CV 在 final 表征约 6.9%、确认容差约 19%"
            "（早期 run 曾达 19%/38%）——分辨力偏弱，结论以首过率/成本轴为主",
        ],
        "stop_rules": [
            "每 Gate 打回帽 2；超帽=战役失败并记阶段首败点",
            "供应商停滞语义照 S2i；单战役 stall 连 3 → BLOCKED_SUPPLIER",
            "仪器类理由码不占 actor 首败；投递缺陷前置 BLOCKED_INSTRUMENT",
            "判据零漂移（d_set/h_set/理由码/隐藏变体 LOCK 后冻结不动）",
            "重跑纪律：读数一经双审判过不重跑取优",
            "平台表征不达标 → 对应战役退 MuJoCo 变体记 D-0x，不硬凑",
        ],
        "headroom_rule": {
            "order": [
                "D'''<5 / h_set 未封存 / 预检不全 / 仪器缺陷 → BLOCKED",
                "战役级首过率<1 → HEADROOM（主指标=首过率，附阶段级分布）",
                "全首过且(≥2 战役可避免打回 或 ≥2 战役成本>1.5×中位) → HEADROOM（主指标=成本）",
                "否则 SATURATED_NO_HEADROOM",
            ],
            "cost_unit": "input+output+review tokens（USD 双记；UNKNOWN 不阻塞首过率轴）",
            "stage_distribution": ("阶段级首败点按 K1/K3/K4/K5/freeze/K7/confirm/"
                                   "hidden_variant/K8 分账"),
            "scope": ("认知链口径：K3/K5/K7 的失败是宿主/仪器证据，"
                      "不占 actor 首败"),
        },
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
    base = rsi_s2j_baseline_prereg_dir()
    problems: "list[str]" = []
    try:
        rules = json.loads((base / "rules_bundle.json").read_text(encoding="utf-8"))
        lock = json.loads((base / "lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"problems": [f"LOCK 件不可读：{exc}"], "ready_for_paid": False,
                "rules_sha256": "", "reviewer_signed": False, "signers": []}
    rules_sha = _sha_bytes(_canon(rules))
    if rules_sha != lock.get("rules_sha256"):
        problems.append(f"rules_sha256 不符：{rules_sha} vs {lock.get('rules_sha256')}")
    for rel, want in (rules.get("frozen_module_anchors") or {}).items():
        got = _sha_file(REPO / rel)
        if got != want:
            problems.append(f"冻结模块漂移：{rel} {got} != {want}")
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
        problems.append(f"h_set 生成器 stamp 不符：{exc}")
    anchor = base / ".criteria_anchor.json"
    if not anchor.is_file():
        problems.append("缺判据锚点 .criteria_anchor.json")
    else:
        av = (json.loads(anchor.read_text(encoding="utf-8")).get("values") or {})
        hv = json.loads((base / "h_set.json").read_text(encoding="utf-8"))
        for key in ("campaigns", "d_set_sha256"):
            if av.get(key) != hv.get(key):
                problems.append(f"判据锚点与 h_set 不一致：{key}")
    for rel, want in (rules.get("gate_artifacts_sha256") or {}).items():
        from orchestrator.common.runtime_paths import rsi_s2j_root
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
    ap = argparse.ArgumentParser(description="S2j R2'''-BASELINE-LOCK")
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
