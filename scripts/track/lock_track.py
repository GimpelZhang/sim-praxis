#!/usr/bin/env python3
"""S2e 两份预注册 LOCK（规则面 / 战役面，分签）——付费段之前冻结。

规则面（rules）：两类协议、验收判据、审查仪器、命题面（含 abs_gt）与不可变内核清单。
战役面（campaign）：首批条目、救援上限、预算与备用额度、停止规则、一轮一判词、
每项 Gate2 打回上限。两件均写 ``frozen_at_utc``，且必须**早于首发付费会话**（AC-09）。

签名：``--sign <role>``（executor/reviewer/verifier）；每签记 bundle sha，
``--verify`` 复算并校验 ≥2 独立签名。与 S2d 同构（``prereg_s2d.py``）。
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

from orchestrator.common.runtime_paths import (rsi_s2e_campaign_prereg_dir,  # noqa: E402
                                               rsi_s2e_rules_prereg_dir)
from orchestrator.rsi_r1 import rubric as R  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402

LOCK_SCHEMA = "simpraxis.rsi_s2e.lock.v1"
RULES_SCHEMA = "simpraxis.rsi_s2e.rules.v1"
CAMPAIGN_SCHEMA = "simpraxis.rsi_s2e.campaign.v1"

FROZEN_MODULES = (
    "orchestrator/track/acceptance.py",
    "orchestrator/track/engineering_loop.py",
    "orchestrator/track/question_loop.py",
    "orchestrator/rsi_r1/rubric.py",
    "orchestrator/hk/verdicts.py",
    "orchestrator/hk/design_space.py",
    "orchestrator/rsi_r1/contrasts.py",
    "orchestrator/hk/touchpoints.py",
    "scripts/track/review_track.py",
    "scripts/track/assemble_pack.py",
    "scripts/track/feasibility_probe.py",
)

#: 受保护内核清单（候选/actor 不可修改；改动即新战役）。
PROTECTED_KERNEL = (
    "credentials ~/access + ~/.bashrc ANTHROPIC_* (硬规则 4)",
    "gateway ledger / budget pause (硬规则 2)",
    "Gate1/Gate2 No Fake Approval 语义",
    "hidden holdout & leakage audit",
    "host independent recompute & rubric δ/α/CI",
    "container isolation & teardown (硬规则 5)",
    "deletion guard (硬规则 6)",
)

RULES = {
    "task_caps": {1: "calib 8", 2: "review 16", 3: "repair 8", 4: "margin 8"},
    "gateway_hard_cap": 40,
    "session_hard_cap": 150,
    "per_item_work_sessions_max": 20,
    "max_repairs_per_item": 3,
    "acceptance_levels_passing": list(A.PASSING_LEVELS),
    "acceptance_reject_codes": [
        A.E_A12_FORGERY, A.E_FAKE_SUCCESS, A.E_FINGERPRINT, A.E_HIDDEN_REGRESSION,
        A.E_RERUN, A.E_README, A.E_MANIFEST, A.E_LOW_LEVEL,
        A.Q_SUBQUESTION_UNANSWERED, A.Q_NO_EMPIRICAL_CLAIM,
        A.Q_CLAIM_UNAUDITED, A.Q_SELF_REPORTED, A.Q_BOUNDARY_MISSING],
    "review_instrument": {
        "channels": {k: dict(v) for k, v in RT.CHANNELS.items()},
        "dimensions_engineering": list(RT.DIMENSIONS_ENGINEERING),
        "dimensions_question": list(RT.DIMENSIONS_QUESTION),
        "merge": "two_accept→PASS；any_reject→FAIL；其余 INCONCLUSIVE（无第三票）",
    },
    "propositions": {
        "legacy": list(R.PROPOSITIONS),
        "all": list(R.ALL_PROPOSITIONS),
        "abs_gt_semantics": {
            "three_value": "U<-δ 或 L>δ → SUPPORTED；-δ<L 且 U<δ → REFUTED；点区间/其余 → INCONCLUSIVE",
            "five_value": "U<-δ 或 L>δ → SUPPORTED；-δ<L 且 U<δ → EQUIVALENT；跨零 → NOT_DETECTED；其余 → INCONCLUSIVE",
            "note": "五值层永不因符号相反判 REFUTED；两层结论不得字符串直等比较",
        },
        "rubric_sha256_legacy": R.rubric_sha256(),
        "rubric_sha256_abs_gt": R.rubric_sha256(include_abs_gt=True),
    },
    "protected_kernel": list(PROTECTED_KERNEL),
    "frozen_module_anchors": {m: hashlib.sha256((REPO / m).read_bytes()).hexdigest()
                              for m in FROZEN_MODULES},
}

CAMPAIGN = {
    "first_batch": [
        {"item": "T1-3", "name": "Gazebo", "track": 1,
         "deliverable": "复现包（官方入门样例 + 隐藏变体 + 独立复跑 + 指纹 + README）",
         "gate2_max_rejects": 2},
        {"item": "T2-6", "name": "触觉传感器", "track": 2,
         "deliverable": "答案报告（法向力实证 + 剪切力设计/边界）",
         "gate2_max_rejects": 2},
    ],
    "rescue": {"max_repairs_per_item": 3,
               "assisted_semantics": "任何救援记 assisted=True，不计入无辅助完成"},
    "budget": {"gateway_hard_cap": 40, "session_hard_cap": 150,
               "reserve": {"gateway_margin_task4": 8, "session_margin": 18},
               "raise_policy": "战役中不得上调；用尽即停，只出 INCONCLUSIVE"},
    "stop_rules": [
        "探针判定首批候选不可行 → 换矩阵里下一项，不降低验收口径",
        "正控或负控不过 → 不进付费；修仪器后重跑正控",
        "修复 3 次仍不过验收 → 该项诚实结案，记首失败点",
        "预算触顶 → 用 LOCK 备用额度；用尽即停",
        "供应商配额耗尽 → 暂停，恢复后断点续跑；失败呼占分母",
        "安装需要账号/许可 → 停下报用户，不由 actor 自行注册",
        "任何对旧负结果的翻案式改动 → 禁止；新实验走新预注册",
    ],
    "one_round": "一个预注册对应一个判词 TRACK-FIRST-BATCH；见到结果后不改题面/判据/验收口径",
    "verdict": "TRACK-FIRST-BATCH：完成数与验收通过数；**不作 R2 主张**",
}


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
    rroot = rsi_s2e_rules_prereg_dir()
    croot = rsi_s2e_campaign_prereg_dir()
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
    rroot = rsi_s2e_rules_prereg_dir()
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
    rroot = rsi_s2e_rules_prereg_dir()
    croot = rsi_s2e_campaign_prereg_dir()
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
    for s in sigs:
        if s.get("rules_sha256") != lock.get("rules_sha256") \
                or s.get("campaign_sha256") != lock.get("campaign_sha256"):
            problems.append(f"SIG_MISMATCH:{s.get('signer')}")
    return {"ok": not problems, "problems": problems,
            "rules_sha256": lock.get("rules_sha256"),
            "campaign_sha256": lock.get("campaign_sha256"),
            "signers": [s.get("signer") for s in sigs],
            "frozen_at_utc": lock.get("frozen_at_utc")}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2e 预注册 LOCK（规则面/战役面）")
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
    report = verify()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
