#!/usr/bin/env python3
"""5b 配对确认：baseline vs candidate K1 模板两臂 × MS1..MS5（fresh actor）。

* 两臂均使用 **rev5 原版 K1 brief**（P1 未启用）；候选臂只覆盖
  `propose_plan` 指令（K1_INSTRUCTIONS + K1_FIELD_ORDER 组合）。
* 每战役每臂 = `CampaignRunner` 全 K 链（K1/K4/K8 fresh 会话 + 宿主 K3/K5/
  freeze/K7 验证点 + 确认复跑）；证据落 `evidence/campaigns/5b/<arm>/<MS>/`。
* 汇总 prediction signature：candidate K1 首败数、其他阶段首败、final DONE、
  baseline K1 首败数；按 CAMPAIGN-LOCK 的描述性判据写 confirm_result。
* 不重跑取优；loop_result 走判据写盘守卫。

付费：两臂 10 个战役；task7 预算 40 网关/100 会话。需 CAMPAIGN-LOCK 双签。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    ensure_private_dir, rsi_s2j_campaigns_evidence_dir)
from orchestrator.track import s2i_admission as ADM  # noqa: E402
from scripts.track.s2j import campaigns as C  # noqa: E402
from scripts.track.s2j import lock_campaign_5b as LOCK  # noqa: E402
from scripts.track.s2j import run_campaign as RC  # noqa: E402
from scripts.track.s2j.engines import make_engine  # noqa: E402
from scripts.track.s2j.live_actor import (compose_k1_instruction,  # noqa: E402
                                          make_session_fn)
from scripts.track.s2j.propose_5b import _extract_constants  # noqa: E402

ANCHORED = ("state", "first_attempt", "final", "stage_first_failure",
            "sessions", "tokens")


def _candidate_instruction(candidate_id: str) -> str:
    base = rsi_s2j_campaigns_evidence_dir() / "5b" / candidate_id / "candidate"
    src = (base / "k1_template.py").read_text(encoding="utf-8")
    consts = _extract_constants(src)
    return compose_k1_instruction(consts["K1_INSTRUCTIONS"],
                                  consts["K1_FIELD_ORDER"])


def run_arm(arm: str, k1_instruction: "str | None") -> dict:
    out = {}
    for cid in C.CAMPAIGN_IDS:
        camp = C.get_campaign(cid)
        root = ensure_private_dir(
            rsi_s2j_campaigns_evidence_dir() / "5b" / arm / cid, mode=0o700)
        session_fn = make_session_fn(k1_instruction=k1_instruction)
        runner = RC.CampaignRunner(camp, session_fn, make_engine(camp),
                                   dry_run=False, evidence_root=root)
        res = runner.run()
        ADM.write_criteria_guarded(root / "loop_result.json", res,
                                   anchor_path=root / ".loop_anchor.json",
                                   anchored_keys=ANCHORED)
        out[cid] = res
    return out


def summarize(arms: dict) -> dict:
    base = arms["baseline"]
    cand = arms["candidate"]

    def k1_fail(arm):
        return sum(1 for r in arm.values()
                   if r.get("first_attempt") is False
                   and r.get("actor_first_failure") == "K1")

    def other_fail(arm):
        return sum(1 for r in arm.values()
                   if r.get("first_attempt") is False
                   and r.get("actor_first_failure") not in (None, "K1"))

    def done(arm):
        return sum(1 for r in arm.values() if r.get("state") == "DONE")

    res = {
        "schema": "simpraxis.rsi_s2j.confirm_5b.v1",
        "arms": {k: {cid: {f: r.get(f) for f in
                          ("state", "first_attempt", "final",
                           "stage_first_failure", "actor_first_failure",
                           "sessions", "tokens", "cost_usd")}
                     for cid, r in v.items()} for k, v in arms.items()},
        "baseline_k1_first_failure_count": k1_fail(base),
        "candidate_k1_first_failure_count": k1_fail(cand),
        "candidate_other_stage_first_failure_count": other_fail(cand),
        "candidate_final_done_count": done(cand),
        "baseline_final_done_count": done(base),
        "power": dict(LOCK.POWER),
    }
    descriptive_pass = (
        res["candidate_k1_first_failure_count"] == 0
        and res["candidate_other_stage_first_failure_count"] == 0
        and res["candidate_final_done_count"] == 5
        and res["baseline_k1_first_failure_count"] >= 1)
    if res["baseline_k1_first_failure_count"] == 0:
        res["judgment"] = "NULL_BASELINE_DID_NOT_REPRODUCE"
    elif descriptive_pass:
        res["judgment"] = "DESCRIPTIVE_CANDIDATE_PASS"
    else:
        res["judgment"] = "NULL_OR_CANDIDATE_FAIL"
    res["note"] = ("描述性判据，非显著性；5 对 p=0.5，null≠候选有害。"
                   "Gate2 真人卡必须非空意见。")
    return res


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="5b 配对确认（两臂）")
    ap.add_argument("--candidate-id", required=True)
    ap.add_argument("--arm", choices=("baseline", "candidate", "both"),
                    default="both")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    v = LOCK.verify()
    if not v.get("ready_for_paid"):
        print(json.dumps({"refused": "CAMPAIGN_LOCK_NOT_READY", "verify": v},
                         ensure_ascii=False), file=sys.stderr)
        return 3
    cand_instr = _candidate_instruction(args.candidate_id)
    arms = {}
    if args.arm in ("baseline", "both"):
        arms["baseline"] = run_arm("baseline", None)
    if args.arm in ("candidate", "both"):
        arms["candidate"] = run_arm("candidate", cand_instr)
    res = summarize(arms) if len(arms) == 2 else {"arms": arms}
    out = Path(args.out) if args.out else (
        rsi_s2j_campaigns_evidence_dir() / "5b" / args.candidate_id
        / "confirm_result.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(json.dumps(res.get("judgment", "PARTIAL"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
