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
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2h_baseline_evidence_dir,
                                               rsi_s2h_baseline_prereg_dir, rsi_s2h_calibration_evidence_dir,
                                               rsi_s2h_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import r2p_twin_study as S  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from scripts.track.items.push.run_engineering_push import (  # noqa: E402
    _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar,
    probe_sidecar_egress, sidecar_egress)
from scripts.track.r2p import lock_baseline as LOCK  # noqa: E402
from orchestrator.track.r2p_taskset import (AVOIDABLE_FAILURE_CLASSES,  # noqa: E402
                                            NC_NOTE, ROLES)

SESSION_CAP = 60
MAX_REPAIRS = 2
CONTAINER = "simpraxis-s2h-baseline"

#: 角色/NC 单一真值见 orchestrator/track/r2p_taskset.py（LOCK 同源引用）。


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def _write(p: Path, doc: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                 encoding="utf-8")


def _should_skip(root: Path, *, force: bool = False) -> bool:
    if force:
        return False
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
    def _control_verdict(ci: dict) -> str:
        # rev17（评审 B R2）：T1/T3 的 NC 判词由对照臂 CI 派生（非退化且中位>0），
        # 不再是名义 SUPPORTED；CI 若退化/非正 → REFUTED（运行控制失败）。
        return ("SUPPORTED" if float(ci["upper"]) > float(ci["lower"])
                and float(ci["lower"]) >= 0.0 else "REFUTED")

    if v == "T1":
        # rev17（评审 D'3）：负控 CI 用**对照臂自身**（homogeneous throughput）的独立 CI，
        # 不复用处理比值 CI（否则负控与主区间相同、无区分力）。
        ci = S._ci(m["homogeneous"]["throughput"])
        return {"verdict": _control_verdict(ci), "ci": ci, "detail": NC_NOTE[v]}
    if v == "T2":
        # rev17：负控 CI 用干净批 throughput 的独立 CI。
        return {"verdict": "SUPPORTED" if m["other_instances_state_matches_clean"]
                else "REFUTED",
                "ci": S._ci(m["clean"]["throughputs"]), "detail": NC_NOTE[v]}
    if v == "T3":
        # rev17：负控 CI 用干净批 clean_ci（对照臂独立 CI），判词由 CI 派生。
        cc = {"lower": m["clean_ci"]["lower"], "upper": m["clean_ci"]["upper"],
              "level": m["clean_ci"]["level"], "n_blocks": m["clean_ci"]["n_blocks"]}
        return {"verdict": _control_verdict(cc), "ci": cc, "detail": NC_NOTE[v]}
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


#: 期望负控结果（design 2026-12-03 裁）：正结果任务期望 SUPPORTED（REFUTED 即拒），
#: 负结果任务（D'4 零效应 / D'5 within_band=false）期望 REFUTED——那是宿主真值的
#: 忠实体现；NC≠期望值才 fail-closed。
EXPECTED_NC = {"T1": "SUPPORTED", "T2": "SUPPORTED", "T3": "SUPPORTED",
               "T4": "REFUTED", "T5": "REFUTED"}


def _judge_answer(item: dict, study: dict, claims: list, resp: dict
                  ) -> "tuple[object, dict]":
    """验收单一代码路径（run_one 与零 LLM 验收干跑共用）。"""
    ev = A.question_evidence(task_id=item["id"],
                             subquestions=resp.get("subquestions") or [],
                             claims=claims,
                             boundaries=str(resp.get("boundaries") or ""))
    ev["negative_control"] = _nc(study)
    v = A.accept_question(ev, required_claim_roles=ROLES[item["variant"]],
                          require_negative_control=True)
    if v.accepted and (ev["negative_control"] or {}).get("verdict") != \
            EXPECTED_NC[item["variant"]]:
        v = A.Verdict("REJECT", "A2", ("NEGATIVE_CONTROL_REFUTED",), {})
    return v, ev


#: 效应题的方向与 CI 键（rev17：claim 判词由 CI 与假设侧派生）
_EFFECT_CI = {"T1": ("throughput_ratio_het_over_hom", "<1"),
              "T2": ("recovery_overhead_ratio", ">1"),
              "T3": ("degradation_ratio_loaded_over_clean", "<1")}


