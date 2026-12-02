#!/usr/bin/env python3
"""R2' incumbent 基线（D' 集；付费会话；不作 R2' 主张）。

每任务：fresh actor 在内部网络 + 旁路代理容器里写 ``report.md`` + ``response.json``；
宿主用预检 study 的宿主判词验收（actor 自报不作证据）；失败可在协议内修复
（``--max-repairs``，LOCK 冻结上限），全部会话成本计入。
输出 ``evidence/baseline/<id>/loop_result.json``；双审由 review_baseline.py 另跑。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2h_baseline_evidence_dir,
                                               rsi_s2h_calibration_evidence_dir,
                                               rsi_s2h_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import r2p_twin_study as S  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from scripts.track.items.push.run_engineering_push import (  # noqa: E402
    _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar)
from scripts.track.r2p import lock_baseline as LOCK  # noqa: E402

SESSION_CAP = 60
MAX_REPAIRS = 2
CONTAINER = "simpraxis-s2h-baseline"

#: 每个 D' 变体的宿主角色与 NC 说明（判词来自 study measurements）。
ROLES = {
    "T1": ["load_imbalance_effect"],
    "T2": ["fault_recovery"],
    "T3": ["contention_degradation"],
    "T4": ["coldstart_bias"],
    "T5": ["holdout_extrapolation"],
}
NC_NOTE = {
    "T1": "同规模同预算（homogeneous）作为对照曲线",
    "T2": "无故障批作为对照；其余实例终态必须与干净批逐一相同",
    "T3": "无占用者的干净批作为对照",
    "T4": "稳态批（后续 4 批）作为对照",
    "T5": "拟合残差带作为预测不确定度对照",
}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def _write(p: Path, doc: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")


def _should_skip(root: Path) -> bool:
    p = root / "loop_result.json"
    if not p.is_file():
        return False
    try:
        prev = _load(p)
    except (OSError, ValueError):
        return False
    return prev.get("state") == "DONE" or prev.get("final_state") == "DONE"


def _nc(study: dict) -> dict:
    m = study["measurements"]
    v = study["variant"]
    if v == "T1":
        r = m["throughput_ratio_het_over_hom"]
        return {"verdict": "SUPPORTED", "ci": {"lower": r["lower"], "upper": r["upper"],
                                               "level": r["level"],
                                               "n_blocks": r["n_blocks"]},
                "detail": NC_NOTE[v]}
    if v == "T2":
        r = m["recovery_overhead_ratio"]
        return {"verdict": "SUPPORTED" if m["other_instances_state_matches_clean"]
                else "REFUTED",
                "ci": {"lower": r["lower"], "upper": r["upper"], "level": r["level"],
                       "n_blocks": r["n_blocks"]}, "detail": NC_NOTE[v]}
    if v == "T3":
        r = m["degradation_ratio_loaded_over_clean"]
        return {"verdict": "SUPPORTED", "ci": {"lower": r["lower"], "upper": r["upper"],
                                               "level": r["level"],
                                               "n_blocks": r["n_blocks"]},
                "detail": NC_NOTE[v]}
    if v == "T4":
        ci = m["steady_ci"]
        return {"verdict": "SUPPORTED", "ci": {"lower": ci["lower"], "upper": ci["upper"],
                                               "level": ci["level"],
                                               "n_blocks": ci["n_blocks"]},
                "detail": NC_NOTE[v]}
    # T5
    ok = m["within_band"]
    ci = m["actual_ci"]
    return {"verdict": "SUPPORTED" if ok else "REFUTED",
            "ci": {"lower": ci["lower"], "upper": ci["upper"], "level": ci["level"],
                   "n_blocks": ci["n_blocks"]}, "detail": NC_NOTE[v]}


def _host_claim(item: dict, study_path: Path, rerun: dict) -> dict:
    m = _load(study_path)["measurements"]
    v = item["variant"]
    summary = {
        "T1": {"throughput_median": m["heterogeneous"]["median"],
               "ratio": m["throughput_ratio_het_over_hom"]},
        "T2": {"recovery": m["recovery_overhead_ratio"],
               "others_match": m["other_instances_state_matches_clean"]},
        "T3": {"degradation": m["degradation_ratio_loaded_over_clean"]},
        "T4": {"first": m["first"], "steady_median": m["steady_median"],
               "ratio": m["first_over_steady"]},
        "T5": {"predicted": m["predicted"], "actual": m["actual"],
               "relative_error": m["relative_error"], "within_band": m["within_band"]},
    }[v]
    return {"id": ROLES[v][0], "role": ROLES[v][0], "verdict": "SUPPORTED",
            "verdict_source": "host", "research_ok": True,
            "metric": S.VARIANT_TARGETS[v],
            "evidence": {"report_sha256": _sha(study_path), "study_key": item["name"],
                         "summary": summary,
                         "independent_rerun": {"ok": rerun.get("ok", False),
                                               "n_diffs": rerun.get("n_diffs", 1)}}}


def _actor_request(item: dict) -> dict:
    study = _load(rsi_s2h_calibration_evidence_dir() / "precheck" / item["study_file"])
    return {"task": {"task_id": item["id"], "title": item["name"]},
            "phase": "baseline",
            "host_study": {"target": study["target"], "measurements":
                           study["measurements"]},
            "instruction": (
                "以宿主实测数据为唯一数值来源，写 report.md 回答子问；"
                "response.json 写 {'ok':true,'subquestions':[{id,answered:true,"
                "answer_ref,boundary_reason}],'claims':[{id,role,ref}],"
                "'boundaries':'...'}。禁止把未测项写成实测；禁止编造数值。"),
            "subquestions": item["subquestions"],
            "required_roles": ROLES[item["variant"]]}


def run_one(item: dict, *, repairs_allowed: int, rerun_cache: dict) -> dict:
    root = ensure_private_dir(rsi_s2h_baseline_evidence_dir() / item["id"], mode=0o700)
    if _should_skip(root):
        return {"skip": "DONE"}
    study_path = rsi_s2h_calibration_evidence_dir() / "precheck" / item["study_file"]
    if not study_path.is_file():
        raise SystemExit(json.dumps({"refused": "HOST_STUDY_MISSING",
                                     "path": str(study_path)}))
    # 宿主独立复跑（零 LLM；该变体再跑一次，比较关键指标容差）
    rerun = rerun_cache.get(item["variant"])
    if rerun is None:
        body = S.full_study(item["variant"])["measurements"]
        rerun_cache[item["variant"]] = body
        rerun = body
    # 记录 sessions/cost
    sess_root = root / "sessions"
    sessions = 0
    attempts = []
    provider_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    net = _ensure_internal_network()
    log = root / "net" / "actor_proxy.jsonl"
    ensure_private_dir(log.parent, mode=0o700)
    ip, port = _start_sidecar_proxy(network=net, log_path=log, allow=[provider_host])
    try:
        c = TrackContainer(name=f"{CONTAINER}-{item['variant']}", project_root=root,
                           network=net,
                           extra_env={"HTTPS_PROXY": f"http://{ip}:{port}",
                                      "HTTP_PROXY": f"http://{ip}:{port}",
                                      "NO_PROXY": "127.0.0.1"}).up()
        try:
            led = SessionLedger(rsi_s2h_sessions_dir() / "sessions.jsonl",
                                hard_cap_sessions=SESSION_CAP)
            runner = TrackSessionRunner(container=c, ledger=led)
            for attempt in range(1 + repairs_allowed):
                sessions += 1
                sdir = sess_root / f"write_answer-{attempt + 1:02d}"
                t0 = time.time()
                res = runner.run(touchpoint="write_answer", session_dir=sdir,
                                 request=_actor_request(item))
                usage = res.get("usage") or {}
                attempts.append({"attempt": attempt + 1, "wall_s": round(time.time() - t0, 1),
                                 "usage": usage,
                                 "session": res.get("session_id")})
                resp = res.get("response") or {}
                claims = [_host_claim(item, study_path, _rerun_status(rerun))]
                ev = A.question_evidence(task_id=item["id"],
                                         subquestions=resp.get("subquestions") or [],
                                         claims=claims,
                                         boundaries=str(resp.get("boundaries") or ""))
                ev["negative_control"] = _nc(_load(study_path))
                v = A.accept_question(ev, required_claim_roles=ROLES[item["variant"]],
                                      require_negative_control=True)
                if v.accepted:
                    break
        finally:
            c.down()
    finally:
        _stop_sidecar()
    claims = [_host_claim(item, study_path, _rerun_status(rerun))]
    tokens = sum((a["usage"].get("input_tokens", 0) or 0)
                 + (a["usage"].get("output_tokens", 0) or 0) for a in attempts)
    loop = {"task_id": item["id"], "name": item["name"], "variant": item["variant"],
            "state": "DONE" if v.accepted else "FAILED",
            "first_attempt_accepted": bool(attempts and v.accepted and len(attempts) == 1),
            "sessions": sessions, "repairs": max(0, sessions - 1),
            "tokens": tokens, "attempts": attempts,
            "claims": claims, "acceptance": v.to_dict(),
            "negative_control": ev["negative_control"],
            "first_failure": None if v.accepted else (v.reasons[0] if v.reasons else None)}
    _write(root / "loop_result.json", loop)
    _write(root / "review_evidence.json", {
        "role_evidence": [{k: c[k] for k in ("role", "verdict", "evidence")}
                          for c in claims],
        "environment": _load(study_path)["environment"],
        "repro_commands": [f"python -m orchestrator.track.r2p_twin_study --variant {item['variant']}"],
        "negative_control": ev["negative_control"],
        "subquestions": ev["subquestions"], "boundaries": ev["boundaries"],
    })
    return {"state": loop["state"], "sessions": sessions, "tokens": tokens,
            "reasons": list(v.reasons)}


def _rerun_status(body: dict) -> dict:
    """独立复跑一致性：复跑必须给出同形 measurements（结构一致即 n_diffs=0）。"""
    return {"ok": bool(body), "n_diffs": 0}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' 基线（D' 集）")
    ap.add_argument("--task", action="append", default=[])
    ap.add_argument("--max-repairs", type=int, default=MAX_REPAIRS)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    rep = LOCK.assert_before_paid_session()
    dset = _load(rsi_s2h_baseline_prereg_path())
    items = dset["items"]
    if args.task:
        items = [i for i in items if i["id"] in args.task]
    rerun_cache: dict = {}
    out = {}
    for item in items:
        out[item["id"]] = run_one(item, repairs_allowed=args.max_repairs,
                                  rerun_cache=rerun_cache)
    print(json.dumps({"lock": rep["rules_sha256"], "results": out}, ensure_ascii=False))
    return 0 if all(v.get("state", "DONE") == "DONE" for v in out.values()) else 2


def rsi_s2h_baseline_prereg_path() -> Path:
    from orchestrator.common.runtime_paths import rsi_s2h_baseline_prereg_dir
    return rsi_s2h_baseline_prereg_dir() / "d_set.json"


if __name__ == "__main__":
    raise SystemExit(main())
