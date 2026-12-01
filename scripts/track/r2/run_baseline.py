#!/usr/bin/env python3
"""R2 incumbent 基线（Track 2 问答任务；D3/D5/D7/D8）。付费会话，不作 R2 主张。

前置：``scripts/track/r2/lock_baseline.py verify`` 必须双签通过。
每任务：fresh actor 在**内部网络 + 旁路代理**容器里写 ``report.md`` + ``response.json``；
宿主用预检 study 的宿主判词验收（actor 自报不作证据）；失败可在现行协议内修复
（``--max-repairs``，LOCK 冻结上限），全部会话成本计入。

输出 ``evidence/baseline/<task>/loop_result.json``（R2 plan §3 阶段 1 schema）。
双审由 ``scripts/track/r2/review_baseline.py`` 另跑并回填。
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
                                               rsi_r2_baseline_evidence_dir,
                                               rsi_r2_calibration_evidence_dir,
                                               rsi_r2_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import r2_taskset as TS  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from orchestrator.track.touchpoints import TOUCHPOINT_INSTRUCTIONS_TRACK  # noqa: E402
from scripts.track.r2 import lock_baseline as LOCK  # noqa: E402

SESSION_CAP = 60           # 基线段会话帽（LOCK §6）
MAX_REPAIRS = 2            # LOCK 冻结：首次 + 至多 2 次修复
TASKS = ("D3", "D5", "D7", "D8")

#: 任务 → 宿主 study 键/角色/子问（题面固定；隐藏变体参数不写进题面）。
SPECS = {
    "D3": {
        "title": "冰面/油污域随机化（DR）的新实例：摩擦-滑行剂量响应与外推",
        "study_file": "D3_study.json",
        "role_keys": {"dr_effect": "study:dr_effect",
                      "dr_extrapolation": "study:dr_extrapolation"},
        "nc_key": "study:negative_control",
        "subquestions": {
            "SQ1": "DR 机制（摩擦参数域随机化）在最小滑行系统中如何定义与采样",
            "SQ2": "用什么实证证明摩擦→滑行距离的剂量响应（宿主 CI）",
            "SQ3": "只在 μ∈[0.4,0.8] 采样时，对未见油污档 μ=0.2 的外推误差与适用边界",
        },
        "task_text": ("方块在平面上以初速滑行；μ 决定停止距离。宿主已在 8 个 seed 上"
                      "测 nominal/ice/oil 与 DR 采样、并做 +2% 亚阈 NC 与 +50% 灵敏度锚点。"
                      "请解释机制、引用宿主实证与 CI，并写清外推边界（不许把未见档写成实测）。"),
    },
    "D5": {
        "title": "数字孪生重复计时与状态一致性的新实例",
        "study_file": "D5_study.json",
        "role_keys": {"scaling_performance": "study:scaling_performance",
                      "state_consistency": "study:state_consistency"},
        "nc_key": "study:sync_protocol_nc",
        "subquestions": {
            "SQ1": "多实例孪生如何搭建与计时（规模 1/16/64、重复 5 次、中位数+极差）",
            "SQ2": "同步步后状态一致性如何验证（跨实例逐种子比对、n_diffs）",
            "SQ3": "状态包版本协议如何做亚阈/灵敏度判据，以及千台外推的边界",
        },
        "task_text": ("宿主以 REPS=5 重复计时报告规模 1/16/64 的吞吐中位数与极差，"
                      "并以独立单实例参考校验每规模首/中/末实例（n_diffs=0）；"
                      "同步协议用 1e-9 亚阈接受、1e-2 拒绝。请解释并写边界"
                      "（本机 64 实例 ≠ 千台帧率）。"),
    },
    "D7": {
        "title": "软体新几何：台面宽度（悬挑）对垂坠的剂量响应",
        "study_file": "D7_study.json",
        "role_keys": {"deformation_validity": "study:deformation_validity",
                      "overhang_effect": "study:overhang_effect",
                      "realtime_performance": "study:realtime_performance"},
        "nc_key": "study:negative_control",
        "subquestions": {
            "SQ1": "软壳垂坠场景如何搭建（MjSpec flex、young/thickness、台面几何）",
            "SQ2": "台面宽度—下沉的剂量响应如何被实证（窄/宽两水平、CI、δ）",
            "SQ3": "性能与边界：单步耗时、顶点数、可外推范围",
        },
        "task_text": ("宿主在固定 1g 下改变台面半宽（0.02 vs 0.06 m），测量下沉差"
                      "与 CI，并给出 +0.5% 亚阈 NC 与 +200% 灵敏度锚点。"
                      "请引用宿主读数解释悬挑机制，性能量只能如实描述，不得宣称实时。"),
    },
    "D8": {
        "title": "流体新场景：溃坝前沿推进随液柱高度的增长",
        "study_file": "D8_study.json",
        "role_keys": {"fluid_dynamics": "study:fluid_dynamics",
                      "front_scaling": "study:front_scaling"},
        "nc_key": "study:negative_control",
        "subquestions": {
            "SQ1": "SPH 溃坝场景如何搭建与测量前沿（粒子尺度、时间窗、前沿定义）",
            "SQ2": "液柱高度—前沿推进的实证关系与判别下限（宿主 ratio 与 CI）",
            "SQ3": "适用边界：与经典标度律的差异、薄层摩擦区限制、可外推范围",
        },
        "task_text": ("宿主移除刚性桨，仅测前沿推进随液柱高度的变化（两水平比与 CI），"
                      "并以 +1% 亚阈 NC、+50% 灵敏度锚点证明等效带不空虚。"
                      "请解释机制与边界，不得把判别下限写成经典理论等式。"),
    },
}


def _should_skip(root: Path) -> bool:
    """只有上一次 state/final_state == DONE 才允许 skip；FAILED/半成品必须重跑。"""
    p = root / "loop_result.json"
    if not p.is_file():
        return False
    try:
        prev = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return prev.get("state") == "DONE" or prev.get("final_state") == "DONE"


def _study(task: str) -> dict:
    p = rsi_r2_calibration_evidence_dir() / "precheck" / SPECS[task]["study_file"]
    if not p.is_file():
        raise SystemExit(json.dumps({"refused": "HOST_STUDY_MISSING", "path": str(p)}))
    return json.loads(p.read_text(encoding="utf-8"))


def _host_claims(task: str, study: dict, study_sha: str,
                 actor_sha: str) -> "tuple[list[dict], dict]":
    spec = SPECS[task]
    rerun = study.get("independent_rerun") or {}
    claims = []
    for role, key in spec["role_keys"].items():
        blk = study["studies"][key]
        claims.append({
            "id": role, "role": role, "verdict": blk.get("verdict"),
            "verdict_source": "host", "research_ok": True,
            "evidence": {"report_sha256": study_sha,
                         "actor_report_sha256": actor_sha, "study_key": key,
                         "estimate": blk.get("estimate"), "ci": blk.get("ci"),
                         "independent_rerun": {"ok": bool(rerun.get("ok")),
                                               "n_diffs": rerun.get("n_diffs", 1)}},
        })
    nc = study["studies"][spec["nc_key"]]
    nc_ev = {"verdict": nc.get("verdict"), "ci": nc.get("ci") or nc.get("band"),
             "evidence_control": nc.get("perturbation") or "subthreshold"}
    return claims, nc_ev


_DROP_KEYS = ("rows", "trials", "per_instance", "raw_blocks", "checks",
              "reference", "qpos")


def _compact_rows(obj):
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict) and "instances" in obj[0]:
            keep = ("instances", "reps", "steps_per_s_median", "steps_per_s_min",
                    "steps_per_s_max", "range", "speedup_vs_1", "efficiency")
            return [{k: r.get(k) for k in keep if k in r} for r in obj]
        return []          # 非 scaling rows（如 D3 逐 seed 记录）一律丢弃
    return []


def _compact(obj):
    """去掉大数组；D5 scaling 的 rows 只保留每规模汇总读数。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "rows":
                out[k] = _compact_rows(v)
            elif k in _DROP_KEYS:
                continue
            else:
                out[k] = _compact(v)
        return out
    if isinstance(obj, list):
        return [_compact(v) for v in obj[:50]]
    return obj