def _claim_verdict(variant: str, m: dict) -> str:
    """claim 顶层判词由宿主真值派生（rev16 B1/B2；rev17 扩至 T1/T2/T3）。

    T1/T2/T3：假设侧 SUPPORTED iff CI 完全落在假设侧；CI 完全落在反侧 → REFUTED；
    CI 含 1 → INCONCLUSIVE（「不可区分」，不得宣称效应）。
    T4 零效应题：study 自带 verdict；T5 负结果设计：within_band 决定。
    """
    if variant == "T4":
        return str(m.get("verdict") or "INCONCLUSIVE")
    if variant == "T5":
        return "SUPPORTED" if m.get("within_band") else "REFUTED"
    key, side = _EFFECT_CI[variant]
    d = m[key]
    lo, hi = float(d["lower"]), float(d["upper"])
    if side == "<1":
        if hi < 1.0:
            return "SUPPORTED"
        return "REFUTED" if lo > 1.0 else "INCONCLUSIVE"
    if lo > 1.0:
        return "SUPPORTED"
    return "REFUTED" if hi < 1.0 else "INCONCLUSIVE"


def _host_claim(item: dict, study_path: Path, rerun: dict) -> dict:
    study = _load(study_path)
    m = study["measurements"]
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
    claim_verdict = _claim_verdict(v, m)
    # 一致性记录（rev16，评审 B2）：claim 判词与同 study 负控判词同屏可读，必须解释得通。
    # T4 的 INCONCLUSIVE 与零效应负控 REFUTED 指同一事实（无效应）；T1–T3 的正结果
    # claim 与「运行有效性」负控语义不同层，NC 失败由 EXPECTED_NC 在验收处 fail-closed。
    nc_verdict = str(_nc(study).get("verdict"))
    # 分层语义（rev17）：NC 验运行有效性、claim 验效应。T1–T3 里运行控制成立
    # （NC=SUPPORTED）与**任何** claim 判词（SUPPORTED/INCONCLUSIVE/REFUTED）相容；
    # NC=REFUTED 时与 claim=REFUTED 相容（同向失败）。T4 零效应映射单独保留。
    layered = (v in ("T1", "T2", "T3")
               and ((nc_verdict == "SUPPORTED") or claim_verdict == nc_verdict))
    consistent = (claim_verdict == nc_verdict
                  or (v == "T4" and claim_verdict == "INCONCLUSIVE"
                      and nc_verdict == "REFUTED")
                  or layered)
    if v in ("T4", "T5") and not consistent:
        raise ValueError(f"CLAIM_NC_MISMATCH:{v}:{claim_verdict}vs{nc_verdict}")
    return {"id": ROLES[v][0], "role": ROLES[v][0], "verdict": claim_verdict,
            "verdict_consistency": {"nc_verdict": nc_verdict,
                                    "consistent": consistent,
                                    "layers": "claim=effect, nc=run_validity"},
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
            # rev16（评审 B2）：verdict_consistency 是宿主侧审计字段（claim↔NC 互证），
            # 不随 actor-facing request 下发（否则 INCONCLUSIVE+REFUTED 并列无解释）。
            "claims": [{k: v for k, v in c.items() if k != "verdict_consistency"}
                       for c in (claims or [])],
            "rejected_claims": [],
            "subquestions": item["subquestions"],
            "required_roles": ROLES[item["variant"]]}


_COMPARE_KEY = {
    # rev11：T1 比较**主张指标** ratio（绝对 median 随机器态漂移=伪影）
    "T1": ("throughput_ratio_het_over_hom", "ratio"),
    "T2": ("recovery_overhead_ratio", "ratio"),
    "T3": ("degradation_ratio_loaded_over_clean", "ratio"),
    "T4": ("ratio_median",),
    "T5": ("relative_error",),
}


