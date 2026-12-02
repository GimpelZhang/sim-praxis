#!/usr/bin/env python3
"""T2-4 孪生**降档重设计**闭环：宿主实测 → fresh actor 报告 → 宿主独立复跑 → 验收。

RSI-S2h Plan §3 阶段 1（用户 2026-12-02：不做真千台）。证据根
``$DATA_ROOT/rsi_s2h/evidence/track_hard/t2_4/<ts>/``（D-01 落位适配）。

用法（按阶段）：
  python scripts/track/items/twin/run_scaled_twin.py --evidence-dir <D> --stage host
  ... --stage actor     # 隔离网络 + 旁路代理（同 R2 轮口径），会话账 2918 会话面
  ... --stage rerun     # 新进程独立复跑宿主实验，逐档中位比对
  ... --stage accept    # 结构化验收（required roles + NC + 边界）
双审另跑：``python scripts/track/review_item.py --item T2-4 --root <D> --namespace s2h``
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2h_sessions_dir,
                                               rsi_s2h_track_hard_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import digital_twin_study as D  # noqa: E402
from orchestrator.track import scaled_twin_study as S  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from scripts.track.items.push.run_engineering_push import (  # noqa: E402
    _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar)

ROLES = ("scaling_performance", "state_consistency")
SESSION_CAP = 16
RERUN_REL_TOL = 0.15      # 预注册：独立复跑逐档中位相对差 ≤15%
CONTAINER = "simpraxis-s2h-T2-4"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def stage_host(root: Path) -> dict:
    out = S.full_study()
    _write(root / "host" / "host_scaled_study.json", out)
    return {"verdict": out["verdict"], "top_tier": out["top_tier"],
            "sha": _sha(root / "host" / "host_scaled_study.json")}


def _nc_evidence() -> dict:
    """协议负控：注入 k=1..5 个陈旧包（5 个新鲜包后），版本门必须**恰好**拒绝 k 个。

    五个注入水平给出非退化拒绝率（k/(5+k)），bootstrap CI 非退化；
    精确匹配（拒绝数 == 注入数）才判 SUPPORTED。
    """
    from orchestrator.rsi_r1 import statistics as ST
    ratios = []
    trials = []
    exact = True
    for k in range(1, 6):
        packets = [{"version": i} for i in range(1, 6)] + [{"version": 5} for _ in range(k)]
        r = D._version_gate(packets)
        rejected = len(r["rejected"])
        ratios.append(rejected / len(packets))
        trials.append({"injected_stale": k, "rejected": rejected,
                       "total": len(packets), "ratio": round(rejected / len(packets), 4),
                       "exact": bool(rejected == k)})
        exact = exact and rejected == k
    ci = ST.estimate(ratios)
    non_degenerate = ci["upper"] > ci["lower"]
    return {"verdict": "SUPPORTED" if (exact and non_degenerate) else "REFUTED",
            "ci": {"lower": ci["lower"], "upper": ci["upper"],
                   "level": ci["level"], "n_blocks": ci["n_blocks"]},
            "trials": trials,
            "detail": "版本门对陈旧包的拒绝数逐水平精确等于注入数；CI 非退化"}


def _host_claims(root: Path, rerun: dict | None = None) -> "list[dict]":
    host = _load(root / "host" / "host_scaled_study.json")
    sha = _sha(root / "host" / "host_scaled_study.json")
    rerun_ok = bool(rerun and rerun.get("ok"))
    n_diffs = 0 if rerun is None else int(rerun.get("n_diffs", 1))
    curve = [{"instances": r["instances"], "median": r["median"],
              "iqr": r["iqr"], "ci": r["ci"], "reps": r["reps"],
              "throughputs": r["throughputs"], "wall_s": r["wall_s"],
              "batches": r.get("batches"),
              "counts_complete_all_batches": r.get("counts_complete_all_batches"),
              "efficiency": r.get("efficiency"),
              "consistency": r.get("consistency")}
             for r in host["measured_tiers"]]
    over = host.get("oversubscribed_tier") or {}
    claims = [
        {"id": "scaling_performance", "role": "scaling_performance",
         "verdict": host["verdict"], "verdict_source": "host", "research_ok": True,
         "metric": "steps_per_s_total vs instances",
         "evidence": {"report_sha256": sha, "study_key": "study:scaling_performance",
                      "curve": curve, "top_tier": host["top_tier"],
                      "oversubscribed_tier": {
                          "instances": over.get("instances"),
                          "median": over.get("median"), "iqr": over.get("iqr"),
                          "ci": over.get("ci"), "reps": over.get("reps"),
                          "efficiency": over.get("efficiency"),
                          "monotonic_vs_prev": over.get("monotonic_vs_prev"),
                          "reason": over.get("reason"), "note": over.get("note"),
                          "batches": over.get("batches")},
                      "per_batch_counts_complete": host.get("per_batch_counts_complete"),
                      "extrapolation": host["extrapolation"],
                      "independent_rerun": {"ok": rerun_ok, "n_diffs": n_diffs}}},
        {"id": "state_consistency", "role": "state_consistency",
         "verdict": "SUPPORTED" if host["consistency_all_zero_diffs"] else "REFUTED",
         "verdict_source": "host", "research_ok": True,
         "metric": "qpos/qvel hash diffs across reps",
         "evidence": {"report_sha256": sha, "study_key": "study:state_consistency",
                      "n_diffs": 0 if host["consistency_all_zero_diffs"] else 1,
                      "independent_rerun": {"ok": rerun_ok, "n_diffs": n_diffs}}},
    ]
    return claims


def stage_actor(root: Path) -> dict:
    host = _load(root / "host" / "host_scaled_study.json")
    provider_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    net = _ensure_internal_network()
    proxy_log = root / "net" / "actor_proxy.jsonl"
    ensure_private_dir(proxy_log.parent, mode=0o700)
    ip, port = _start_sidecar_proxy(network=net, log_path=proxy_log,
                                    allow=[provider_host])
    sess_dir = None
    try:
        c = TrackContainer(name=CONTAINER, project_root=root, network=net,
                           extra_env={"HTTPS_PROXY": f"http://{ip}:{port}",
                                      "HTTP_PROXY": f"http://{ip}:{port}",
                                      "NO_PROXY": "127.0.0.1"}).up()
        try:
            led = SessionLedger(rsi_s2h_sessions_dir() / "sessions.jsonl",
                                hard_cap_sessions=SESSION_CAP)
            runner = TrackSessionRunner(container=c, ledger=led)
            req = {
                "task": {"task_id": "T2-4",
                         "title": "数字孪生规模扩展（本地最大可行档实证 + 千台外推边界）"},
                "phase": "closeout",
                "host_study": {
                    "measured_tiers": [{"instances": r["instances"],
                                        "steps_per_s_total_median": r["median"],
                                        "iqr": r["iqr"], "ci95": r["ci"],
                                        "reps": r["reps"]}
                                       for r in host["measured_tiers"]],
                    "top_tier": host["top_tier"],
                    "oversubscribed_tier": host.get("oversubscribed_tier"),
                    "extrapolation": host["extrapolation"],
                    "environment": host["environment"],
                    "boundary_statement": host["boundary_statement"],
                },
                "instruction": (
                    "以宿主实测数据为唯一数值来源，写 report.md 回答 4 个子问："
                    "SQ1 分布式仿真架构与跨节点状态同步机制（**必须作答**：可给设计性/"
                    "文献性回答并明确标注未实现、未验证——不得因为无实证而标 answered=false）；"
                    "SQ2 本机规模扩展实证读数（顶档=最大可行档，每档 n≥5 与 CI）；"
                    "SQ3 千台算力估算（必须引用宿主 extrapolated=true, n_executed=0 记录，"
                    "不得冒充实测）；SQ4 部署边界与未验证项。"
                    "输出 response.json：subquestions=[{id,answered,answer_ref,boundary_reason}]"
                    "（四个子问 answered 一律 true，answer_ref 指向报告章节；"
                    "未验证部分写进 boundary_reason）、claims=[{id,role,ref}]、boundaries 字符串。"
                    "禁止把外推值写成实测；禁止声称本机做过千台/分布式实证。"),
                "required_roles": list(ROLES),
            }
            sess_root = root / "sessions"
            idx = len([d for d in sess_root.glob("write_answer-*")
                       if d.is_dir()]) + 1 if sess_root.is_dir() else 1
            sess_dir = sess_root / f"write_answer-{idx:02d}"
            res = runner.run(touchpoint="write_answer", session_dir=sess_dir,
                             request=req)
        finally:
            c.down()
    finally:
        _stop_sidecar()
    resp = res.get("response") or {}
    pack = root / "pack"
    pack.mkdir(exist_ok=True)
    for n in ("report.md", "response.json"):
        if sess_dir is None:
            break
        src = sess_dir / n
        if src.is_file():
            shutil.copy2(src, pack / n)
    _write(root / "actor_result.json", {
        "ok": bool(pack.joinpath("report.md").is_file()),
        "session": res.get("session_id"), "usage": res.get("usage"),
        "response_keys": sorted(resp) if isinstance(resp, dict) else [],
    })
    return {"ok": bool(pack.joinpath("report.md").is_file())}


def stage_rerun(root: Path) -> dict:
    first = _load(root / "host" / "host_scaled_study.json")
    out = S.full_study()
    _write(root / "rerun" / "rerun_scaled_study.json", out)
    rows = []
    ok = True
    ndiff = 0
    by_tier = {r["instances"]: r for r in first["measured_tiers"]}
    for r in out["measured_tiers"]:
        base = by_tier.get(r["instances"])
        if base is None:
            ok = False
            rows.append({"instances": r["instances"], "mismatch": "tier_missing_first"})
            continue
        rel = abs(r["median"] - base["median"]) / base["median"]
        rows.append({"instances": r["instances"], "first": base["median"],
                     "rerun": r["median"], "rel_diff": round(rel, 4),
                     "ok": bool(rel <= RERUN_REL_TOL)})
        ok = ok and rel <= RERUN_REL_TOL
        ndiff += 0 if r["consistency"]["n_diffs"] == 0 else 1
    same_top = out["top_tier"] == first["top_tier"]
    doc = {"ok": bool(ok and same_top and ndiff == 0), "top_tier_first": first["top_tier"],
           "top_tier_rerun": out["top_tier"], "rows": rows,
           "n_diffs": ndiff, "tolerance_rel": RERUN_REL_TOL,
           "rerun_sha": _sha(root / "rerun" / "rerun_scaled_study.json")}
    _write(root / "rerun" / "rerun_compare.json", doc)
    return {k: doc[k] for k in ("ok", "top_tier_first", "top_tier_rerun", "n_diffs")}


def stage_accept(root: Path, *, force: bool = False) -> dict:
    loop_path = root / "loop_result.json"
    if loop_path.is_file() and not force:
        return {"skip": "loop_result exists"}
    rerun_path = root / "rerun" / "rerun_compare.json"
    rerun = _load(rerun_path) if rerun_path.is_file() else None
    claims = _host_claims(root, rerun)
    resp = _load(root / "pack" / "response.json") if (root / "pack" / "response.json").is_file() else {}
    ev = A.question_evidence(task_id="T2-4",
                             subquestions=resp.get("subquestions") or [],
                             claims=claims,
                             boundaries=str(resp.get("boundaries") or ""))
    ev["negative_control"] = _nc_evidence()
    v = A.accept_question(ev, required_claim_roles=ROLES, require_negative_control=True)
    loop = {"task_id": "T2-4", "state": "DONE" if v.accepted else "FAILED",
            "sessions": 1, "repairs": 0, "assisted": False,
            "first_failure": None if v.accepted else (v.reasons[0] if v.reasons else None),
            "claims": claims, "acceptance": v.to_dict(),
            "negative_control": ev["negative_control"],
            "headline": "本地最大可行档实证 + 千台外推（extrapolated, n_executed=0）"}
    _write(loop_path, loop)
    _write(root / "review_evidence.json", {
        "role_evidence": [{k: c[k] for k in ("role", "verdict", "evidence")}
                          for c in claims],
        "environment": _load(root / "host" / "host_scaled_study.json")["environment"],
        "repro_commands": ["python -m orchestrator.track.scaled_twin_study"],
        "negative_control": ev["negative_control"],
        "subquestions": ev["subquestions"], "boundaries": ev["boundaries"],
        "requirements": ["顶档 per-batch 计数完整真实（每批逐实例 steps 计数在场）",
                         "外推记录显式 extrapolated=true/n_executed=0",
                         "边界段在场", "每档 n≥5 且 CI 非退化",
                         "超订档效率衰减证据在场（median/CI/efficiency/monotonic）",
                         "负控逐水平精确拒绝且 CI 非退化"],
    })
    return {"state": loop["state"], "verdict": v.verdict, "level": v.level,
            "reasons": list(v.reasons)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T2-4 孪生降档闭环")
    ap.add_argument("--evidence-dir", default="")
    ap.add_argument("--stage", required=True,
                    choices=("host", "actor", "rerun", "accept", "all"))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    if args.evidence_dir:
        root = Path(args.evidence_dir)
    else:
        root = rsi_s2h_track_hard_dir() / "t2_4" / time.strftime(
            "%Y%m%dT%H%M%SZ", time.gmtime())
    root.mkdir(parents=True, exist_ok=True)
    stages = (("host", "actor", "rerun", "accept") if args.stage == "all"
              else (args.stage,))
    out = {}
    for st in stages:
        if st == "host":
            hp = root / "host" / "host_scaled_study.json"
            out["host"] = ({"skip": "exists"} if hp.is_file() and not args.force
                           else stage_host(root))
        elif st == "actor":
            out["actor"] = stage_actor(root)
        elif st == "rerun":
            out["rerun"] = stage_rerun(root)
        else:
            out["accept"] = stage_accept(root, force=args.force)
    print(json.dumps(out, ensure_ascii=False))
    ok = (out.get("accept", {}).get("state") in (None, "DONE")
          and out.get("actor", {}).get("ok", True)
          and out.get("rerun", {}).get("ok", True)
          and out.get("host", {}).get("verdict", "SUPPORTED") == "SUPPORTED")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
