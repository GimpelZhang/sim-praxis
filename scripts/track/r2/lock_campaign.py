#!/usr/bin/env python3
"""R2-CAMPAIGN-LOCK：主指标、H 集、变异/冻结面、配对规则与预算（Gate1 前双签）。

前置：``closeout/r2_baseline.json`` 的 verdict 必须为 ``HEADROOM_AVAILABLE``。
本 LOCK 与 BASELINE-LOCK 分开；双签后才允许 proposer；Gate1 真人批准后才执行。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_r2_campaign_prereg_dir, rsi_r2_closeout_dir)
from orchestrator.track import r2_taskset as TS  # noqa: E402
from scripts.track.r2 import lock_baseline as BL  # noqa: E402

CAMPAIGN_ANCHORS = tuple(BL.FROZEN_MODULES) + (
    "scripts/track/r2/lock_campaign.py",)

LOCK_SCHEMA = "simpraxis.rsi_r2.campaign_lock.v1"
RULES_SCHEMA = "simpraxis.rsi_r2.campaign_rules.v1"

MUTATION_SURFACE = (
    "actor 指令模板（任务书/输出契约文本）",
    "证据清单/审查包构造的公开字段选择（不得改审查仪器与判据）",
    "安装与证据收集辅助工具（容器内脚本；不得加网络出口）",
)
FROZEN_SURFACE = (
    "宿主验收 acceptance.py / 双审 review_track.py / 判据 rubric δ/α/CI",
    "物理服务与 study 仪器（fluid/twin/soft/DR）",
    "Gate/账本/LOCK 机制/任务真值/隐藏变体定义",
    "隔离（内部网络+旁路代理）与泄漏审计",
)
PAIRING = {
    "unit": "task（H 集 5 实例，每实例一对 incumbent/candidate）",
    "same": ("同一 H 集、同一任务书、同一预算、同一隔离；顺序由本 LOCK 固定"),
    "primary_metric": "first_pass_rate",
    "statistics": ("配对符号置换，5 对全同向最小单侧 p=0.03125；"
                   "不足 5 对或方向不一致只报 INCONCLUSIVE"),
    "non_inferiority": ("最终双审不退化、独立复跑一致、隐藏变体不退化、无泄漏、"
                        "无未解决新仪器缺陷；非成本主指标时总成本比≤1.5"),
}
BUDGET = {"proposer": {"gateway": 8, "sessions": 12},
          "confirm": {"gateway": 40, "sessions": 96},
          "raise_policy": "战役中不上调；未用额度不挪用"}
STOP_RULES = (
    "Gate1 未获真人批准 → 不开 proposer",
    "预测签名未兑现 → 保留 incumbent，候选归档",
    "候选越界 → fail-closed，不进入 H 集",
    "预算触顶/供应商失败 → 停止并如实结账，不提帽、不补考",
    "Gate2 打回耗尽 → 保留 incumbent，不第四次重审",
)


def _sha(doc) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build(*, rev: int = 1) -> dict:
    closeout = json.loads((rsi_r2_closeout_dir() / "r2_baseline.json")
                          .read_text(encoding="utf-8"))
    if closeout.get("verdict") != "HEADROOM_AVAILABLE":
        raise SystemExit(json.dumps({"refused": "NO_HEADROOM",
                                     "verdict": closeout.get("verdict")}))
    hset = json.loads((BL.rsi_r2_baseline_prereg_dir() / "h_set.json")
                      .read_text(encoding="utf-8"))
    dset = json.loads((BL.rsi_r2_baseline_prereg_dir() / "d_set.json")
                      .read_text(encoding="utf-8"))
    rules = {
        "schema": RULES_SCHEMA, "rev": rev, "frozen_at_utc": _now(),
        "baseline": {"verdict": closeout.get("verdict"),
                     "primary_metric": closeout.get("primary_metric"),
                     "first_pass_rate": closeout.get("first_pass_rate"),
                     "d_ids": dset.get("d_ids")},
        "h_set_sha256": TS.h_set_sha256(hset), "h_set_count": hset.get("count"),
        "baseline_lock_sha256": BL.verify().get("rules_sha256"),
        "baseline_closeout_sha256": _sha(closeout),
        "proposer_must_not_see_h_set": True,
        "mutation_surface": list(MUTATION_SURFACE),
        "frozen_surface": list(FROZEN_SURFACE),
        "pairing": PAIRING, "budget": BUDGET, "stop_rules": list(STOP_RULES),
        "gate1": {"requirement": "真人飞书卡批准；自批不计",
                  "card": "目标/候选变异面/预算/停止条件"},
        "protected_kernel": list(BL.PROTECTED_KERNEL),
        "frozen_module_anchors": {
            m: hashlib.sha256((REPO / m).read_bytes()).hexdigest()
            for m in CAMPAIGN_ANCHORS},
    }
    rules_sha = _sha(rules)
    root = rsi_r2_campaign_prereg_dir()
    (root / "rules_bundle.json").write_bytes(
        json.dumps(rules, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode())
    lock = {"schema": LOCK_SCHEMA, "rev": rev, "rules_sha256": rules_sha,
            "frozen_at_utc": _now(), "signatures": []}
    (root / "lock.json").write_text(
        json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return {"rules_sha256": rules_sha, "h_set_sha256": rules["h_set_sha256"],
            "root": str(root)}


def sign(*, signer: str, role: str) -> dict:
    if role not in ("executor", "reviewer"):
        raise SystemExit(json.dumps({"refused": "SIGN_ROLE_INVALID"}))
    root = rsi_r2_campaign_prereg_dir()
    p = root / "lock.json"
    lock = json.loads(p.read_text(encoding="utf-8"))
    entry = {"signer": signer, "role": role, "rules_sha256": lock["rules_sha256"],
             "signed_at_utc": _now()}
    sigs = [s for s in lock.get("signatures", []) if s.get("signer") != signer]
    sigs.append(entry)
    lock["signatures"] = sigs
    p.write_text(json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                 encoding="utf-8")
    return entry


def verify(*, min_signers: int = 2) -> dict:
    root = rsi_r2_campaign_prereg_dir()
    lock = json.loads((root / "lock.json").read_text(encoding="utf-8"))
    rules = json.loads((root / "rules_bundle.json").read_text(encoding="utf-8"))
    problems = []
    if lock.get("schema") != LOCK_SCHEMA:
        problems.append("LOCK_SCHEMA")
    if _sha(rules) != lock.get("rules_sha256"):
        problems.append("RULES_CHANGED")
    problems.extend(BL.check_frozen_anchors(rules.get("frozen_module_anchors") or {}))
    # LOW-1：重读 h_set 与 baseline closeout，构建后漂移必须报出
    try:
        hset = json.loads((BL.rsi_r2_baseline_prereg_dir() / "h_set.json")
                          .read_text(encoding="utf-8"))
        if TS.h_set_sha256(hset) != rules.get("h_set_sha256"):
            problems.append("H_SET_CHANGED")
    except (OSError, ValueError):
        problems.append("H_SET_MISSING")
    try:
        closeout = json.loads((rsi_r2_closeout_dir() / "r2_baseline.json")
                              .read_text(encoding="utf-8"))
        if _sha(closeout) != rules.get("baseline_closeout_sha256"):
            problems.append("BASELINE_CLOSEOUT_CHANGED")
        if closeout.get("verdict") != "HEADROOM_AVAILABLE":
            problems.append("BASELINE_NO_HEADROOM")
    except (OSError, ValueError):
        problems.append("BASELINE_CLOSEOUT_MISSING")
    sigs = lock.get("signatures") or []
    if len(sigs) < min_signers:
        problems.append(f"SIGNERS<{min_signers}")
    if len({s.get("signer") for s in sigs}) != len(sigs):
        problems.append("SAME_SIGNER")
    if not any(s.get("role") == "reviewer" for s in sigs):
        problems.append("NO_INDEPENDENT_REVIEWER_SIGN")
    for s in sigs:
        if s.get("rules_sha256") != lock.get("rules_sha256"):
            problems.append(f"SIG_MISMATCH:{s.get('signer')}")
    return {"ok": not problems, "problems": problems,
            "rules_sha256": lock.get("rules_sha256"),
            "signers": [s.get("signer") for s in sigs],
            "roles": [s.get("role") for s in sigs]}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2-CAMPAIGN-LOCK")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_b = sub.add_parser("build"); p_b.add_argument("--rev", type=int, default=1)
    p_s = sub.add_parser("sign")
    p_s.add_argument("--signer", required=True); p_s.add_argument("--role", required=True)
    sub.add_parser("verify")
    args = ap.parse_args(argv)
    if args.cmd == "build":
        print(json.dumps(build(rev=args.rev), ensure_ascii=False, indent=2)); return 0
    if args.cmd == "sign":
        print(json.dumps(sign(signer=args.signer, role=args.role),
                         ensure_ascii=False, indent=2)); return 0
    rep = verify()
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