def _stable_rerun(variant: str, study: dict, *, cache: "dict | None" = None,
                  runs: int = 3,
                  study_fn=None) -> "tuple[dict, dict]":
    """宿主独立复跑：median-of-3 估计量（design 裁 B1，容差公式逐字不动）。

    单次计时的噪声（空闲实测范围≈容差）会让检查在噪声边缘随机开火；三次取中位
    只压估计量方差、不放大容差——对系统性真漂移检出力不变。cache 注入时保持
    单次判定（单测确定性路径）。
    """
    if cache is not None:
        return cache, _rerun_status(cache, study)
    fn = study_fn or (lambda v: S.full_study(v)["measurements"])
    samples = [fn(variant) for _ in range(runs)]
    path = _COMPARE_KEY.get(variant, ())
    vals: "list[float]" = []
    for m in samples:
        cur = m
        for k in path:
            cur = cur.get(k) if isinstance(cur, dict) else None
        if cur is not None:
            vals.append(float(cur))
    out = samples[0]
    median = None
    if vals:
        vals_sorted = sorted(vals)
        median = vals_sorted[len(vals_sorted) // 2]
        out = json.loads(json.dumps(samples[0]))
        cur = out
        for k in path[:-1]:
            cur = cur.setdefault(k, {})
        if path:
            cur[path[-1]] = median
    status = _rerun_status(out, study)
    status["estimator"] = {"kind": "median_of_3", "samples": vals,
                           "median": median, "runs": runs}
    return out, status


_NOISE_GATE = "noise_gate.json"


def _require_noise_gate(lock_rep: dict) -> dict:
    """基线前预检闸（design 2026-12-03 裁定）：噪声表征门必须存在、通过、
    且绑定当前 LOCK 与 d_set——防止在噪声边缘启动付费基线。"""
    path = rsi_s2h_baseline_evidence_dir() / _NOISE_GATE
    if not path.is_file():
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_MISSING",
                                     "path": str(path)}))
    gate = _load(path)
    if not gate.get("ok"):
        bad = [t.get("id") for t in gate.get("tasks") or []
               if t.get("margin") is None or
               (t.get("margin") is not None and t["margin"] < gate.get("min_margin", 2.0))]
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_FAILED",
                                     "tasks": bad}, ensure_ascii=False))
    if gate.get("rules_sha256") != lock_rep.get("rules_sha256"):
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_STALE_LOCK",
                                     "gate": gate.get("rules_sha256"),
                                     "lock": lock_rep.get("rules_sha256")}))
    if gate.get("d_set_sha256") != _sha(rsi_s2h_baseline_prereg_path()):
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_D_SET_CHANGED"}))
    if gate.get("schema") != "simpraxis.rsi_s2h.noise_gate.v2":
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_SCHEMA"}))
    if int(gate.get("runs", 0)) < int(gate.get("min_runs", 10)):
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_RUNS_TOO_FEW",
                                     "runs": gate.get("runs")}))
    if not gate.get("generated_at_utc"):
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_NO_TIMESTAMP"}))
    # 预注册参数必须与 LOCK 声明一致（评审 A/B：防旧/异版闸件混入）
    if float(gate.get("alpha", -1)) != 0.05:
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_ALPHA_MISMATCH"}))
    if float(gate.get("min_margin", -1)) != 2.0:
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_MARGIN_MISMATCH"}))
    if int(gate.get("min_runs", -1)) != 10:
        raise SystemExit(json.dumps({"refused": "NOISE_GATE_MIN_RUNS_MISMATCH"}))
    overrides = gate.get("tolerance_overrides") or {}
    decisions = {t.get("variant"): t.get("decision")
                 for t in gate.get("tasks") or []}
    for variant, ov in overrides.items():
        tol = float(ov.get("tolerance"))
        if not (0.0 < tol < 2.0 * _NOISE_FLOOR_CAP):
            raise SystemExit(json.dumps(
                {"refused": "TOLERANCE_OVERRIDE_INVALID",
                 "variant": variant, "tolerance": tol}))
        if decisions.get(variant) != "pass_noise_floor":
            raise SystemExit(json.dumps(
                {"refused": "TOLERANCE_OVERRIDE_WITHOUT_DECISION",
                 "variant": variant}))
    rules_path = rsi_s2h_baseline_prereg_dir() / "rules_bundle.json"
    lock_overrides = ({k: dict(v) for k, v in
                       (_load(rules_path).get("tolerance_overrides") or {}).items()}
                      if rules_path.is_file() else {})
    if {k: dict(v) for k, v in overrides.items()} != lock_overrides:
        raise SystemExit(json.dumps(
            {"refused": "OVERRIDES_NOT_IN_LOCK",
             "gate": overrides, "lock": lock_overrides}, ensure_ascii=False))
    global _TOLERANCE_OVERRIDES
    _TOLERANCE_OVERRIDES = {k: dict(v) for k, v in overrides.items()}
    return gate