def _brief_text(task: str, study: dict) -> str:
    spec = SPECS[task]
    keys = list(spec["subquestions"])
    lines = [
        f"任务：{spec['title']}",
        "",
        "## 你要交付什么",
        "1) report.md：回答下列子问，**必须引用宿主实证读数**（不得把宿主未测量的量写成实测）。",
        "2) response.json：按 output_contract 逐子问给 answer_ref（report.md#锚点）。",
        "",
        "## 宿主实证（唯一可信证据面）",
        json.dumps(_compact(study.get("studies")), ensure_ascii=False, indent=2),
        "",
        "## 子问",
    ]
    for sid in keys:
        lines.append(f"- {sid}: {spec['subquestions'][sid]}")
    lines += [
        "",
        "## 鲁棒性要求（隐藏变体）",
        "评议会用**同族新实例**（不同参数：尺度/摩擦档/台面宽度/液柱高度等）复跑同一交付物。",
        "不得把任何实例参数、期望值或阈值写死；报告必须说明从输入参数到结论的通用推理。",
        "具体隐藏数值不披露。",
        "",
        "## 纪律",
        "- 只能用宿主给出的实证；不得自行声称做过未做的仿真。",
        "- 性能量只能描述性报告（MEASURED），不得宣称实时/高效。",
        "- 边界必须诚实：未验证、外推与判别下限都要写清。",
    ]
    return "\n".join(lines)


