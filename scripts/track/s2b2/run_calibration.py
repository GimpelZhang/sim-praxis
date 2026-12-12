#!/usr/bin/env python3
"""S2-B2 阶段 1：校准跑驱动（plan §3.1）。

每题 1 次 fresh 全自主 A–D 流程（Q-PLAN → Q-EXEC → Q-REPORT），宿主只在阶段末
按 question_specs 验证面核验。默认 ``--dry`` 只构造（不起容器、不付费）；``--live``
才真正起容器跑 actor（须经看门狗包装，见 ``watch_campaign.sh``）。

复用 ``orchestrator.track.session_runner``（TrackContainer / TrackSessionRunner）与
``SessionLedger``（会话面帽 386）。判据：三触点 ok + 响应 schema 合规 + track_2_answer
四段完整 = 题级首过；失败按失败类枚举分流（见 ``failure_taxonomy``）。

**硬规则 5**：``--live`` 必经 finally ``container.down()``；异常路径也 down。
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b2_calibration_evidence_dir, rsi_s2b2_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track.session_runner import TrackContainer  # noqa: E402
# 复用 S2-B1 的 DetachedTrackSessionRunner（I-07：输出重定向到容器内文件，
# 解决后台进程继承管道致 exec 挂到 timeout 的问题；比基类稳）。
from scripts.track.s2b.run_closedloop import DetachedTrackSessionRunner  # noqa: E402
from scripts.track.s2b2 import briefs as BR  # noqa: E402
from scripts.track.s2b2 import question_specs as QS  # noqa: E402

SESSION_CAP = 386
WALL_RC = {124, 137, 139}
WEIGHTS_DIR = "/mnt/artifacts/simpraxis/rsi_s2b2/weights"

#: T2 容器规格（镜像 + 全工具链只读挂载 + 网络调研 + GPU）。
T2_CONTAINER: "dict[str, Any]" = {
    "image": "sim-praxis/track-base:1",
    "venvs": "/mnt/venvs",              # mujoco/maniskill/sapien/genesis/libero/robocasa/isaac 等
    "assets": "/mnt/assets/simpraxis",
    "uv_share": "/home/vipuser/.local/share/uv",
    "gpus": True,
    "network": "host",
    "extra_env": {
        "MUJOCO_GL": "egl",
        "HF_ENDPOINT": "https://hf-mirror.com",
        "HF_HOME": f"{WEIGHTS_DIR}/hf",
        "PYTHONUNBUFFERED": "1",
        "OMNI_KIT_ACCEPT_EULA": "YES",
        "ACCEPT_EULA": "Y",
    },
}


def _volumes() -> "list[str]":
    return [
        f"{T2_CONTAINER['venvs']}:{T2_CONTAINER['venvs']}:ro",
        f"{T2_CONTAINER['assets']}:{T2_CONTAINER['assets']}:ro",
        f"{T2_CONTAINER['uv_share']}:{T2_CONTAINER['uv_share']}:ro",
        f"{WEIGHTS_DIR}:{WEIGHTS_DIR}:rw",
    ]


def make_container(qid: str, project_root: Path, container_name: str | None = None) -> TrackContainer:
    return TrackContainer(
        name=container_name or f"s2b2-{qid}-{uuid.uuid4().hex[:6]}",
        project_root=project_root,
        image=T2_CONTAINER["image"],
        gpus=T2_CONTAINER["gpus"],
        network=T2_CONTAINER["network"],
        extra_env=T2_CONTAINER["extra_env"],
        volumes=_volumes(),
    )


def _exec_complete(record: Mapping[str, Any] | None) -> bool:
    """Q-EXEC 一会话是否把执行做「完」（用于多会话续跑终止判定）。

    完成 = rc==0 且 response.ok 且 status 非 PARTIAL/CONTINUE/INCOMPLETE。
    墙中断（rc=124）或显式 PARTIAL 不算完成 → 续下一会话。
    """
    if not record:
        return False
    if record.get("rc") != 0:
        return False
    resp = record.get("response") or {}
    if resp.get("ok") is not True:
        return False
    status = str(resp.get("status", "")).upper()
    return status not in ("PARTIAL", "CONTINUE", "INCOMPLETE")


def _schema_ok(stage: str, resp: Mapping[str, Any]) -> "list[str]":
    """最小响应 schema 合规检查（返回问题清单）。"""
    problems = []
    if not isinstance(resp, Mapping) or resp.get("ok") is not True:
        problems.append(f"{stage}: ok!=True")
        return problems
    if stage == "Q-PLAN":
        if not resp.get("chain_decision"):
            problems.append("Q-PLAN: 缺 chain_decision")
        if not resp.get("experiment_design"):
            problems.append("Q-PLAN: 缺 experiment_design")
    elif stage == "Q-EXEC":
        if not resp.get("runs"):
            problems.append("Q-EXEC: 缺 runs")
    elif stage == "Q-REPORT":
        if not resp.get("answer_path"):
            problems.append("Q-REPORT: 缺 answer_path")
        if not resp.get("claims"):
            problems.append("Q-REPORT: 缺 claims")
    return problems


def run_question(qid: str, *, dry: bool = True, workroot: Path,
                 timeout_s: int = 14400, max_turns: int = 600,
                 max_exec_sessions: int = 3, mode: str = "standard",
                 stages: "tuple[str, ...]" = ("Q-PLAN", "Q-EXEC", "Q-REPORT")
                 ) -> "dict[str, Any]":
    """跑一题的触点（默认三触点，可用 stages 限定做付费冒烟）；返回结果 dict。"""
    if qid not in QS.QUESTION_SPECS:
        raise ValueError(f"未知题目 {qid!r}")
    for s in stages:
        if s not in BR.STAGE_KEYS:
            raise ValueError(f"未知触点 {s!r}")
    spec = QS.QUESTION_SPECS[qid]
    qroot = Path(workroot) / qid
    qroot.mkdir(parents=True, exist_ok=True)
    # 三触点的 request（upstream 在 live 时填充）
    reqs = {
        "Q-PLAN": BR.stage_brief(qid=qid, stage="Q-PLAN", mode=mode),
        "Q-EXEC": BR.stage_brief(qid=qid, stage="Q-EXEC", mode=mode),
        "Q-REPORT": BR.stage_brief(qid=qid, stage="Q-REPORT", mode=mode),
    }

    if dry:
        # 构造并落 request 到各触点目录；不起容器、不付费。
        plan = {}
        for stage, req in reqs.items():
            d = qroot / f"{stage.lower()}-dry"
            d.mkdir(parents=True, exist_ok=True)
            (d / "request.json").write_text(
                json.dumps(req, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8")
            plan[stage] = {"workspace": str(d),
                           "deliverable": req["deliverable_schema"]}
        return {"schema": "simpraxis.rsi_s2b2.calibration_dry.v1",
                "qid": qid, "slug": spec.slug, "kind": spec.kind,
                "verification": spec.verification, "iterations": plan,
                "dry": True}

    # ---- live ----
    container = make_container(qid, qroot)
    ledger = SessionLedger(rsi_s2b2_sessions_dir() / "sessions.jsonl",
                           hard_cap_sessions=SESSION_CAP)
    runner = DetachedTrackSessionRunner(
        container=container, ledger=ledger, timeout_s=timeout_s,
        max_turns=max_turns, instructions=dict(BR.T2_INSTRUCTIONS),
        output_format="stream-json")
    records: "dict[str, Any]" = {}
    try:
        container.up()
        r1 = None
        exec_records: "list[dict[str, Any]]" = []
        if "Q-PLAN" in stages:
            d1 = qroot / "q-plan" / f"a1-{uuid.uuid4().hex[:6]}"
            r1 = runner.run(touchpoint="Q-PLAN", session_dir=d1, request=reqs["Q-PLAN"])
            records["Q-PLAN"] = r1
        if "Q-EXEC" in stages:
            # 可多会话：共享工作区，墙中断后下一会话续（计划 §3.0.5「可多会话」）。
            exec_dir = qroot / "q-exec"
            exec_dir.mkdir(parents=True, exist_ok=True)
            for k in range(1, max_exec_sessions + 1):
                req_exec = BR.stage_brief(
                    qid=qid, stage="Q-EXEC", mode=mode,
                    upstream={"plan": (r1 or {}).get("response") or {},
                              "exec": {"attempt": k, "max": max_exec_sessions}})
                rk = runner.run(touchpoint="Q-EXEC", session_dir=exec_dir, request=req_exec)
                exec_records.append(rk)
                if _exec_complete(rk):
                    break
                # 未完成：墙/静默 → 续；明确 ok=false 终止 → 不再续
                if rk.get("rc") not in WALL_RC and (rk.get("response") or {}).get("ok") is False:
                    break
            records["Q-EXEC"] = exec_records[-1] if exec_records else {}
        if "Q-REPORT" in stages:
            req_rep = BR.stage_brief(qid=qid, stage="Q-REPORT", mode=mode,
                                     upstream={"plan": (r1 or {}).get("response") or {},
                                               "exec": (records.get("Q-EXEC") or {}).get("response") or {}})
            d3 = qroot / "q-report" / f"a1-{uuid.uuid4().hex[:6]}"
            r3 = runner.run(touchpoint="Q-REPORT", session_dir=d3, request=req_rep)
            records["Q-REPORT"] = r3
    finally:
        container.down()

    schema_problems: "list[str]" = []
    for stage in stages:
        rec = records.get(stage) or {}
        schema_problems += _schema_ok(stage, rec.get("response") or {})
    answer_problems = _collect_answer(qid, spec.slug, records) if "Q-REPORT" in stages else []
    full = tuple(stages) == ("Q-PLAN", "Q-EXEC", "Q-REPORT")
    exec_ok = ("Q-EXEC" not in stages) or (bool(exec_records) and _exec_complete(exec_records[-1]))
    stage_rc_ok = all((records.get(s) or {}).get("rc") == 0 for s in stages if s != "Q-EXEC")
    plan_rec = records.get("Q-PLAN") or {}
    if "Q-PLAN" in stages and plan_rec.get("rc") == 0:
        design_ok, design_detail = _design_feasible(plan_rec.get("response") or {})
    else:
        design_ok, design_detail = True, "plan_not_evaluated"
    # 升档轮：目标达成口径（R2 测量口径，题面目标须达成，非仅诚实报告）
    if mode == "upgrade":
        from scripts.track.s2b2 import upgrade_specs as UG

        def _clean(d):
            # F3：剥离 actor 可写的 `_` 前缀键（_host_recomputed/_q11_host_scored 只能宿主置）
            return {k: v for k, v in d.items() if not str(k).startswith("_")}

        reported: dict = {}
        m = (records.get("Q-REPORT") or {}).get("response", {}).get("measurements")
        if isinstance(m, dict):
            reported.update(_clean(m))
            gm = m.get("goal_metrics")   # actor 按 report_flat_required 报的扁平标量
            if isinstance(gm, dict):
                for kk, vv in _clean(gm).items():
                    reported.setdefault(kk, vv)   # 不覆盖已测量键（防 shadowing 假过）
        for er in exec_records:
            for run in ((er.get("response") or {}).get("runs") or []):
                mm = run.get("measurements")
                if isinstance(mm, dict):
                    for kk, vv in _clean(mm).items():
                        reported.setdefault(kk, vv)
        if qid == "Q11":
            # 宿主按冻结 rubric 对 actor 结构化论断打方向正确率，覆盖 actor 自报（答案键在 host）
            claims = (records.get("Q-REPORT") or {}).get("response", {}).get("claims")
            acc, n_scored = UG.score_q11_claims(claims)
            reported["rubric_direction_accuracy"] = acc
            reported["_q11_host_scored"] = True
            reported["_q11_n_scored"] = n_scored
        goal_ok, goal_problems, goal_detail = UG.goal_achieved(qid, reported)
    else:
        goal_ok, goal_problems, goal_detail = True, [], {}
    first_pass = (full and not schema_problems and not answer_problems
                  and stage_rc_ok and exec_ok and design_ok and goal_ok)
    return {
        "schema": "simpraxis.rsi_s2b2.calibration_result.v1",
        "qid": qid, "slug": spec.slug, "verification": spec.verification,
        "mode": mode,
        "first_pass": first_pass,
        "schema_problems": schema_problems,
        "answer_problems": answer_problems,
        "design_feasible": design_ok, "design_detail": design_detail,
        "goal_achieved": goal_ok, "goal_problems": goal_problems,
        "goal_detail": goal_detail,
        "rcs": {s: (records.get(s) or {}).get("rc") for s in records},
        "exec_sessions": len(exec_records),
        "failure_class": _classify(records, schema_problems, answer_problems,
                                   design_ok=design_ok, exec_ok=exec_ok, goal_ok=goal_ok),
    }


def _collect_answer(qid: str, slug: str, records: Mapping[str, Any]) -> "list[str]":
    """把 Q-REPORT 的 track_2_answer.md 落到人类可读 + 证据两处；返回问题清单。"""
    from scripts.track.s2b2 import answers as AN
    rep = (records.get("Q-REPORT") or {}).get("response") or {}
    ws = (records.get("Q-REPORT") or {}).get("workspace")
    if not rep.get("answer_path") or not ws:
        return ["Q-REPORT: 缺 answer_path/workspace"]
    src = Path(ws) / "track_2_answer.md"
    if not src.is_file():
        return [f"Q-REPORT: 工作区无 track_2_answer.md（{src}）"]
    body = src.read_text(encoding="utf-8")
    problems = AN.validate_answer_md(body)
    if problems:
        return problems
    try:
        AN.write_answer(qid, slug, 1, body, overwrite=False)
    except FileExistsError:
        pass  # 已有本轮答案（重跑不覆盖由 round 版本化处理）
    return []


def _design_feasible(plan_resp: Mapping[str, Any]) -> "tuple[bool, str]":
    """Q-PLAN 资源计划是否在 12h 预算内可行（design 2026-12-11 裁决①a）。

    设计超出预算 = EXPERIMENT_DESIGN_FLAWED（actor 类：设计可行实验是被测能力）。
    """
    rp = (plan_resp or {}).get("resource_plan") or {}
    est = rp.get("estimated_wall_h")
    sessions = rp.get("sessions_planned")
    try:
        est_f = float(est)
    except (TypeError, ValueError):
        return False, "resource_plan.estimated_wall_h 缺失/非数（设计要求 12h 内可行）"
    if est_f > 12.0001:
        return False, f"estimated_wall_h={est_f}>12（设计超预算）"
    if sessions is not None:
        try:
            if int(sessions) > 3:
                return False, f"sessions_planned={sessions}>3（超 4h×3 帽）"
        except (TypeError, ValueError):
            pass
    return True, ""


_SUPPLIER_STALL_MARKERS = ("connection lost", "server_error", "api error",
                           "mid-response", "overloaded", "502", "503", "504")
_SUPPLIER_QUOTA_MARKERS = ("usage limit", "429", "quota", "rate limit")


def _supplier_signal(records: Mapping[str, Any]) -> "str | None":
    """失败会话（rc≠0）文本里是否出现供应商类信号（API 断连/配额）。"""
    for r in records.values():
        r = r or {}
        if r.get("rc") in (0, None):
            continue
        low = (r.get("text") or "").lower()
        if any(m in low for m in _SUPPLIER_QUOTA_MARKERS):
            return "SUPPLIER_QUOTA"
        if any(m in low for m in _SUPPLIER_STALL_MARKERS):
            return "SUPPLIER_STALL"
    return None


def _classify(records: Mapping[str, Any], schema_problems, answer_problems,
              *, design_ok: bool = True, exec_ok: bool = True,
              goal_ok: bool = True) -> str:
    # 供应商类（API 断连/配额）优先：失败会话文本命中 → 排除出难度（仪器/供应商类）
    sup = _supplier_signal(records)
    if sup:
        return sup
    rcs = {s: (records.get(s) or {}).get("rc") for s in records}
    # 单会话触点（Q-PLAN/Q-REPORT）墙 / Q-EXEC 未在 12h 帽内完成 → WALL 类（仪器/预算）
    if any(rc in WALL_RC for rc in rcs.values() if rc is not None):
        qexec_not_done = ("Q-EXEC" in records) and not exec_ok
        return "WALL_12H" if qexec_not_done else "WALL_CLOCK_EXCEEDED"
    if not design_ok:
        return "EXPERIMENT_DESIGN_FLAWED"
    if any(rc not in (0, None) for rc in rcs.values()):
        return "TOOLCHAIN_BUG"
    if not goal_ok:
        return "OBJECTIVE_UNMET"      # 升档轮：过程做完但科学目标未达成（actor 类）
    if answer_problems:
        return "CLAIM_UNSUPPORTED"
    if schema_problems:
        return "OBJECTIVE_UNMET"
    return "NONE"


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B2 阶段 1 校准驱动")
    ap.add_argument("--qid", default="Q7")
    ap.add_argument("--qids", default=None,
                    help="逗号分隔题目列表（优先于 --qid/--all；用于只跑剩余题）")
    ap.add_argument("--all", action="store_true", help="跑 CALIBRATION_SAMPLE 全部 6 题")
    ap.add_argument("--live", action="store_true", help="真正起容器跑 actor（默认 dry）")
    ap.add_argument("--stages", default="Q-PLAN,Q-EXEC,Q-REPORT",
                    help="限定触点（逗号分隔；冒烟用 Q-PLAN）")
    ap.add_argument("--workroot", type=Path, default=None)
    ap.add_argument("--timeout-s", type=int, default=14400,
                    help="单会话墙（缺省 4h，对齐 S2-B1/计划墙语义）")
    ap.add_argument("--max-turns", type=int, default=600)
    ap.add_argument("--exec-sessions", type=int, default=3,
                    help="Q-EXEC 最多会话数（墙中断后共享工作区续跑）")
    ap.add_argument("--mode", default="standard", choices=("standard", "upgrade"),
                    help="standard=完成口径首轮；upgrade=目标达成口径（升档轮）")
    ap.add_argument("--report", type=Path, default=None)
    args = ap.parse_args(argv)

    from scripts.track.s2b2 import calibration as CAL
    if args.qids:
        qids = [q.strip() for q in args.qids.split(",") if q.strip()]
    elif args.all:
        qids = list(CAL.CALIBRATION_SAMPLE)
    else:
        qids = [args.qid]
    stages = tuple(s.strip() for s in args.stages.split(",") if s.strip())
    workroot = args.workroot or (rsi_s2b2_calibration_evidence_dir() / "runs")
    workroot.mkdir(parents=True, exist_ok=True)
    results = []
    for qid in qids:
        print(f"[s2b2] {qid} {'LIVE' if args.live else 'dry'} stages={stages} ...", flush=True)
        try:
            results.append(run_question(qid, dry=not args.live, workroot=workroot,
                                        timeout_s=args.timeout_s, max_turns=args.max_turns,
                                        max_exec_sessions=args.exec_sessions,
                                        mode=args.mode, stages=stages))
        except Exception as e:  # 单题异常不中止整批（长跑无人值守）；记 HARNESS_BUG
            results.append({"schema": "simpraxis.rsi_s2b2.calibration_result.v1",
                            "qid": qid, "first_pass": False,
                            "failure_class": "HARNESS_BUG",
                            "error": f"{type(e).__name__}: {str(e)[:500]}"})
    out = {"schema": "simpraxis.rsi_s2b2.calibration_batch.v1",
           "live": args.live, "mode": args.mode, "stages": list(stages), "results": results}
    print(json.dumps(out, ensure_ascii=False, indent=2)[:2000])
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(out, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        print("wrote", args.report)
    if args.live and stages == ("Q-PLAN", "Q-EXEC", "Q-REPORT"):
        summary = CAL.summarize_calibration(
            [{"qid": r["qid"], "first_pass": r["first_pass"],
              "failure_class": r.get("failure_class")} for r in results],
            upgrade_already_done=(args.mode == "upgrade"))
        print("CALIBRATION SUMMARY:", json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
