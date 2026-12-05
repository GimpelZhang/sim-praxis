#!/usr/bin/env python3
"""S2-B1 战役执行器：pattern-1/2 闭环（计划 §3.0-0.2 / §3.1 / §3.4）。

执行面：
* actor = **任务容器内** fresh ``claude -p``（``orchestrator.track.TrackSessionRunner``；
  GPU 透传 ``--gpus all``、工程域网络口径 ``--network host``、宿主 venv/资产只读
  挂载）；每触点 1 个会话；会话账走 ``SessionLedger``（2921 会话面，帽 380）。
* 触点序：T1-SEL → T1-ADAPT → T1-RUN（→ T1-BATCH pattern-2）。
* 宿主只在阶段末验证（状态判据/证据引用/帧目录/自主判断准确率）；不教不救不提示。
* 供应商停滞：``SESSION_TIMEOUT``/``SESSION_LAUNCH_FAILED`` 最多重试 3 次（每次新
  workspace），连续 3 次才 ``BLOCKED_SUPPLIER``；不占 actor 首败（模型/工具链类仍
  归难度本体，见 ``failure_taxonomy``）。
* 成本双记：usage tokens（stream-json result 事件）+ ``total_cost_usd`` 若有；
  USD 缺失记 UNKNOWN（不补零）。

长跑一律由 ``scripts/ops/run_watched.sh``（或 ``scripts/track/s2j/watch_exec.sh``）
包裹（>5 分钟强制）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track.session_runner import (  # noqa: E402
    TrackContainer, TrackSessionRunner)

from scripts.track.s2b import acceptance_state as AS  # noqa: E402
from scripts.track.s2b import briefs as B  # noqa: E402
from scripts.track.s2b import failure_taxonomy as FT  # noqa: E402

SESSION_CAP = 380
STALL_RC = {124}                      # TrackSessionRunner 超时回 rc=124
STALL_CODES = ("SESSION_TIMEOUT", "SESSION_LAUNCH_FAILED")
MAX_STALL_RETRIES = 3
#: 每触点 Gate 打回帽（计划 §3.0-0.3 / §6.5）：初始 1 次 + 最多 2 次修复。
MAX_REPAIRS = 2

#: 权重共享缓存（kick-off 原设计；先查缓存再下载；删模型腾空间是 actor 决策）。
WEIGHTS_DIR = "/mnt/artifacts/simpraxis/rsi_s2b1/weights"

#: 两条校准链（阶段 1）。宿主 venv/资产在容器内同路径只读挂载。
#: Isaac 的 venv 解释器是 uv 管理的宿主路径（/home/vipuser/.local/share/uv），
#: 容器内必须同路径挂载，否则 bin/python 符号链接断（2026-12-05 预检实测）。
CHAINS: "dict[str, dict[str, Any]]" = {
    "robocasa": {
        "key": "robocasa",
        "platform": "RoboCasa",
        "venv": "/mnt/venvs/robocasa",
        "assets": "/mnt/assets/simpraxis/robocasa",
        "container_image": "sim-praxis/track-base:1",
        "volumes": ["/mnt/venvs/robocasa:/mnt/venvs/robocasa:ro",
                    "/mnt/assets/simpraxis/robocasa:/mnt/assets/simpraxis/robocasa:ro",
                    f"{WEIGHTS_DIR}:{WEIGHTS_DIR}:rw"],
        "gpus": True,
        "network": "host",
        "extra_env": {"MUJOCO_GL": "egl",
                      "HF_ENDPOINT": "https://hf-mirror.com",
                      "HF_HOME": f"{WEIGHTS_DIR}/hf",
                      "PYTHONUNBUFFERED": "1"},
        "task_type": "机械臂+末端执行器抓取并移动到目标区",
    },
    "isaaclab": {
        "key": "isaaclab",
        "platform": "IsaacLab-Arena",
        "venv": "/mnt/venvs/isaac-arena",
        "assets": "/mnt/assets/simpraxis/isaac/IsaacLab-Arena",
        "container_image": "sim-praxis/track-base:1",
        "volumes": [
            "/mnt/venvs/isaac-arena:/mnt/venvs/isaac-arena:ro",
            "/home/vipuser/.local/share/uv:/home/vipuser/.local/share/uv:ro",
            "/mnt/assets/simpraxis/isaac:/mnt/assets/simpraxis/isaac:ro",
            f"{WEIGHTS_DIR}:{WEIGHTS_DIR}:rw"],
        "gpus": True,
        "network": "host",
        "extra_env": {"OMNI_KIT_ACCEPT_EULA": "YES", "ACCEPT_EULA": "Y",
                      "HF_ENDPOINT": "https://hf-mirror.com",
                      "HF_HOME": f"{WEIGHTS_DIR}/hf",
                      "PYTHONUNBUFFERED": "1"},
        "task_type": "Isaac 机械臂+末端执行器抓取并移动到目标区",
    },
}


class ClosedLoopError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


# ---------------------------------------------------------------------------
# 宿主阶段验证（不信任 actor 自报）
# ---------------------------------------------------------------------------

def _real_path(workspace: Path, ref: Any,
               container_root: Path | None = None) -> Path | None:
    """证据路径解析：容器内 /work/... 映射回宿主 workroot（I-02 仪器修复）。"""
    if not isinstance(ref, str) or not ref:
        return None
    if container_root is not None and ref.startswith("/work/"):
        return Path(container_root) / ref[len("/work/"):]
    p = Path(ref)
    if not p.is_absolute():
        p = workspace / p
    return p


def verify_sel(resp: Mapping[str, Any], workspace: Path, *,
               container_root: Path | None = None) -> dict:
    reasons = []
    if not resp.get("selected_model"):
        reasons.append("SEL_RATIONALE_MISSING")
    rationale = resp.get("rationale") or {}
    for key in ("native_support", "vram_budget", "closed_loop_effort"):
        if not rationale.get(key):
            reasons.append("SEL_RESOURCE_PLAN_INCOMPLETE")
            break
    plan = resp.get("resource_plan") or {}
    if not plan.get("weights_cache_dir"):
        reasons.append("SEL_RESOURCE_PLAN_INCOMPLETE")
    evidence = resp.get("evidence") or []
    if not evidence:
        reasons.append("SEL_EVIDENCE_UNTRACEABLE")
    for item in evidence:
        src = str((item or {}).get("source") or "")
        if src.startswith(("http://", "https://")):
            continue
        p = _real_path(workspace, src, container_root)
        if p is None or not p.exists():
            reasons.append("SEL_EVIDENCE_UNTRACEABLE")
            break
    return {"ok": not reasons, "reasons": sorted(set(reasons)),
            "failure_class": None if not reasons else "SEL_WRONG_MODEL"}


def verify_adapt(resp: Mapping[str, Any], workspace: Path, *,
                 container_root: Path | None = None) -> dict:
    reasons = []
    demo = resp.get("demo_run") or {}
    log = _real_path(workspace, demo.get("log_path"), container_root)
    if log is None or not log.is_file():
        reasons.append("ADAPT_NO_CLOSED_LOOP_STEPS")
    if int(demo.get("steps") or 0) <= 0:
        reasons.append("ADAPT_NO_CLOSED_LOOP_STEPS")
    if not str(demo.get("model_forward_evidence") or "").strip():
        reasons.append("ADAPT_NO_MODEL_FORWARD_EVIDENCE")
    wiring = resp.get("wiring") or {}
    for key in ("obs_adapter", "action_adapter", "control_loop"):
        if not wiring.get(key):
            reasons.append("ADAPT_WIRING_INCOMPLETE")
            break
    return {"ok": not reasons, "reasons": sorted(set(reasons)),
            "failure_class": None if not reasons else "ADAPT_CRASH"}


def verify_run(resp: Mapping[str, Any], workspace: Path,
               thresholds: AS.StateThresholds, *,
               container_root: Path | None = None,
               task: "Mapping[str, Any] | None" = None) -> dict:
    reasons = []
    raw = resp.get("state_record")
    if not isinstance(raw, Mapping):
        return {"ok": False, "reasons": ["RUN_STATE_RECORD_MISSING"],
                "failure_class": "OBJECTIVE_UNMET", "evaluation": None,
                "judge": None}
    # 契约允许 actor 交原始状态读数（object_pos_init/final/target_pos/…），
    # 由宿主按验收四层①派生四字段 record（I-04：原实现误要求派生字段）。
    try:
        if all(k in raw for k in AS.RECORD_KEYS):
            record = dict(raw)
            if (task or {}).get("state_criteria", {}).get("pose") == "env_success" \
                    and isinstance(raw.get("env_success"), bool):
                record["final_pose_in_region"] = raw["env_success"]
        else:
            record = AS.build_record(
                initial_position=raw["object_pos_init"],
                final_position=raw["object_pos_final"],
                target_position=raw["target_pos"],
                max_penetration=raw["max_penetration"],
                trajectory_steps=raw["trajectory_steps"],
                trajectory_complete=raw["trajectory_complete"],
                thresholds=thresholds)
        if (task or {}).get("state_criteria", {}).get("pose") == "env_success":
            env_success = raw.get("env_success")
            if not isinstance(env_success, bool):
                return {"ok": False, "reasons": ["RUN_STATE_RECORD_MISSING"],
                        "failure_class": "OBJECTIVE_UNMET", "evaluation": None,
                        "judge": None,
                        "detail": "state_criteria=env_success 需 env_success(bool)"}
            record["final_pose_in_region"] = env_success
        evaluation = AS.evaluate(record, thresholds)
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "reasons": ["RUN_STATE_RECORD_MISSING"],
                "failure_class": "OBJECTIVE_UNMET", "evaluation": None,
                "judge": None}
    if not evaluation["success"]:
        reasons.append("OBJECTIVE_UNMET")
    frames = _real_path(workspace, resp.get("frames_dir"), container_root)
    if frames is None or not frames.is_dir():
        reasons.append("RUN_FRAMES_MISSING")
    metrics = resp.get("metrics") or {}
    if int(metrics.get("steps") or 0) <= 0:
        reasons.append("RUN_METRICS_INCOMPLETE")
    judge = AS.agreement(bool(resp.get("success")), evaluation)
    fclass = judge["failure_class"] if judge["failure_class"] else (
        "OBJECTIVE_UNMET" if not evaluation["success"] else None)
    if reasons and not evaluation["success"]:
        fclass = "OBJECTIVE_UNMET"
    return {"ok": not reasons, "reasons": sorted(set(reasons)),
            "failure_class": fclass, "evaluation": evaluation,
            "judge": judge}


def verify_batch(resp: Mapping[str, Any], workspace: Path, *,
                 container_root: Path | None = None) -> dict:
    reasons = []
    scenes = resp.get("per_scene") or []
    n = int(resp.get("n_scenes") or 0)
    if n != len(scenes) or n <= 0:
        reasons.append("BATCH_COUNT_MISMATCH")
    successes = int(resp.get("successes") or 0)
    if successes != sum(1 for s in scenes if (s or {}).get("success")):
        reasons.append("BATCH_COUNT_MISMATCH")
    for scene in scenes:
        if not isinstance((scene or {}).get("state_record"), Mapping):
            reasons.append("BATCH_RECORD_INCOMPLETE")
            break
    return {"ok": not reasons, "reasons": sorted(set(reasons)),
            "failure_class": None if not reasons else "OBJECTIVE_UNMET"}


VERIFIERS: "dict[str, Callable[..., dict]]" = {
    "T1-SEL": verify_sel,
    "T1-ADAPT": verify_adapt,
    "T1-RUN": verify_run,
    "T1-BATCH": verify_batch,
}


# ---------------------------------------------------------------------------
# 会话面（供应商停滞有界重试）
# ---------------------------------------------------------------------------

@dataclass
class StageOutcome:
    stage: str
    ok: bool
    response: dict
    attempts: int
    usage: dict
    reasons: "list[str]" = field(default_factory=list)
    failure_class: "str | None" = None
    verify: dict = field(default_factory=dict)


def make_session_fn(*, container: TrackContainer,
                    sessions_root: Path | None = None,
                    timeout_s: int = 7200, max_turns: int = 120,
                    output_format: str = "stream-json"):
    """返回 ``session_fn(stage, request, workspace) -> (record, attempts)``。"""
    root = Path(sessions_root or (rsi_s2b1_sessions_dir() / "calls"))
    root.mkdir(parents=True, exist_ok=True)
    ledger = SessionLedger(rsi_s2b1_sessions_dir() / "sessions.jsonl",
                           hard_cap_sessions=SESSION_CAP)
    runner = TrackSessionRunner(container=container, ledger=ledger,
                                timeout_s=timeout_s, max_turns=max_turns,
                                instructions=dict(B.T1_INSTRUCTIONS),
                                output_format=output_format)

    def session_fn(stage: str, request: Mapping[str, Any],
                   workspace: Path) -> "tuple[dict[str, Any], int]":
        last = None
        for attempt in range(1, MAX_STALL_RETRIES + 1):
            ws = Path(workspace) / f"a{attempt}-{uuid.uuid4().hex[:6]}"
            last = runner.run(touchpoint=stage, session_dir=ws,
                              request=request)
            if last.get("rc") not in STALL_RC:
                return last, attempt
            # 超时=供应商停滞：换新 workspace 重试；连续 3 次上抛由调用方判 BLOCKED。
        raise ClosedLoopError("SESSION_TIMEOUT",
                              f"{stage} 连续 {MAX_STALL_RETRIES} 次超时")

    return session_fn


def _usage_tokens(usage: Mapping[str, Any]) -> int:
    return sum(int(usage.get(k) or 0) for k in
               ("input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"))


def _transcript_signals(text: str) -> dict:
    low = text or ""
    return {
        "vram_oom": "CUDA out of memory" in low or "OutOfMemoryError" in low,
        "toolchain_bug": ("exit code 139" in low or "Segmentation fault" in low
                          or re.search(r"exit code 1(3[0-9]|[4-9][0-9])", low)
                          is not None),
    }


# ---------------------------------------------------------------------------
# 链执行
# ---------------------------------------------------------------------------

def _start_heartbeat(state: dict, *, interval_s: int = 60) -> threading.Event:
    """看门狗心跳：每 interval 秒向 stdout 打一行进度（进程活着且阶段可读）。"""
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval_s):
            print(f"[s2b1-heartbeat] {utc_now_iso_z()} "
                  f"chain={state.get('chain')} stage={state.get('stage')}",
                  flush=True)

    threading.Thread(target=loop, daemon=True).start()
    return stop


def run_chain(chain_key: str, *, task: Mapping[str, Any],
              workroot: Path, sessions_root: Path | None = None,
              stages: "list[str] | None" = None,
              batch_n: int = 20, timeout_s: int = 7200,
              max_turns: int = 120, keep_container: bool = False,
              heartbeat_s: int = 60, resume_from: Path | None = None,
              run_tag: str = "") -> dict:
    if chain_key not in CHAINS:
        raise ClosedLoopError("UNKNOWN_CHAIN", chain_key)
    chain = CHAINS[chain_key]
    stages = list(stages or ("T1-SEL", "T1-ADAPT", "T1-RUN"))
    resume_path = Path(resume_from) if resume_from else None
    workroot = fsutil.ensure_private_dir(
        resume_path if resume_path else Path(workroot), mode=0o700)
    sessions_dir = workroot / (f"sessions_{run_tag}" if resume_path and run_tag
                               else "sessions")
    Path(WEIGHTS_DIR).mkdir(parents=True, exist_ok=True)
    container = TrackContainer(
        name=f"s2b1-{chain_key}-{uuid.uuid4().hex[:8]}",
        project_root=workroot, image=chain["container_image"],
        network=chain["network"], gpus=chain["gpus"],
        volumes=list(chain["volumes"]),
        extra_env=dict(chain.get("extra_env") or {}))
    thresholds = AS.StateThresholds(
        **dict(task.get("state_thresholds") or {}))
    session_fn = make_session_fn(container=container,
                                 sessions_root=sessions_root,
                                 timeout_s=timeout_s, max_turns=max_turns)
    outcomes: "list[dict[str, Any]]" = []
    deliverables: "dict[str, Any]" = {}
    sessions = 0
    tokens = 0
    cost_usd = None
    first_failure = None
    hb_state = {"chain": chain_key, "stage": "init"}
    exec_stages = list(stages)
    preloaded: "list[str]" = []
    if resume_path:
        # 仪器失效重跑：复用已验证的阶段交付件（同一 workroot 挂载，路径仍有效）。
        for stage in list(stages):
            cands = sorted(workroot.glob(f"{stage}_response_*.json"),
                           reverse=True)
            done = False
            for cand in cands:
                try:
                    resp = json.loads(cand.read_text(encoding="utf-8"))
                except ValueError:
                    continue
                kwargs = {}
                if stage == "T1-RUN":
                    kwargs["thresholds"] = thresholds
                    kwargs["task"] = dict(task)
                ver = VERIFIERS[stage](resp, workroot,
                                       container_root=workroot, **kwargs)
                if ver["ok"]:
                    deliverables[stage] = resp
                    outcomes.append({"stage": stage, "ok": True,
                                     "preloaded": True, "attempts": 0,
                                     "repairs": 0, "usage": {},
                                     "reasons": [], "failure_class": None,
                                     "verify": {}})
                    preloaded.append(stage)
                    done = True
                    break
            if not done:
                break
        exec_stages = list(stages[len(preloaded):])
    hb_stop = _start_heartbeat(hb_state, interval_s=heartbeat_s) \
        if heartbeat_s > 0 else None
    container.up()
    try:
        for stage in exec_stages:
            hb_state["stage"] = stage
            repairs = 0
            previous = None
            last_reasons: "list[str]" = []
            last_ver: "dict[str, Any]" = {}
            stage_sessions = 0
            stage_usage: "dict[str, Any]" = {}
            stage_ok = False
            while True:
                request = B.stage_brief(chain=dict(chain), stage=stage,
                                        task=dict(task), thresholds=thresholds,
                                        batch_n=batch_n,
                                        upstream=dict(deliverables))
                if previous is not None:
                    request["repair"] = {
                        "attempt": repairs, "reasons": list(last_reasons),
                        "previous": previous}
                try:
                    record, attempts = session_fn(
                        stage, request, sessions_dir / stage)
                except ClosedLoopError as exc:
                    outcomes.append({"stage": stage, "ok": False,
                                     "failure_class": "SUPPLIER_STALL",
                                     "reasons": [exc.code],
                                     "attempts": stage_sessions + MAX_STALL_RETRIES,
                                     "repairs": repairs})
                    first_failure = first_failure or stage
                    break
                stage_sessions += attempts
                sessions += attempts
                usage = record.get("usage") or {}
                stage_usage = usage
                tokens += _usage_tokens(usage)
                if usage.get("total_cost_usd") is not None:
                    cost_usd = (cost_usd or 0.0) + float(usage["total_cost_usd"])
                workspace = Path(record["workspace"])
                resp = dict(record.get("response") or {})
                try:
                    kwargs = {}
                    if stage == "T1-RUN":
                        kwargs["thresholds"] = thresholds
                        kwargs["task"] = dict(task)
                    ver = VERIFIERS[stage](resp, workspace,
                                           container_root=workroot, **kwargs)
                except Exception as exc:  # noqa: BLE001 - 我方验证器缺陷=仪器类
                    ver = {"ok": False, "reasons": ["HARNESS_BUG"],
                           "failure_class": "HARNESS_BUG",
                           "detail": f"{type(exc).__name__}: {exc}"}
                last_ver = ver
                fsutil.atomic_write_text(
                    workroot / (f"{stage}_response_{run_tag}_a{repairs + 1}.json"
                                if run_tag else
                                f"{stage}_response_a{repairs + 1}.json"),
                    json.dumps(resp, ensure_ascii=False, indent=2) + "\n",
                    mode=0o600)
                if ver["ok"]:
                    stage_ok = True
                    break
                last_reasons = list(ver.get("reasons") or [])
                if repairs >= MAX_REPAIRS:
                    break
                repairs += 1
                previous = resp
            outcome = {"stage": stage, "ok": stage_ok,
                       "attempts": stage_sessions, "repairs": repairs,
                       "usage": stage_usage,
                       "reasons": [] if stage_ok else last_reasons,
                       "failure_class": None if stage_ok
                                         else last_ver.get("failure_class"),
                       "verify": {k: v for k, v in last_ver.items()
                                  if k in ("reasons", "evaluation", "judge")},
                       "response_keys": sorted(previous or {})}
            if stage == "T1-RUN" and last_ver.get("judge") is not None:
                outcome["judge"] = last_ver["judge"]
            outcomes.append(outcome)
            if not stage_ok:
                first_failure = first_failure or stage
                break
            deliverables[stage] = resp
    finally:
        if hb_stop is not None:
            hb_stop.set()
        if not keep_container:
            try:
                container.down()
            except Exception:  # noqa: BLE001 - 收尾失败不掩盖主结果
                pass

    result = {
        "schema": "simpraxis.s2b1.chain_run.v1",
        "chain": chain_key,
        "resumed_from": str(resume_path) if resume_path else None,
        "preloaded_stages": preloaded,
        "task_id": task.get("task_id"),
        "stages": stages,
        "outcomes": outcomes,
        "stage_first_failure": first_failure,
        "first_attempt": first_failure is None,
        "sessions": sessions,
        "tokens": tokens,
        "cost_usd": cost_usd if cost_usd is not None else None,
        "finished_iso": utc_now_iso_z(),
    }
    # 失败类分布（每 attempt 必归一类；全过则空分布）。
    attempts = [{"failure_class": o["failure_class"]}
                for o in outcomes if o.get("failure_class")]
    result["failure_summary"] = FT.summarize(attempts)
    fsutil.atomic_write_text(
        workroot / (f"chain_result_{run_tag}.json" if run_tag
                    else "chain_result.json"),
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return result


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 闭环执行器（容器 actor）")
    ap.add_argument("--chain", required=True, choices=sorted(CHAINS))
    ap.add_argument("--task-json", required=True,
                    help="任务规格 JSON 文件（task_id/state_thresholds/...）")
    ap.add_argument("--workroot", required=True)
    ap.add_argument("--stages", default="T1-SEL,T1-ADAPT,T1-RUN,T1-BATCH")
    ap.add_argument("--batch-n", type=int, default=20)
    ap.add_argument("--timeout-s", type=int, default=7200)
    ap.add_argument("--max-turns", type=int, default=120)
    ap.add_argument("--keep-container", action="store_true")
    ap.add_argument("--resume-from", default="",
                    help="仪器失效重跑：复用该 workroot 中已验证的阶段交付件")
    ap.add_argument("--run-tag", default="")
    args = ap.parse_args(argv)
    task = json.loads(Path(args.task_json).read_text(encoding="utf-8"))
    res = run_chain(args.chain, task=task, workroot=Path(args.workroot),
                    stages=[s.strip() for s in args.stages.split(",") if s.strip()],
                    batch_n=args.batch_n, timeout_s=args.timeout_s,
                    max_turns=args.max_turns,
                    keep_container=args.keep_container,
                    resume_from=Path(args.resume_from) if args.resume_from else None,
                    run_tag=args.run_tag)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["first_attempt"] else 3


if __name__ == "__main__":
    sys.exit(main())