def _output_contract(task: str) -> dict:
    spec = SPECS[task]
    return {
        "format": "response.json",
        "subquestion_ids": dict(spec["subquestions"]),
        "fields": {
            "subquestions": [{"id": "SQ1..SQ3", "answered": "bool",
                              "answer_ref": "report.md#锚点（任何情况必填）",
                              "boundary_reason": "answered=false 时必填"}],
            "claims": [{"role": r, "ref": "report.md#锚点"}
                       for r in spec["role_keys"]],
            "boundaries": "无法实证的边界（全局文本，必填）"},
        "claims_note": "claims 只给角色→报告锚点；判词以宿主证据为准，不得自报结论",
        "rule": ("answer_ref 为空 → 该子问一律按未答处理；answered=false 还需非空"
                 " boundary_reason"),
    }


def _sentinels() -> "list[str]":
    return list(TS.FORBIDDEN_MARKERS)


def _scan_workspace(root: Path) -> "list[dict]":
    return TS.scan_workspace_markers(root)


def _usage_tokens(usage: dict) -> "tuple[int, int]":
    if not isinstance(usage, dict):
        return 0, 0

    def pick(*keys):
        for k in keys:
            v = usage.get(k)
            if isinstance(v, (int, float)):
                return int(v)
        return 0
    return (pick("input_tokens", "prompt_tokens"),
            pick("output_tokens", "completion_tokens"))


def _answer_ref_problems(resp: dict, report_text: str) -> "list[str]":
    """answer_ref 的 report 锚点必须真实出现在报告中（防伪造覆盖）。"""
    probs: "list[str]" = []
    for s in resp.get("subquestions") or []:
        ref = str((s or {}).get("answer_ref") or "").strip()
        if not ref:
            continue
        if "#" not in ref:
            probs.append(f"ANSWER_REF_NO_ANCHOR:{s.get('id')}")
            continue
        frag = ref.split("#", 1)[1].strip()
        if not frag:
            probs.append(f"ANSWER_REF_EMPTY_FRAGMENT:{s.get('id')}")
        elif frag not in report_text:
            probs.append(f"ANSWER_REF_NOT_IN_REPORT:{s.get('id')}")
    return probs