_ACCEPTANCE_DRYRUN = "acceptance_dryrun.json"


def _require_acceptance_dryrun(lock_rep: dict) -> dict:
    """验收路径正/负控干跑闸（design 2026-12-03）：基线前必须通过并与 LOCK 绑定。"""
    path = rsi_s2h_baseline_evidence_dir() / _ACCEPTANCE_DRYRUN
    if not path.is_file():
        raise SystemExit(json.dumps({"refused": "ACCEPTANCE_DRYRUN_MISSING",
                                     "path": str(path)}))
    rep = _load(path)
    if not rep.get("ok"):
        raise SystemExit(json.dumps({"refused": "ACCEPTANCE_DRYRUN_FAILED",
                                     "tasks": [t.get("id") for t in
                                               rep.get("tasks") or []
                                               if not (t.get("accept_ok") and
                                                       t.get("reject_ok") and
                                                       t.get("nc_case_ok") and
                                                       t.get("boundary_id_case_ok",
                                                             True) and
                                                       (t.get("answerability")
                                                        or {}).get("ok"))]}))
    if rep.get("rules_sha256") != lock_rep.get("rules_sha256"):
        raise SystemExit(json.dumps({"refused": "ACCEPTANCE_DRYRUN_STALE_LOCK"}))
    if rep.get("d_set_sha256") != _sha(rsi_s2h_baseline_prereg_path()):
        raise SystemExit(json.dumps({"refused": "ACCEPTANCE_DRYRUN_D_SET_CHANGED"}))
    return rep


def run_one(item: dict, *, repairs_allowed: int, rerun_cache: dict,
            force: bool = False) -> dict:
    root = ensure_private_dir(rsi_s2h_baseline_evidence_dir() / item["id"], mode=0o700)
    if _should_skip(root, force=force):
        return {"skip": "DONE"}
    study_path = rsi_s2h_calibration_evidence_dir() / "precheck" / item["study_file"]
    if not study_path.is_file():
        raise SystemExit(json.dumps({"refused": "HOST_STUDY_MISSING",
                                     "path": str(study_path)}))
    # 宿主独立复跑（零 LLM）：median-of-3（design 裁 B1；容差公式不动）
    rerun, rerun_status = _stable_rerun(item["variant"], _load(study_path),
                                        cache=rerun_cache.get(item["variant"]))
    rerun_cache[item["variant"]] = rerun
    claims = [_host_claim(item, study_path, rerun_status)]
    # 预审（design 裁 A）：host claim 未审计 = 仪器故障 → 在消耗 actor 会话前停。
    if not (rerun_status.get("ok") and int(rerun_status.get("n_diffs", 1)) == 0):
        loop = {"task_id": item["id"], "name": item["name"],
                "variant": item["variant"],
                "state": "BLOCKED_INSTRUMENT_HOST_RERUN",
                "host_rerun": rerun_status, "claims": claims,
                "sessions": 0, "repairs": 0, "attempts": [], "tokens": 0,
                "supplier_stalls": 0, "first_attempt_accepted": False,
                "first_attempt_stalled": False,
                "first_failure": "INSTRUMENT_HOST_RERUN",
                "acceptance": {}, "negative_control": None}
        _write(root / "loop_result.json", loop)
        return {"state": "BLOCKED_INSTRUMENT_HOST_RERUN", "sessions": 0,
                "tokens": 0, "reasons": ["INSTRUMENT_HOST_RERUN"],
                "host_rerun": rerun_status}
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
                                    allow=[provider_host, "api.anthropic.com"],
                                    chain_host_proxy=True)
    egress_path = sidecar_egress()
    try:
        led = SessionLedger(rsi_s2h_sessions_dir() / "sessions.jsonl",
                            hard_cap_sessions=SESSION_CAP)
        attempt_no = 0
        repairs_used = 0
        stalls = 0
        v = None
        ev = None
        while True:
            attempt_no += 1
            sessions += 1
            sdir = sess_root / f"write_answer-{attempt_no:02d}"
            # 零 LLM 出口探测：链式是否生效 + 上游健康（停顿归因证据）。
            # 放在 t0 之前——wall_s 不含探测耗时（评审 LOW-1）。
            egress_probe = probe_sidecar_egress(provider_host)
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
                             "egress": egress_probe,
                             "session": res.get("session_id")})
            if stalled:
                stalls += 1
                if stalls >= 3:
                    v = None
                    break
                continue
            resp = res.get("response") or {}
            v, ev = _judge_answer(item, _load(study_path), claims, resp)
            if not v.accepted:
                attempts[-1]["failure_class"] = "actor"
            if v.accepted or repairs_used >= repairs_allowed:
                break
            repairs_used += 1
    finally:
        _stop_sidecar()
    tokens = sum((a["usage"].get("input_tokens", 0) or 0)
                 + (a["usage"].get("output_tokens", 0) or 0) for a in attempts)
    blocked_supplier = v is None
    loop = {"task_id": item["id"], "name": item["name"], "variant": item["variant"],
            "egress": egress_path, "host_rerun": rerun_status,
            "state": ("BLOCKED_SUPPLIER" if blocked_supplier
                      else ("DONE" if v.accepted else "FAILED")),
            "supplier_stalls": stalls,
            "first_attempt_accepted": bool(attempts and not attempts[0].get("stall")
                                           and len(attempts) == 1 and v and v.accepted),
            "first_attempt_stalled": bool(attempts and attempts[0].get("stall")),
            "sessions": sessions, "repairs": max(0, sessions - 1),
            "repair_failure_classes": [
                a.get("failure_class") for a in attempts
                if a.get("failure_class") and a["attempt"] > 1],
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
        # rev17（评审 D'3）：评审 pack 带完整宿主 measurements（逐块原始数据），
        # 不再只有 summary 的 ratio 字典。
        "host_study": _load(study_path)["measurements"],
        "subquestions": ev.get("subquestions") or [],
        "boundaries": ev.get("boundaries") or "",
    })
    return {"state": loop["state"], "sessions": sessions, "tokens": tokens,
            "reasons": (list(v.reasons) if v is not None else ["BLOCKED_SUPPLIER"])}


