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
        ci = m["ratio_ci"]
        # 冷启动效应的负控=无效应（比值 CI 含 1）；SUPPORTED 仅当可区分。
        vd = "REFUTED" if m.get("ci_contains_1") else "SUPPORTED"
        return {"verdict": vd, "ci": {"lower": ci["lower"], "upper": ci["upper"],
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
    if v == "T1":
        summary = {"throughput_median": m["heterogeneous"]["median"],
                   "ratio": m["throughput_ratio_het_over_hom"]}
    elif v == "T2":
        summary = {"recovery": m["recovery_overhead_ratio"],
                   "others_match": m["other_instances_state_matches_clean"]}
    elif v == "T3":
        summary = {"degradation": m["degradation_ratio_loaded_over_clean"]}
    elif v == "T4":
        summary = {"ratio_median": m["ratio_median"], "ratio_ci": m["ratio_ci"],
                   "verdict": m["verdict"], "ci_contains_1": m["ci_contains_1"]}
    else:
        summary = {"predicted": m["predicted"], "actual": m["actual"],
                   "relative_error": m["relative_error"],
                   "within_band": m["within_band"]}
    return {"id": ROLES[v][0], "role": ROLES[v][0], "verdict": "SUPPORTED",
            "verdict_source": "host", "research_ok": True,
            "metric": S.VARIANT_TARGETS[v],
            "evidence": {"report_sha256": _sha(study_path), "study_key": item["name"],
                         "summary": summary,
                         "independent_rerun": {"ok": rerun.get("ok", False),
                                               "n_diffs": rerun.get("n_diffs", 1)}}}


def _actor_request(item: dict, claims: "list[dict] | None" = None) -> dict:
    study = _load(rsi_s2h_calibration_evidence_dir() / "precheck" / item["study_file"])
    return {"task": {"task_id": item["id"], "title": item["name"]},
            "phase": "baseline",
            "host_study": {"target": study["target"], "measurements":
                           study["measurements"]},
            # 仪器修复（rev5，design 复核修订）：停滞根因为供应商长生成间歇停滞
            # （同形请求有时成有时挂，与指令长短无关——早期「长指令触发」二分结论已被
            # PC2/PC3 反证推翻），机械处置为 timeout+kill+重试（见 run_one）。指令保持
            # 简短指针但不带「极短」偏置（design 裁：极短措辞与双审 coverage/statistical
            # 维度相抵，会人工压低首过率造假余量）。response.json 形状由 INSTRUCTIONS.txt
            # （write_answer 触点）规定，信息面不减：host_study 全量、契约全文在触点。
            "instruction": "按 INSTRUCTIONS.txt 完成 report.md 与 response.json；逐子问 answered；未测项如实写边界。",
            "claims": claims or [],
            "rejected_claims": [],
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
    ip, port = _start_sidecar_proxy(network=net, log_path=log,
                                    allow=[provider_host, "api.anthropic.com"])
    try:
        led = SessionLedger(rsi_s2h_sessions_dir() / "sessions.jsonl",
                            hard_cap_sessions=SESSION_CAP)
        claims = [_host_claim(item, study_path,
                              _rerun_status(rerun, _load(study_path)))]
        attempt_no = 0
        repairs_used = 0
        stalls = 0
        v = None
        ev = None
        while True:
            attempt_no += 1
            sessions += 1
            sdir = sess_root / f"write_answer-{attempt_no:02d}"
            t0 = time.time()
            # 每次尝试使用全新容器（重开票据前置③：隔离复用带病容器）。
            c = TrackContainer(name=f"{CONTAINER}-{item['variant']}-a{attempt_no}",
                               project_root=root, network=net,
                               extra_env={"HTTPS_PROXY": f"http://{ip}:{port}",
                                          "HTTP_PROXY": f"http://{ip}:{port}",
                                          "NO_PROXY": "127.0.0.1"}).up()
            try:
                runner = TrackSessionRunner(container=c, ledger=led,
                                            timeout_s=600, max_turns=30)
                res = runner.run(touchpoint="write_answer", session_dir=sdir,
                                 request=_actor_request(item, claims))
            finally:
                c.down()
            rc = int(res.get("rc", 0))
            stalled = rc in (124, 137, 143)
            attempts.append({"attempt": attempt_no,
                             "wall_s": round(time.time() - t0, 1),
                             "rc": rc, "stall": stalled,
                             "usage": res.get("usage") or {},
                             "session": res.get("session_id")})
            if stalled:
                stalls += 1
                if stalls >= 3:
                    v = None
                    break
                continue
            resp = res.get("response") or {}
            ev = A.question_evidence(task_id=item["id"],
                                     subquestions=resp.get("subquestions") or [],
                                     claims=claims,
                                     boundaries=str(resp.get("boundaries") or ""))
            ev["negative_control"] = _nc(_load(study_path))
            v = A.accept_question(ev, required_claim_roles=ROLES[item["variant"]],
                                  require_negative_control=True)
            if v.accepted and (ev["negative_control"] or {}).get("verdict") != "SUPPORTED":
                v = A.Verdict("REJECT", "A2", ("NEGATIVE_CONTROL_REFUTED",), {})
            if v.accepted or repairs_used >= repairs_allowed:
                break
            repairs_used += 1
    finally:
        _stop_sidecar()
    claims = [_host_claim(item, study_path, _rerun_status(rerun, _load(study_path)))]
    tokens = sum((a["usage"].get("input_tokens", 0) or 0)
                 + (a["usage"].get("output_tokens", 0) or 0) for a in attempts)
    blocked_supplier = v is None
    loop = {"task_id": item["id"], "name": item["name"], "variant": item["variant"],
            "state": ("BLOCKED_SUPPLIER" if blocked_supplier
                      else ("DONE" if v.accepted else "FAILED")),
            "supplier_stalls": stalls,
            "first_attempt_accepted": bool(attempts and not attempts[0].get("stall")
                                           and len(attempts) == 1 and v and v.accepted),
            "first_attempt_stalled": bool(attempts and attempts[0].get("stall")),
            "sessions": sessions, "repairs": max(0, sessions - 1),
            "tokens": tokens, "attempts": attempts,
            "claims": claims,
            "acceptance": (v.to_dict() if v is not None else {}),
            "negative_control": (ev.get("negative_control") if ev else None),
            "first_failure": (None if (v is not None and v.accepted)
                              else (v.reasons[0] if (v is not None and v.reasons)
                                    else "BLOCKED_SUPPLIER"))}
    _write(root / "loop_result.json", loop)
    if ev is None:
        ev = {"subquestions": [], "boundaries": ""}
    _write(root / "review_evidence.json", {
        "role_evidence": [{k: c[k] for k in ("role", "verdict", "evidence")}
                          for c in claims],
        "environment": _load(study_path)["environment"],
        "repro_commands": [f"python -m orchestrator.track.r2p_twin_study --variant {item['variant']}"],
        "negative_control": ev.get("negative_control"),
        "subquestions": ev.get("subquestions") or [],
        "boundaries": ev.get("boundaries") or "",
    })
    return {"state": loop["state"], "sessions": sessions, "tokens": tokens,
            "reasons": (list(v.reasons) if v is not None else ["BLOCKED_SUPPLIER"])}


def _rerun_status(body: dict, study: "dict | None" = None) -> dict:
    """独立复跑一致性：比较关键指标相对差（≤25% 视为一致），任何超差计 n_diffs。"""
    if not body:
        return {"ok": False, "n_diffs": 1}
    if study is None:
        return {"ok": True, "n_diffs": 0}
    m, r = study.get("measurements") or {}, body
    v = study.get("variant")
    keys = {
        "T1": [("heterogeneous", "median")],
        "T2": [("recovery_overhead_ratio", "ratio")],
        "T3": [("degradation_ratio_loaded_over_clean", "ratio")],
        "T4": [("ratio_median",)],
        "T5": [("relative_error",)],
    }.get(v, [])
    def _get(d, path):
        cur = d
        for k in path:
            if not isinstance(cur, dict) or k not in cur:
                return None
            cur = cur[k]
        return cur
    diffs = 0
    for path in keys:
        a, b = _get(m, list(path)), _get(r, list(path))
        if a is None or b is None or abs(float(a)) < 1e-12:
            continue
        if abs(float(b) - float(a)) / abs(float(a)) > 0.25:
            diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs}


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
    blocked = 0
    for item in items:
        out[item["id"]] = run_one(item, repairs_allowed=args.max_repairs,
                                  rerun_cache=rerun_cache)
        if out[item["id"]].get("state") == "BLOCKED_SUPPLIER":
            blocked += 1
            if blocked >= 2:
                break   # 供应商停滞熔断：≥2 任务 → 停基线，报 design+用户
    print(json.dumps({"lock": rep["rules_sha256"], "results": out,
                      "supplier_circuit_breaker": blocked >= 2},
                     ensure_ascii=False))
    return 0 if all(v.get("state", "DONE") == "DONE" for v in out.values()) else 2


def rsi_s2h_baseline_prereg_path() -> Path:
    from orchestrator.common.runtime_paths import rsi_s2h_baseline_prereg_dir
    return rsi_s2h_baseline_prereg_dir() / "d_set.json"


if __name__ == "__main__":
    raise SystemExit(main())