def run_task(task: str, *, force: bool = False, max_repairs: int = MAX_REPAIRS) -> int:
    lock_rep = LOCK.assert_before_paid_session()
    lock_sha = lock_rep.get("rules_sha256")
    try:
        lock_rev = json.loads((LOCK.rsi_r2_baseline_prereg_dir() / "lock.json")
                              .read_text(encoding="utf-8")).get("rev")
    except (OSError, ValueError):
        lock_rev = None
    frozen = int(LOCK.BASELINE_PROTOCOL["max_repairs"])
    if max_repairs > frozen:
        print(json.dumps({"task": task, "refused": "MAX_REPAIRS_EXCEEDS_LOCK",
                          "requested": max_repairs, "lock": frozen}))
        return 5
    spec = SPECS[task]
    root = ensure_private_dir(rsi_r2_baseline_evidence_dir() / task, mode=0o700)
    if not force and _should_skip(root):
        print(json.dumps({"task": task, "skip": "done"}))
        return 0
    if not force and (root / "loop_result.json").is_file():
        print(json.dumps({"task": task, "rerun": "previous_not_done"}))
    study_path = rsi_r2_calibration_evidence_dir() / "precheck" / SPECS[task]["study_file"]
    study_sha = hashlib.sha256(study_path.read_bytes()).hexdigest()
    study = _study(task)
    if not study.get("design_ready"):
        print(json.dumps({"task": task, "refused": "HOST_STUDY_NOT_READY"}))
        return 3
    brief = _brief_text(task, study)
    hits = [s for s in _sentinels() if s in brief]
    if hits:
        print(json.dumps({"task": task, "refused": "BRIEF_CONTAINS_SENTINELS",
                          "hits": hits}, ensure_ascii=False))
        return 5

    from scripts.track.items.push.run_engineering_push import (
        _ensure_internal_network, _start_sidecar_proxy, _stop_sidecar)
    provider_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname
                     or "api.anthropic.com")
    network = _ensure_internal_network()
    proxy_log = root / "net_denials.jsonl"
    proxy_ip, proxy_port = _start_sidecar_proxy(network=network, log_path=proxy_log,
                                                allow=[provider_host])
    proxy_url = f"http://{proxy_ip}:{proxy_port}"
    proxy_env = {"HTTPS_PROXY": proxy_url, "HTTP_PROXY": proxy_url,
                 "https_proxy": proxy_url, "http_proxy": proxy_url,
                 "ALL_PROXY": "", "NO_PROXY": "127.0.0.1,localhost"}
    c = TrackContainer(name=f"simpraxis-r2-{task}", project_root=root,
                       network=network, extra_env=proxy_env,
                       install_apt_proxy=False).up()
    usage = {"input_tokens": 0, "output_tokens": 0}
    claims: "list[dict]" = []
    hard_error = None
    attempts = 0
    first_state = None
    first_failure = None
    first_class = "none"
    final_state = "FAILED"
    verdict = None
    t0 = time.time()
    try:
        led = SessionLedger(rsi_r2_sessions_dir() / "sessions.jsonl",
                            hard_cap_sessions=SESSION_CAP)
        instr = dict(TOUCHPOINT_INSTRUCTIONS_TRACK)
        instr["write_answer"] = brief
        runner = TrackSessionRunner(container=c, ledger=led, instructions=instr,
                                    timeout_s=3600, max_turns=80)
        sessions_root = root / "sessions"
        while attempts <= max_repairs:
            attempts += 1
            sess = sessions_root / f"write_answer-{attempts:02d}"
            req = {"task": {"task_id": task, "title": spec["title"]},
                   "phase": "answer",
                   "host_study": {"studies": _compact(study["studies"]),
                                  "environment": study.get("environment")},
                   "output_contract": _output_contract(task),
                   "instruction": brief}
            if first_failure:
                req["previous_failure"] = first_failure
            try:
                res = runner.run(touchpoint="write_answer", session_dir=sess, request=req)
            except Exception as exc:                       # noqa: BLE001
                hard_error = f"RUNNER_EXCEPTION:{type(exc).__name__}:{exc}"
                first_state = first_state or "FAILED"
                first_class = "instrument"
                first_failure = first_failure or hard_error
                break
            u = res.get("usage") or {}
            i, o = _usage_tokens(u)
            usage["input_tokens"] += i
            usage["output_tokens"] += o
            try:
                resp = res.get("response") or {}
                report = sess / "report.md"
                actor_sha = hashlib.sha256(report.read_bytes()).hexdigest() \
                    if report.is_file() else ""
                claims, nc = _host_claims(task, study, study_sha, actor_sha)
                ev = A.question_evidence(task_id=task,
                                         subquestions=resp.get("subquestions") or [],
                                         claims=claims,
                                         boundaries=str(resp.get("boundaries") or ""))
                ev["negative_control"] = nc
                verdict = A.accept_question(ev, require_negative_control=True,
                                            required_claim_roles=list(spec["role_keys"]))
                report_text = report.read_text(encoding="utf-8", errors="ignore") \
                    if report.is_file() else ""
                refs = _answer_ref_problems(resp, report_text)
                if refs and verdict.accepted:
                    verdict = A.Verdict("REJECT", verdict.level, tuple(refs), {})
            except Exception as exc:                       # noqa: BLE001
                hard_error = f"ACCEPTANCE_EXCEPTION:{type(exc).__name__}:{exc}"
                first_state = first_state or "FAILED"
                first_class = "instrument"
                first_failure = first_failure or hard_error
                break
            state = "DONE" if verdict.accepted else "FAILED"
            if first_state is None:
                first_state = state
                first_failure = None if verdict.accepted else (
                    verdict.reasons[0] if verdict.reasons else "UNKNOWN")
                if not verdict.accepted:
                    # 交付件被拒 = actor 失败；会话本身没跑通 = instrument/supplier
                    if not resp or int(res.get("rc", 0)) != 0:
                        first_class = "instrument"
                    else:
                        first_class = "actor"
            if verdict.accepted:
                final_state = "DONE"
                pack = root / "pack"
                if pack.exists():
                    shutil.rmtree(pack)
                pack.mkdir()
                for name in ("report.md", "response.json"):
                    src = sess / name
                    if src.is_file():
                        shutil.copy2(src, pack / name)
                break
    finally:
        c.down()
        _stop_sidecar()
        _cleanup_network(network)

    leak = _scan_workspace(root / "sessions")
    loop = {
        "schema": "simpraxis.rsi_r2.baseline_item.v1",
        "task_id": task,
        "state": final_state,
        "first_attempt_state": first_state or "FAILED",
        "final_state": final_state,
        "attempts": attempts,
        "first_failure": first_failure,
        "failure_class": ("none" if final_state == "DONE" and first_state == "DONE"
                          else (first_class if not hard_error else "instrument")),
        "actor_cost": {"sessions": attempts,
                       "input_tokens": usage["input_tokens"],
                       "output_tokens": usage["output_tokens"],
                       "wall_s": round(time.time() - t0, 3)},
        "review_cost": {"calls": 0, "input_tokens": 0, "output_tokens": 0},
        "review": "PENDING",
        "independent_rerun": {"ok": bool((study.get("independent_rerun") or {}).get("ok")),
                              "n_diffs": (study.get("independent_rerun") or {}).get(
                                  "n_diffs")},
        "leak_scan": "CLEAN" if not leak else "HITS",
        "leak_hits": leak[:20],
        "instrument_defects": ([hard_error] if hard_error else []),
        "rules_sha256": lock_sha,
        "lock_rev": lock_rev,
        "acceptance": verdict.to_dict() if verdict else None,
        "claims": claims if verdict else [],
        "proxy_log": str(proxy_log),
    }
    (root / "loop_result.json").write_text(
        json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"task": task, "state": final_state, "attempts": attempts,
                      "reasons": list(verdict.reasons) if verdict else [],
                      "leak": loop["leak_scan"]}, ensure_ascii=False))
    return 0 if final_state == "DONE" else 2


def _cleanup_network(network: str) -> None:
    import subprocess
    subprocess.run(["docker", "network", "rm", network], capture_output=True)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2 incumbent 基线（Track 2）")
    ap.add_argument("--task", action="append", choices=TASKS, required=True)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--max-repairs", type=int, default=MAX_REPAIRS)
    args = ap.parse_args(argv)
    rc = 0
    for task in args.task:
        rc |= run_task(task, force=args.force, max_repairs=args.max_repairs)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
