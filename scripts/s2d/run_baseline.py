"""S2d 阶段2：v2 基线单臂跑 B 集 6 简报 → R1-DESIGN 判词（先封存）。

每简报：run_design(G-DESIGN 六折：界内/形状/⑥答案/③NC(actor)/④功效) → build_open_task
（NC=actor base+扰动、同指标）→ ResearchDriver K0..K8（loop 内 propose_plan 拦截回显冻结设计，
K4/K8 走 HeadlessActor）→ claim。session 帽 104。判词落盘+哈希固定后才许启动 proposer。

用法：python scripts/s2d/run_baseline.py [--fake] [--only BID]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orchestrator.common.fsutil import ensure_private_dir
from orchestrator.common.runtime_paths import rsi_s2d_evidence_root, rsi_s2d_sessions_dir
from orchestrator.hk.driver import GateDecision, ResearchDriver
from orchestrator.hk.skills import (default_analyzer, default_batch_runner,
                                    default_confirmer, register_task)
from orchestrator.hk.touchpoints import HeadlessActor, HeadlessSessionRunner
from orchestrator.rsi_bridge.physics_service import PhysicsService
from orchestrator.rsi_bridge.session_ledger import SessionLedger
from orchestrator.rsi_r1 import rubric as R

from open_tasks import build_open_task
from pool_open import build_briefs_b
from q_callbacks import make_callbacks, _nc_id


def _good_design(brick_b: dict) -> dict:
    b = brick_b; ax = b.factor_axes
    an, bn = ax[0]["name"], ax[1]["name"]
    xlo, xhi = ax[0]["values"][0], ax[0]["values"][1]
    ylo, yhi = ax[1]["values"][0], ax[1]["values"][1]
    return {"hypothesis": f"{an}×{bn} 交互是否 >δ", "metric": b.metrics[0],
            "conditions": [{"id": "c_hh", "factors": {an: xhi, bn: yhi}},
                           {"id": "c_hl", "factors": {an: xhi, bn: ylo}},
                           {"id": "c_lh", "factors": {an: xlo, bn: yhi}},
                           {"id": "c_ll", "factors": {an: xlo, bn: ylo}}],
            "primary_contrast": {"id": "axb", "treatment_high": "c_hh", "treatment_low": "c_hl",
                                 "control_high": "c_lh", "control_low": "c_ll", "proposition": "decrease_gt"},
            "negative_control": {"base": "c_ll", "sham_perturbation": "0.005"}, "rationale": "2×2"}


class _FakeActor:
    def __init__(self, brief): self.brief = brief
    def __call__(self, name, contract, value):
        if name in ("propose_design", "propose_design_repair"):
            return _good_design(self.brief)
        if name == "write_analysis":
            return {"source": "# fake passthrough"}
        if name == "submit_claim":
            rows = value.get("results") or value.get("contrasts") or []
            keys = ("id", "estimate", "ci_low", "ci_high", "n_blocks", "claim")
            v = rows[0].get("claim") if rows else "SUPPORTED"
            return {"verdict": v, "statement": "fake", "contrasts": [{k: r.get(k) for k in keys} for r in rows]}
        raise SystemExit(f"fake 未覆盖 {name}")


def _frontend_actor(headless, ev_dir, brief):
    ctr = {"n": 0}
    def a(name, contract, value):
        if name in ("propose_design", "propose_design_repair"):
            ctr["n"] += 1
            rd = ensure_private_dir(ev_dir / "design" / f"tp_{name}_{ctr['n']}", mode=0o700)
            resp = dict(headless(name, contract, {**dict(value), "run_dir": str(rd)}))
            if not resp.get("metric"):
                resp["metric"] = brief.metrics[0]
            return resp
        raise SystemExit(f"前端未覆盖 {name}")
    return a


def _loop_actor(headless):
    def a(name, contract, value):
        if name == "propose_plan":
            sp = value.get("spec", value) if isinstance(value, dict) else value
            return {"conditions": sp.get("conditions"), "n_block": sp.get("n_block") or 32,
                    "study": sp.get("study"), "task_id": sp.get("task_id"),
                    "plan_sha256": sp.get("plan_sha256")}
        return headless(name, contract, value)
    return a


def run_brief(bid, brief, *, fake, ledger, root) -> dict:
    label = ensure_private_dir(root / "trial" / bid, mode=0o700)
    delta = float(R.metric_delta(brief.metrics[0]))
    svc = PhysicsService(observations_root=label / "cb_obs", evidence_root=label / "cb_ev")
    nc, pe = make_callbacks(svc, brief, n_block=2)
    if fake:
        base = _FakeActor(brief); fe = _FakeActor(brief)
    else:
        runner = HeadlessSessionRunner(sessions_root=rsi_s2d_sessions_dir() / "ws",
                                       ledger=ledger, max_turns=90, timeout_s=1800)
        base = HeadlessActor(runner, evidence_root=label, host_label=bid)
        fe = _frontend_actor(base, label, brief)
    from orchestrator.hk.design_runner import run_design
    res = run_design(brief, fe, nc_check=nc, pilot_effect=pe, delta=delta,
                     allow_missing_discriminability=True)
    rec = {"brief_id": bid, "true_world": brief.true_world, "status": res.status,
           "repairs": res["repairs"], "gate_reports": res["gate_reports"]}
    if res.status != "DESIGN_READY":
        rec["code"] = "DESIGN_NOT_READY"
        (label / "study_report.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2, default=str))
        return rec
    nc_base = _nc_id(res["design"]["negative_control"]["base"])
    nc_pert = res["design"]["negative_control"].get("sham_perturbation")
    task = build_open_task(res["spec"], brief, true_regime={}, nc_base_id=nc_base, nc_perturbation=nc_pert)
    register_task(task)
    study = "C_N" if brief.scene_id == "C_collision_rebound" else "D_N"
    spec = {"schema": "simpraxis.s2d.experiment_spec", "task_id": task.task_id, "study": study,
            "plan_sha256": task.sha256, "n_block": 32, "conditions": [c.to_dict() for c in task.conditions]}
    driver = ResearchDriver(
        gate1_hook=lambda card: GateDecision(approved=True),
        gate2_hook=lambda card, stage: GateDecision(approved=True),
        actor=_loop_actor(base), evidence_root=label, batch_runner=default_batch_runner,
        analyzer=default_analyzer, confirmer=default_confirmer, claim_guard=True,
        harness=("v0" if fake else "v2"), touchpoint_budget=3, diagnose_budget=2,
        gate_source="autonomous",
        nc_sensitivity={"detected": True, "evidence": "G-DESIGN 六折已过"})
    outcome = driver.run_campaign({"goal": bid}, {study: spec})
    stage = (outcome.get("stages") or {}).get(study, {})
    claim = stage.get("claim") or {}
    rec.update({"task_id": task.task_id, "outcome_status": outcome.get("status"),
                "code": stage.get("code"), "detail": stage.get("detail"),
                "claim_verdict": claim.get("verdict"), "claim": claim})
    (label / "study_report.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2, default=str))
    return rec


def run_baseline(*, fake: bool, only: str | None) -> int:
    root = ensure_private_dir(rsi_s2d_evidence_root() / "baseline", mode=0o700)
    ledger = SessionLedger(rsi_s2d_sessions_dir() / "sessions.jsonl", hard_cap_sessions=104)
    briefs = build_briefs_b()
    ids = [only] if only else list(briefs)
    results = {}
    for bid in ids:
        print(f"\n=== {bid} ({briefs[bid].true_world}) ===")
        try:
            rec = run_brief(bid, briefs[bid], fake=fake, ledger=ledger, root=root)
        except Exception as exc:  # noqa: BLE001
            import traceback as _tb
            rec = {"brief_id": bid, "status": "CRASH", "error": f"{type(exc).__name__}: {exc}",
                   "traceback": "".join(_tb.format_exception(type(exc), exc, exc.__traceback__))}
            (root / "trial" / bid).mkdir(parents=True, exist_ok=True)
            (root / "trial" / bid / "study_report.json").write_text(json.dumps(rec, default=str))
        results[bid] = rec
        print(f"  {rec['status']} / {rec.get('outcome_status')} / {rec.get('code')} "
              f"verdict={rec.get('claim_verdict')}")
        if rec.get("detail"): print("  DETAIL:", str(rec["detail"])[:500])
    summary = {"schema": "simpraxis.s2d.baseline_summary.v1", "fake": fake,
               "instances": {k: {"status": v["status"], "outcome": v.get("outcome_status"),
                                 "code": v.get("code"), "verdict": v.get("claim_verdict"),
                                 "true_world": v.get("true_world")} for k, v in results.items()}}
    (root / "baseline_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    print(f"\n汇总 {root / 'baseline_summary.json'}")
    print(f"done: {sum(1 for v in results.values() if v.get('outcome_status')=='done')}/{len(results)}")
    return 0


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--fake", action="store_true"); ap.add_argument("--only", default=None)
    args = ap.parse_args()
    return run_baseline(fake=args.fake, only=args.only)


if __name__ == "__main__":
    raise SystemExit(main())
