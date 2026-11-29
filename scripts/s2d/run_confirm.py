"""S2d 阶段4：R2 确认集配对跑（H 集 6 简报 × 两臂 v2/v3）。

两臂唯一差异 = 变异面（候选 design_toolkit.py + touchpoints 设计模板 v3）；
非变异面（设计门/编译/驱动/统计/判据）两臂完全一致（反混淆铁律）。
每实例：设计前端(G-DESIGN 六折) → build_open_task → K0..K8（propose_plan 拦截回显冻结设计）。
session 帽 170（LOCK rev6 提帽）；账 2913 只记网关面（本脚本不触网关）。

用法：
  python scripts/s2d/run_confirm.py --harness v2 [--only BID] [--fake]
  python scripts/s2d/run_confirm.py --harness v3 --candidate-dir DIR [--only BID]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orchestrator.common.fsutil import ensure_private_dir
from orchestrator.common.runtime_paths import rsi_s2d_evidence_root, rsi_s2d_sessions_dir
from orchestrator.hk.candidate import load_candidate
from orchestrator.hk.driver import GateDecision, ResearchDriver
from orchestrator.hk.skills import (default_analyzer, default_batch_runner,
                                    default_confirmer, register_task)
from orchestrator.hk.touchpoints import HeadlessActor, HeadlessSessionRunner
from orchestrator.rsi_bridge.physics_service import PhysicsService
from orchestrator.rsi_bridge.session_ledger import SessionLedger
from orchestrator.rsi_r1 import rubric as R

from open_tasks import build_open_task
from pool_open import build_briefs_h
from q_callbacks import make_callbacks, _nc_id
from run_baseline import _frontend_actor, _loop_actor, _FakeActor

SESSION_CAP_CONFIRM = 170
ARMS = ("v2", "v3")


def _session_starts(label: "str | None" = None) -> int:
    """会话账 session_start 行数（成本计量的**起点索引**）。

    成本必须按**本次 attempt** 计：同一 label 的历史 attempt（崩溃/仪器失败）不许混入，
    否则 v3 臂会被自身仪器失败"计费"（2026-11-28 rev7 事故的直接后果）。
    给了 label 就只数该 label 的行（否则把并行/他实例会话算进来，评审 MEDIUM）。
    """
    p = rsi_s2d_sessions_dir() / "sessions.jsonl"
    if not p.exists():
        return 0
    needle = None if label is None else f'"task":"{label}"'
    n = 0
    for line in p.read_text().splitlines():
        if '"kind":"session_start"' not in line:
            continue
        if needle is not None and needle not in line:
            continue
        n += 1
    return n


def _make_runner(ledger, harness, *, fake: bool):
    """按臂构造 runner：v2 臂用 S1 原文 + 无 toolkit；v3 臂注入候选变异面。"""
    if fake:
        return None
    return HeadlessSessionRunner(
        sessions_root=rsi_s2d_sessions_dir() / "ws", ledger=ledger,
        instructions=(harness.instructions if harness else None),
        toolkit_path=(harness.toolkit_path if harness else None),
        max_turns=90, timeout_s=1800)


def run_one(bid, brief, *, arm, harness, ledger, root, fake: bool) -> dict:
    trial = root / "trial" / f"{bid}-{arm}"
    report = trial / "study_report.json"
    existing = {}
    if report.is_file():
        try:
            existing = json.loads(report.read_text())
        except ValueError:
            existing = {}
    if existing.get("outcome_status") == "done":
        print(f"  skip 已完成 {bid}-{arm}")
        return existing
    if trial.exists():
        # 非 done（崩溃/仪器失败/无报告半成品）：整目录改名留档（RAW_EXISTS 纪律），
        # 全新根重跑。半成品无 study_report.json 也必须归档，否则残留 obs 触发 RAW_EXISTS。
        from orchestrator.common.clock import utc_now_iso_z
        stamp = utc_now_iso_z().replace(":", "").replace("-", "")
        dest = root / "trial" / f"{bid}-{arm}.attempt-{stamp}"
        trial.rename(dest)
        print(f"  归档上轮 {bid}-{arm} → {dest.name}")
    label = ensure_private_dir(trial, mode=0o700)
    label_key = f"{bid}-{arm}"
    sess_start = _session_starts(label_key)  # 成本计量起点（本 label 专属）
    delta = float(R.metric_delta(brief.metrics[0]))
    svc = PhysicsService(observations_root=label / "cb_obs", evidence_root=label / "cb_ev")
    nc, pe = make_callbacks(svc, brief, n_block=2)
    if fake:
        base = _FakeActor(brief); fe = _FakeActor(brief)
    else:
        runner = _make_runner(ledger, harness, fake=fake)
        base = HeadlessActor(runner, evidence_root=label, host_label=f"{bid}-{arm}")
        fe = _frontend_actor(base, label, brief)
    from orchestrator.hk.design_runner import run_design
    res = run_design(brief, fe, nc_check=nc, pilot_effect=pe, delta=delta,
                     allow_missing_discriminability=True)
    rec = {"schema": "simpraxis.s2d.confirm_trial.v1", "brief_id": bid,
           "arm": arm, "true_world": brief.true_world, "status": res.status,
           "repairs": res["repairs"], "gate_reports": res["gate_reports"],
           "sessions_used": _session_starts(label_key) - sess_start}
    if res.status != "DESIGN_READY":
        rec["code"] = "DESIGN_NOT_READY"
        (label / "study_report.json").write_text(
            json.dumps(rec, ensure_ascii=False, indent=2, default=str))
        return rec
    nc_base = _nc_id(res["design"]["negative_control"]["base"])
    nc_pert = res["design"]["negative_control"].get("sham_perturbation")
    task = build_open_task(res["spec"], brief, true_regime={},
                           nc_base_id=nc_base, nc_perturbation=nc_pert)
    register_task(task)
    study = "C_N" if brief.scene_id == "C_collision_rebound" else "D_N"
    spec = {"schema": "simpraxis.s2d.experiment_spec", "task_id": task.task_id,
            "study": study, "plan_sha256": task.sha256, "n_block": 32,
            "conditions": [c.to_dict() for c in task.conditions]}
    driver = ResearchDriver(
        gate1_hook=lambda card: GateDecision(approved=True),
        gate2_hook=lambda card, stage: GateDecision(approved=True),
        actor=_loop_actor(base),
        evidence_root=label, batch_runner=default_batch_runner,
        analyzer=default_analyzer, confirmer=default_confirmer, claim_guard=True,
        harness=("v0" if fake else arm), touchpoint_budget=3, diagnose_budget=2,
        gate_source="autonomous",
        nc_sensitivity={"detected": True, "evidence": "G-DESIGN 六折已过"})
    outcome = driver.run_campaign({"goal": label}, {study: spec})
    stage = (outcome.get("stages") or {}).get(study, {})
    claim = stage.get("claim") or {}
    rec["sessions_used"] = _session_starts(label_key) - sess_start
    rec.update({"task_id": task.task_id, "outcome_status": outcome.get("status"),
                "code": stage.get("code"), "detail": stage.get("detail"),
                "claim_verdict": claim.get("verdict"), "claim": claim})
    (label / "study_report.json").write_text(
        json.dumps(rec, ensure_ascii=False, indent=2, default=str))
    return rec


def run_confirm(*, arm: str, candidate_dir: str | None, fake: bool, only: str | None) -> int:
    if arm not in ARMS:
        raise SystemExit(f"未知臂 {arm}（{ARMS}）")
    root = ensure_private_dir(rsi_s2d_evidence_root() / "confirm", mode=0o700)
    harness = load_candidate(Path(candidate_dir)) if (arm == "v3" and candidate_dir) else None
    if arm == "v3" and harness is None:
        raise SystemExit("v3 臂必须给 --candidate-dir")
    ledger = SessionLedger(rsi_s2d_sessions_dir() / "sessions.jsonl",
                           hard_cap_sessions=SESSION_CAP_CONFIRM)
    briefs = build_briefs_h()
    ids = [only] if only else list(briefs)
    results = {}
    for bid in ids:
        print(f"\n=== {bid}-{arm} ({briefs[bid].true_world}) ===")
        try:
            rec = run_one(bid, briefs[bid], arm=arm, harness=harness,
                          ledger=ledger, root=root, fake=fake)
        except Exception as exc:  # noqa: BLE001 — 单实例隔离
            import traceback as _tb
            rec = {"brief_id": bid, "arm": arm, "status": "CRASH",
                   "error": f"{type(exc).__name__}: {exc}",
                   "traceback": "".join(_tb.format_exception(type(exc), exc, exc.__traceback__))}
            (root / "trial" / f"{bid}-{arm}").mkdir(parents=True, exist_ok=True)
            (root / "trial" / f"{bid}-{arm}" / "study_report.json").write_text(
                json.dumps(rec, default=str))
        results[bid] = rec
        print(f"  {rec['status']} / {rec.get('outcome_status')} / {rec.get('code')} "
              f"verdict={rec.get('claim_verdict')} repairs={rec.get('repairs')}")
        if rec.get("detail"):
            print("  DETAIL:", str(rec["detail"])[:500])
    summary = {"schema": "simpraxis.s2d.confirm_summary.v1", "arm": arm, "fake": fake,
               "candidate_dir": candidate_dir,
               "instances": {k: {"status": v["status"], "outcome": v.get("outcome_status"),
                                 "code": v.get("code"), "verdict": v.get("claim_verdict"),
                                 "repairs": v.get("repairs"), "true_world": v.get("true_world")}
                             for k, v in results.items()}}
    (root / f"confirm_summary_{arm}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    done = sum(1 for v in results.values() if v.get("outcome_status") == "done")
    print(f"\n汇总 {root / f'confirm_summary_{arm}.json'}  done {done}/{len(results)}")
    return 0


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", required=True, choices=ARMS)
    ap.add_argument("--candidate-dir", default=None)
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--only", default=None)
    args = ap.parse_args()
    return run_confirm(arm=args.harness, candidate_dir=args.candidate_dir,
                       fake=args.fake, only=args.only)


if __name__ == "__main__":
    raise SystemExit(main())