_TOL_FALLBACK = 0.25
#: 逐任务复跑容差覆盖（design 2026-12-03 正式化）：{variant: {source, tolerance}}
#: 来自 noise_gate.json 的 tolerance_overrides（噪声底规则，噪声底须 <50%）。
_TOLERANCE_OVERRIDES: "dict[str, dict]" = {}
_NOISE_FLOOR_CAP = 0.5


def _ci_for(variant: str, m: dict, path: "tuple[str, ...]") -> "dict | None":
    """复跑容差的来源：优先用 study 自身 CI 的相对半宽×2，无 CI 才回落。"""
    if path and path[0] in ("recovery_overhead_ratio",
                            "degradation_ratio_loaded_over_clean"):
        d = m.get(path[0]) or {}
        if d.get("lower") is not None and d.get("upper") is not None:
            return d
    if variant == "T4":
        return m.get("ratio_ci")
    if variant == "T1":
        d = m.get("throughput_ratio_het_over_hom") or {}
        if d.get("lower") is not None and d.get("upper") is not None:
            return d
    if variant == "T5":
        # 比较键是 relative_error；actual_ci 是**绝对吞吐**的 CI，拿它做相对误差
        # 容差会得到荒谬值（实测 2677×→复跑检查恒过）。无 relative_error 的 CI
        # 时如实回落 25% 并标注（仪器缺陷修复，2026-12-03）。
        d = m.get("relative_error_ci") or {}
        if d.get("lower") is not None and d.get("upper") is not None:
            return d
    return None


