#!/usr/bin/env python3
"""S2j 付费基线执行器（阶段 3；LOCK 双签后）。

每战役：真实平台批量（`engines.py`）+ 每 K 触点 fresh actor 会话
（`live_actor.py`）+ 阶段验收/Gate（`run_campaign.py`）。

纪律：
* LOCK 未双签 → 拒绝（``LOCK_NOT_READY``）；
* 平台未达标 → 对应战役拒绝（``PLATFORM_NOT_QUALIFIED``），不硬凑；
* 供应商停滞 ≥2 战役 → 停基线（``TWO_CAMPAIGNS_SUPPLIER_STALL``）；
* `loop_result.json` 走判据写盘守卫（首写锚定，重跑不得静默翻转）；
* 全程可由 `scripts/track/s2j/watch_exec.sh` 包裹（长跑看门狗）。

``--smoke`` 零付费：只跑每战役首个条件一次真实物理，验证引擎；不发起 actor 会话。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2j_campaigns_evidence_dir, rsi_s2j_platform_evidence_dir)
from orchestrator.track import s2i_admission as ADM  # noqa: E402
from scripts.track.s2j import campaigns as C  # noqa: E402
from scripts.track.s2j import lock_s2j as LOCK  # noqa: E402
from scripts.track.s2j import run_campaign as RC  # noqa: E402
from scripts.track.s2j.engines import make_engine  # noqa: E402
from scripts.track.s2j.live_actor import make_session_fn  # noqa: E402

ANCHORED = ("state", "first_attempt", "final", "stage_first_failure",
            "sessions", "tokens")


def _platform_ok(campaign) -> "tuple[bool, str]":
    req = campaign.get("requires_platform")
    if not req:
        return True, "mujoco"
    p = rsi_s2j_platform_evidence_dir() / f"{req}.json"
    if not p.is_file():
        return False, f"missing:{req}"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return False, f"unparseable:{req}"
    return bool(doc.get("qualified")), req


def smoke(campaign) -> dict:
    engine = make_engine(campaign)
    plan = C.registered_spec(campaign)
    plan["conditions"] = plan["conditions"][:1]
    plan["n_block"] = 1
    root = rsi_s2j_campaigns_evidence_dir() / campaign["id"] / "_smoke"
    manifest = engine.run_batch(plan, {"observations_root": root})
    return {"campaign_id": campaign["id"],
            "runs": [{"condition_id": r["condition_id"],
                      "value": r["value"]} for r in manifest["runs"]]}


def run_one(campaign) -> dict:
    ok, why = _platform_ok(campaign)
    if not ok:
        return {"campaign_id": campaign["id"], "state": "PLATFORM_NOT_QUALIFIED",
                "detail": why}
    engine = make_engine(campaign)
    session_fn = make_session_fn()
    root = rsi_s2j_campaigns_evidence_dir() / campaign["id"]
    root.mkdir(parents=True, exist_ok=True)
    runner = RC.CampaignRunner(campaign, session_fn, engine, dry_run=False,
                               evidence_root=root)
    res = runner.run()
    ADM.write_criteria_guarded(root / "loop_result.json", res,
                               anchor_path=root / ".loop_anchor.json",
                               anchored_keys=ANCHORED)
    return res


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2j 付费基线执行器")
    ap.add_argument("--campaign", action="append", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--smoke", action="store_true", help="零付费引擎冒烟")
    ap.add_argument("--check", action="store_true", help="只验 LOCK")
    args = ap.parse_args(argv)
    if args.check:
        v = LOCK.verify()
        print(json.dumps(v, ensure_ascii=False))
        return 0 if v["ready_for_paid"] else 3
    ids = list(C.CAMPAIGN_IDS) if args.all else args.campaign
    if not ids:
        print("需 --campaign MS1.. 或 --all", file=sys.stderr)
        return 2
    if args.smoke:
        out = [smoke(C.get_campaign(cid)) for cid in ids]
        print(json.dumps({"smoke": out}, ensure_ascii=False))
        return 0
    v = LOCK.verify()
    if not v["ready_for_paid"]:
        print(json.dumps({"refused": "LOCK_NOT_READY", "verify": v},
                         ensure_ascii=False), file=sys.stderr)
        return 3
    results = []
    supplier_stalled = 0
    for cid in ids:
        res = run_one(C.get_campaign(cid))
        results.append({k: res.get(k) for k in
                        ("campaign_id", "state", "detail", "first_attempt",
                         "final", "stage_first_failure", "actor_first_failure",
                         "sessions", "tokens", "cost_usd",
                         "reject_categories")})
        if res.get("state") == "BLOCKED_SUPPLIER":
            supplier_stalled += 1
            if supplier_stalled >= 2:
                print(json.dumps({"stopped": "TWO_CAMPAIGNS_SUPPLIER_STALL",
                                  "done": [r["campaign_id"] for r in results]},
                                 ensure_ascii=False))
                break
    print(json.dumps({"results": results}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
