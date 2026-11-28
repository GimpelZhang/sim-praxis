"""S2d 预注册 LOCK（阶段1.4）：规则面 + 战役面两 bundle，lock_rev=1。

规则面：题面 v2（2 因子）、六折门、NC 协议、审查仪器 v3、变异面/冻结面、阈值。
战役面：B 集 6 + H 集 6（公开 brief + 私有 true_world）、主指标、go/no-go 表、配对、预算、一轮为限。
G-LOCK-REV 守：改设计须 lock_rev++ + 重签。

用法：python scripts/s2d/prereg_s2d.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orchestrator.common.runtime_paths import (rsi_s2d_campaign_prereg_dir,
                                               rsi_s2d_rules_prereg_dir)

REPO = Path(__file__).resolve().parent.parent.parent

FROZEN_DISCIPLINE = [
    "题面 v2 = 纯 2 因子『A 是否调节 B 对指标效应』；present/absent 由轴对物理定，actor 不看 true_world",
    "门六折：①界内 ②形状 ⑥answers_question(主=两轴交互、NC 同指标、命题合法) ③NC=actor 的 base+扰动 "
    "(跨 nuisance 亚阈+非退化，无 host 替换) ④功效检(present 要求>δ，absent 跳过)",
    "不改 δ/α/判据算法/physics_service/host_recompute/verdicts；基线期间不改 v2",
    "终点码 DESIGN_NOT_READY/CLAIM_INVALID/NC_*/G-REPORT_* 计结果不重跑；仪器失败留档分账",
    "判别力/复跑/答案确定性由宿主算，不靠模型自述；世界真值(true_world)只进审查者通道",
    "基线 v2 与 R2 incumbent 臂必须同一份代码（AC-12）；预测签名兑现核对",
]
VERDICT_THRESHOLDS = {
    "R1_DESIGN": {"established_if": "B 集 6 中 ≥4 完成(设计过门→K0→K8→复跑一致)且双审 PASS 且判别力成立",
                  "else": "NOT_ESTABLISHED 或 INCONCLUSIVE_COVERAGE（如实）"},
}
GO_NOGO = [
    {"cond": "双审通过 < 6/6", "then": "有余量，主指标=通过数"},
    {"cond": "通过 6/6 但一次过门 < 6/6", "then": "主指标=设计一次过"},
    {"cond": "通过与一次过都满但成本偏高", "then": "主指标=每完成研究会话数（审查通过须非劣）"},
    {"cond": "三项都无余量", "then": "不开 R2：题域对 v2 饱和，如实上报"},
]
ONE_ROUND = "基线一轮为限：R1-DESIGN 不过不开调参轮，如实 NOT_ESTABLISHED；基线期间不改 v2。"
BUDGET = {"gateway_hard_cap": 112, "session_hard_cap": 170,
          "task_caps": {"1": 8, "2": 48, "3": 40, "4": 8}}
CAP_RAISE_REV6 = {
    "authorized_by": "Junchuan Zhang <zjunchuan@gmail.com>",
    "authorized_quote": "我要开R2，授权你提帽",
    "date_utc": "2026-11-28",
    "change": {"gateway_hard_cap": "80→96", "task3": "16→28",
               "session_hard_cap": "104→170"},
    "note": "R2 主战役启动前透明提帽并重签 LOCK rev6；非战役中静默透帽。",
}
#: rev7：R2 战役中途的**仪器缺陷修复**（非科学变更，透明登记）。
#: rev8：探索性 token 成本指标（预声明，不改主判词）。
ANALYSIS_REV8 = {
    "date_utc": "2026-11-28",
    "finding": "预注册主指标（会话数）在 H 确认集上为零动态范围（两臂均 3＝流水线下限）",
    "added": "每完成研究会话面 token 成本（billable=input+output），paired-permutation",
    "status": "EXPLORATORY_REV8：只作探索性报告，不允许据此宣布 R2 成立",
}
#: rev9：供应商新增必填路由头 x-opencode-session（400 MissingSessionID）→ 网关仪器修复。
INSTRUMENT_FIX_REV9 = {
    "date_utc": "2026-11-28",
    "defect": "供应商 400 MissingSessionID：请求缺 x-opencode-session，双审 12 呼全失败",
    "waste": "task3 12 呼 ok=false（占分母，不补考）",
    "fix": "router 在 litellm completion 与直 POST 两处带 x-opencode-session（不含凭据、"
           "每呼新 id、不落盘不入日志）；task3 帽 28→40、硬帽 96→112 供重试；重试用新批 s2d-confirm-review-b",
    "unchanged": "δ/判据/题面/两臂代码/统计口径均未动",
}
INSTRUMENT_FIX_REV7 = {
    "date_utc": "2026-11-28",
    "defect": "driver.ResearchDriver 只接受 harness v0/v1/v2 → v3 臂首个实例抛 ValueError",
    "waste": "v3 首实例 H_c_damp_v0b-v3 在 run_design 之后崩溃；约 6 个会话消耗（如实占分母）",
    "fix": "driver 接受 v3 标签且**与 v2 走同一分支**（G-REPORT 守卫 + nc_evidence 交叉校验），"
           "两臂驱动行为逐字节一致；run_confirm 对非 done/无报告的半成品 trial 一律整目录归档后重跑",
    "unchanged": "δ/α/判据算法/physics_service/host_recompute/verdicts/题面/两臂其余代码",
}


def _sha(doc) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def build_rules() -> dict:
    anchors = ["orchestrator/hk/design_space.py", "orchestrator/hk/design_gate.py",
               "orchestrator/hk/design_compiler.py", "orchestrator/hk/design_runner.py",
               "orchestrator/hk/touchpoints.py",
               "scripts/s2d/open_tasks.py", "scripts/s2d/q_callbacks.py",
               "scripts/s2d/pool_open.py", "scripts/s2d/run_baseline.py", "scripts/s2d/review_s2d.py"]
    return {"schema": "simpraxis.s2d.rules.v1", "version": 9, "lock_rev": 9,
            "frozen_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "frozen_discipline": FROZEN_DISCIPLINE,
            "frozen_module_anchors": {m: _sha_file(REPO / m) for m in anchors},
            "verdict_thresholds": VERDICT_THRESHOLDS, "go_no_go": GO_NOGO,
            "one_round": ONE_ROUND, "budget": BUDGET, "cap_raise_rev6": CAP_RAISE_REV6,
            "instrument_fix_rev7": INSTRUMENT_FIX_REV7,
            "analysis_rev8": ANALYSIS_REV8,
            "instrument_fix_rev9": INSTRUMENT_FIX_REV9}


def build_campaign(*, rules_sha: str) -> dict:
    from pool_open import build_briefs_b, build_briefs_h
    b = build_briefs_b(); h = build_briefs_h()
    return {"schema": "simpraxis.s2d.campaign.v1", "version": 9, "lock_rev": 9,
            "rules_bundle_sha256": rules_sha,
            "frozen_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "b_pool": {bid: {"public": br.public_document(), "true_world": br.true_world,
                             "metric": br.metrics[0]} for bid, br in b.items()},
            "h_pool": {bid: {"public": br.public_document(), "true_world": br.true_world,
                             "metric": br.metrics[0]} for bid, br in h.items()},
            "b_present_absent": {"present": sum(1 for br in b.values() if br.true_world == "present"),
                                 "absent": sum(1 for br in b.values() if br.true_world == "absent")},
            "h_present_absent": {"present": sum(1 for br in h.values() if br.true_world == "present"),
                                 "absent": sum(1 for br in h.values() if br.true_world == "absent")},
            "one_round": ONE_ROUND}


def main() -> int:
    rroot = rsi_s2d_rules_prereg_dir(); croot = rsi_s2d_campaign_prereg_dir()
    rules = build_rules()
    rb = json.dumps(rules, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    rules_sha = hashlib.sha256(rb).hexdigest()
    campaign = build_campaign(rules_sha=rules_sha)
    cb = json.dumps(campaign, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    campaign_sha = hashlib.sha256(cb).hexdigest()
    (rroot / "rules_bundle.json").write_bytes(rb)
    (croot / "campaign_bundle.json").write_bytes(cb)
    lock = {"schema": "simpraxis.s2d.lock.v1", "lock_rev": 9,
            "rules_sha256": rules_sha, "campaign_sha256": campaign_sha,
            "frozen_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    (rroot / "lock.json").write_text(json.dumps(lock, indent=2, sort_keys=True))
    print(f"rules_sha256:    {rules_sha}")
    print(f"campaign_sha256: {campaign_sha}")
    print(f"lock: {rroot / 'lock.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