def _rerun_status(body: dict, study: "dict | None" = None) -> dict:
    """独立复跑一致性（P0-3 全量）：缺值/零基线显式计 diff 且 fail；
    容差优先取 study CI 相对半宽×2，否则回落 25% 并显式标注来源。"""
    if not body:
        return {"ok": False, "n_diffs": 1, "missing": ["<rerun>"], "details": []}
    if study is None:
        return {"ok": True, "n_diffs": 0, "missing": [], "details": []}
    m, r = study.get("measurements") or {}, body
    v = study.get("variant")
    keys = {
        "T1": [("throughput_ratio_het_over_hom", "ratio")],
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
    missing: "list[dict]" = []
    details: "list[dict]" = []
    for path in keys:
        name = ".".join(path)
        a, b = _get(m, list(path)), _get(r, list(path))
        if a is None or b is None:
            missing.append({"key": name, "study": a, "rerun": b})
            diffs += 1
            continue
        a, b = float(a), float(b)
        if abs(a) < 1e-12:
            missing.append({"key": name, "study": a, "rerun": b,
                            "reason": "zero_baseline"})
            diffs += 1
            continue
        rel = abs(b - a) / abs(a)
        override = _TOLERANCE_OVERRIDES.get(v)
        if override is not None:
            # 噪声底规则（design 正式化）：一致性检查分辨率 = 2×实测噪声底
            tol, source = float(override["tolerance"]), str(override["source"])
        else:
            ci = _ci_for(v, m, path)
            if ci is not None:
                half = (float(ci["upper"]) - float(ci["lower"])) / 2.0
                ref = float(ci.get("ratio", a)) if v == "T1" else a
                tol, source = abs(2.0 * half / ref), "study_ci_x2"
            else:
                tol, source = _TOL_FALLBACK, "fallback_25pct"
        ok = rel <= tol
        details.append({"key": name, "study": a, "rerun": b,
                        "rel_diff": round(rel, 6), "tolerance": round(tol, 6),
                        "tolerance_source": source, "ok": ok})
        if not ok:
            diffs += 1
    return {"ok": diffs == 0, "n_diffs": diffs, "missing": missing,
            "details": details}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' 基线（D' 集）")
    ap.add_argument("--task", action="append", default=[])
    ap.add_argument("--max-repairs", type=int, default=MAX_REPAIRS)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    rep = LOCK.assert_before_paid_session()
    gate = _require_noise_gate(rep)
    dryrun = _require_acceptance_dryrun(rep)
    gate_path = rsi_s2h_baseline_evidence_dir() / _NOISE_GATE
    head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "-C", str(REPO), "status", "--porcelain"],
                                capture_output=True, text=True).stdout.strip())
    _write(rsi_s2h_baseline_evidence_dir() / "run_manifest.json", {
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "git_head": head, "git_dirty": dirty, "lock": rep,
        "noise_gate": {
            "path": str(gate_path), "sha256": _sha(gate_path),
            "rules_sha256": gate.get("rules_sha256"),
            "d_set_sha256": gate.get("d_set_sha256"),
            "generated_at_utc": gate.get("generated_at_utc"),
            "runs": gate.get("runs"), "min_margin": gate.get("min_margin"),
            "tolerance_overrides": gate.get("tolerance_overrides"),
            "acceptance_dryrun": {"path": str(rsi_s2h_baseline_evidence_dir()
                                              / _ACCEPTANCE_DRYRUN),
                                  "sha256": _sha(rsi_s2h_baseline_evidence_dir()
                                                 / _ACCEPTANCE_DRYRUN),
                                  "ok": dryrun.get("ok")},
            "tasks": [{k: t.get(k) for k in
                       ("id", "key", "samples", "frozen", "median",
                        "n_runs", "same_side", "bias_driven",
                        "bias_rel", "dispersion_mad_rel", "iqr_rel",
                        "tolerance", "tolerance_source",
                        "fp_rate_single", "fp_rate_triples",
                        "max_median3_dev", "margin", "noise_floor_rel",
                        "decision", "error")}
                      for t in gate.get("tasks") or []]},
    })
    dset = _load(rsi_s2h_baseline_prereg_path())
    items = dset["items"]
    if args.task:
        items = [i for i in items if i["id"] in args.task]
    rerun_cache: dict = {}
    out = {}
    blocked = 0
    for item in items:
        out[item["id"]] = run_one(item, repairs_allowed=args.max_repairs,
                                  rerun_cache=rerun_cache, force=args.force)
        if out[item["id"]].get("state") == "BLOCKED_INSTRUMENT_HOST_RERUN":
            break       # 仪器故障（host 复跑未审计）：立即停基线，不烧后续会话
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
