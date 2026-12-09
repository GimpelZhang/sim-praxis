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
import os  # noqa: E402
import shlex  # noqa: E402
import subprocess  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track.session_runner import (  # noqa: E402
    TrackContainer, TrackSessionError, TrackSessionRunner, _brief)

from scripts.track.s2b import acceptance_state as AS  # noqa: E402
from scripts.track.s2b import briefs as B  # noqa: E402
from scripts.track.s2b import failure_taxonomy as FT  # noqa: E402
from scripts.track.s2b import stage_projection_audit as AUDIT  # noqa: E402

SESSION_CAP = 380
STALL_RC = {124}                      # TrackSessionRunner 超时回 rc=124
STALL_CODES = ("SESSION_TIMEOUT", "SESSION_LAUNCH_FAILED")
QUOTA_CODE = "SUPPLIER_QUOTA"
WALL_CODE = "WALL_CLOCK_EXCEEDED"


def _is_quota_error(text: str) -> bool:
    """供应商限额（429/usage limit）——与瞬时停滞不同：不重试，干净中止。"""
    low = (text or "").lower()
    return ("usage limit reached" in low
            or ("api error" in low and "429" in low))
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
    def __init__(self, code: str, detail: str = "",
                 attempts: "int | None" = None) -> None:
        self.code = code
        self.detail = detail
        self.attempts = attempts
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
                 container_root: Path | None = None,
                 task: "Mapping[str, Any] | None" = None) -> dict:
    reasons = []
    status = resp.get("status")
    if isinstance(status, str) and status.upper() != "OK":
        reasons.append("ADAPT_STATUS_FAILED")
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
    if (task or {}).get("upgrade", {}).get("forced_second_model"):
        second = resp.get("second_model") or {}
        s_demo = second.get("demo_run") or {}
        s_log = _real_path(workspace, s_demo.get("log_path"), container_root)
        if (not second.get("model_id")
                or s_log is None or not s_log.is_file()
                or int(s_demo.get("steps") or 0) <= 0
                or not str(s_demo.get("model_forward_evidence") or "").strip()):
            reasons.append("ADAPT_SECOND_MODEL_INCOMPLETE")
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
            if (task or {}).get("state_criteria", {}).get("pose") == "env_success":
                for src in (raw, resp.get("verification") or {},
                            resp.get("metrics") or {}):
                    if isinstance(src, Mapping) and isinstance(
                            src.get("env_success"), bool):
                        record["final_pose_in_region"] = src["env_success"]
                        break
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
            # env_success 可落在 state_record / verification / metrics（I-08：
            # 任务书曾只写 state_record，actor 写在 verification 被误拒）。
            env_success = None
            candidates = [raw, resp.get("verification") or {},
                          resp.get("metrics") or {},
                          resp.get("state_record_components") or {},
                          raw.get("state_record_components") or {}]
            if isinstance(resp.get("state_record_env_success"), bool):
                env_success = resp["state_record_env_success"]
            else:
                for src in candidates:
                    if not isinstance(src, Mapping):
                        continue
                    for key in ("env_success", "state_record_env_success"):
                        if isinstance(src.get(key), bool):
                            env_success = src[key]
                            break
                    if env_success is not None:
                        break
            if env_success is None:
                return {"ok": False, "reasons": ["RUN_ENV_SUCCESS_MISSING"],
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
                 container_root: Path | None = None,
                 task: "Mapping[str, Any] | None" = None) -> dict:
    reasons = []
    scenes = resp.get("per_scene") or []
    n = int(resp.get("n_scenes") or 0)
    if n != len(scenes) or n <= 0:
        reasons.append("BATCH_COUNT_MISMATCH")
    successes = int(resp.get("successes") or 0)
    if successes != sum(1 for s in scenes if (s or {}).get("success")):
        reasons.append("BATCH_COUNT_MISMATCH")
    # 宿主逐场景复算：要求每个 scene.state_record 含可判定字段；不复用 actor 自报。
    th = AS.StateThresholds(**(dict((task or {}).get("state_thresholds") or {})))
    env_pose = ((task or {}).get("state_criteria") or {}).get("pose") == "env_success"
    recomputed = 0
    recomputable = 0
    point_checked = 0
    point_successes = 0
    for scene in scenes:
        sr = (scene or {}).get("state_record")
        if not isinstance(sr, Mapping):
            reasons.append("BATCH_RECORD_INCOMPLETE")
            break
        try:
            if all(k in sr for k in AS.RECORD_KEYS):
                record = dict(sr)
            else:
                record = AS.build_record(
                    initial_position=sr["object_pos_init"],
                    final_position=sr["object_pos_final"],
                    target_position=sr["target_pos"],
                    max_penetration=sr["max_penetration"],
                    trajectory_steps=sr["trajectory_steps"],
                    trajectory_complete=sr["trajectory_complete"],
                    thresholds=th)
            ev = AS.evaluate(record, th)
        except (KeyError, TypeError, ValueError):
            reasons.append("BATCH_RECORD_INCOMPLETE")
            break
        point_checked += 1
        point_successes += int(bool(ev["success"]))
        if env_pose:
            # 工具链原生语义：逐场景 env_success 为真值（design rev8 裁定）。
            env_ok = scene.get("env_success")
            if not isinstance(env_ok, bool):
                env_ok = sr.get("env_success")
            if not isinstance(env_ok, bool):
                comps = sr.get("state_record_components") or {}
                env_ok = comps.get("state_record_env_success") \
                    if isinstance(comps, Mapping) else None
            if not isinstance(env_ok, bool):
                reasons.append("BATCH_RECORD_INCOMPLETE")
                break
            truth = env_ok
        else:
            truth = bool(ev["success"])
        recomputable += 1
        recomputed += int(truth)
    if recomputable != len(scenes):
        reasons.append("BATCH_RECORD_INCOMPLETE")
    if recomputable == len(scenes) and successes != recomputed:
        reasons.append("BATCH_RECOMPUTE_MISMATCH")
    verified_successes = recomputed if recomputable == len(scenes) else successes
    # C 轮预注册：随机场景批量成功率门槛（task.batch_acceptance）。
    rate = (verified_successes / n) if n else 0.0
    acceptance = (task or {}).get("batch_acceptance") or {}
    min_rate = acceptance.get("min_success_rate")
    min_n = int(acceptance.get("n") or 0)
    if min_n and n < min_n:
        reasons.append("BATCH_N_BELOW_REQUIRED")
    if isinstance(min_rate, (int, float)) and rate < float(min_rate):
        reasons.append("BATCH_SUCCESS_RATE_BELOW_THRESHOLD")
    return {"ok": not reasons, "reasons": sorted(set(reasons)),
            "failure_class": None if not reasons else "OBJECTIVE_UNMET",
            "batch_rate": rate, "batch_n": n,
            "actor_successes": successes,
            "verified_successes": verified_successes,
            "pose_criterion": "env_success" if env_pose else "point",
            "point_checked": point_checked,
            "point_successes": point_successes,
            "min_success_rate": min_rate}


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


def _parse_cumulative(stdout: str) -> "tuple[str, dict[str, Any]]":
    """解析 stream-json，优先用 result 事件的 ``modelUsage``（累计、双计）而非
    末条 ``usage``（常为 0）——I-09：tokens 曾低估约 2 倍。"""
    text, usage = DetachedTrackSessionRunner._parse_stream(stdout)
    last_model_usage = None
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        if not isinstance(evt, dict) or evt.get("type") != "result":
            continue
        mu = evt.get("modelUsage") or {}
        if isinstance(mu, dict) and mu:
            last_model_usage = mu
    if last_model_usage is not None:
        model_usage = last_model_usage
        if True:
            total = {"input_tokens": 0, "output_tokens": 0,
                     "cache_read_input_tokens": 0,
                     "cache_creation_input_tokens": 0,
                     "total_cost_usd": 0.0}
            for _model, u in model_usage.items():
                if not isinstance(u, dict):
                    continue
                total["input_tokens"] += int(u.get("inputTokens") or 0)
                total["output_tokens"] += int(u.get("outputTokens") or 0)
                total["cache_read_input_tokens"] += int(
                    u.get("cacheReadInputTokens") or 0)
                total["cache_creation_input_tokens"] += int(
                    u.get("cacheCreationInputTokens") or 0)
                total["total_cost_usd"] += float(u.get("costUSD") or 0.0)
            usage = total
    return text, usage


class DetachedTrackSessionRunner(TrackSessionRunner):
    """TrackSessionRunner 的 S2-B1 版：claude 输出重定向到容器内文件后读回。

    I-07：工程任务常留后台策略服务器；父类用 docker exec 管道收 stdout，
    后台进程继承管道会让 exec 在 claude 退出后仍挂到 timeout（实测 18:16
    已撞 max_turns，19:25 才 RC=124）。重定向到文件后，exec 随 claude
    退出返回；rc 反映 claude 自身终态。
    """

    _parse_stream_cumulative = staticmethod(_parse_cumulative)

    def run(self, *, touchpoint: str, session_dir: Path,
            request: Mapping[str, Any]) -> dict[str, Any]:
        if touchpoint not in self.instructions:
            raise TrackSessionError("UNKNOWN_TOUCHPOINT", touchpoint)
        ws = Path(session_dir)
        fsutil.ensure_private_dir(ws.parent, mode=0o700)
        ws.mkdir(parents=True, exist_ok=True)
        os.chmod(ws, 0o777)
        fsutil.atomic_write_text(
            ws / "request.json",
            json.dumps(dict(request), ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n", mode=0o644)
        fsutil.atomic_write_text(
            ws / "INSTRUCTIONS.txt",
            self.instructions[touchpoint] + "\n", mode=0o644)
        rel = ws.resolve().relative_to(self.container.project_root.resolve())
        container_ws = f"/work/{rel.as_posix()}"
        brief = _brief(touchpoint, container_ws,
                       self.instructions[touchpoint])
        session_id = f"track-{touchpoint}-{uuid.uuid4().hex[:12]}"
        model = os.environ.get("ANTHROPIC_MODEL", "UNKNOWN")
        self.ledger.start(session_id=session_id, model=model, task=touchpoint,
                          touchpoint=touchpoint)
        out_name = f".s2b1_stream_{uuid.uuid4().hex[:10]}.jsonl"
        out_in = f"{container_ws}/{out_name}"
        if self.output_format == "stream-json":
            fmt = "--output-format stream-json --verbose"
        else:
            fmt = "--output-format text"
        inner = (f"/opt/claude -p {shlex.quote(brief)} "
                 f"--model {shlex.quote(model)} {fmt} "
                 f"--max-turns {int(self.max_turns)} "
                 "--allowedTools Bash,Read,Write,Edit "
                 "--permission-mode acceptEdits")
        shell = f"{inner} > {shlex.quote(out_in)} 2>&1"
        try:
            proc = self.container.exec(["bash", "-lc", shell],
                                       workdir=container_ws,
                                       timeout=self.timeout_s)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            # I-13：exec 超时不得炸穿整条基线；合成 rc=124 交由 session_fn
            # 的停滞重试语义处理（连续 3 次 → SESSION_TIMEOUT/BLOCKED_SUPPLIER）。
            self.ledger.finish(session_id=session_id,
                               usage={"status": "UNKNOWN", "timeout": True},
                               exit_status="TIMEOUT")
            return {"ok": False, "rc": 124, "response": {},
                    "text": "", "usage": {"status": "UNKNOWN"},
                    "workspace": str(ws), "session_id": session_id,
                    "supplier_quota": False,
                    "transcript": str(ws / "transcript.jsonl")}
        except Exception:
            self.ledger.finish(session_id=session_id,
                               usage={"status": "UNKNOWN", "timeout": True},
                               exit_status="TIMEOUT")
            raise
        out_path = ws / out_name
        stdout = out_path.read_text(encoding="utf-8", errors="replace") \
            if out_path.is_file() else ""
        text, usage = self._parse_stream_cumulative(stdout)
        fsutil.atomic_write_text(ws / "transcript.jsonl", stdout, mode=0o644)
        self.ledger.finish(session_id=session_id, usage=usage or None,
                           exit_status="OK" if rc == 0 else f"RC={rc}")
        quota = _is_quota_error(stdout)
        response: "dict[str, Any]" = {}
        rp = ws / "response.json"
        if rp.is_file():
            try:
                response = json.loads(rp.read_text(encoding="utf-8"))
            except ValueError:
                response = {}
        return {"ok": rc == 0, "rc": rc, "response": response, "text": text,
                "usage": usage, "workspace": str(ws),
                "session_id": session_id, "supplier_quota": quota,
                "transcript": str(ws / "transcript.jsonl")}


def make_session_fn(*, container: TrackContainer,
                    sessions_root: Path | None = None,
                    timeout_s: int = 7200, max_turns: int = 400,
                    output_format: str = "stream-json"):
    """返回 ``session_fn(stage, request, workspace) -> (record, attempts)``。"""
    root = Path(sessions_root or (rsi_s2b1_sessions_dir() / "calls"))
    root.mkdir(parents=True, exist_ok=True)
    ledger = SessionLedger(rsi_s2b1_sessions_dir() / "sessions.jsonl",
                           hard_cap_sessions=SESSION_CAP)
    runner = DetachedTrackSessionRunner(container=container, ledger=ledger,
                                timeout_s=timeout_s, max_turns=max_turns,
                                instructions=dict(B.T1_INSTRUCTIONS),
                                output_format=output_format)

    def session_fn(stage: str, request: Mapping[str, Any],
                   workspace: Path) -> "tuple[dict[str, Any], int]":
        last = None
        usage_total: "dict[str, float]" = {}
        for attempt in range(1, MAX_STALL_RETRIES + 1):
            ws = Path(workspace) / f"a{attempt}-{uuid.uuid4().hex[:6]}"
            last = runner.run(touchpoint=stage, session_dir=ws,
                              request=request)
            # I-06：所有 attempt 的 usage 都计费——逐次累加（含超时/撞帽会话）。
            for key, value in (last.get("usage") or {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    usage_total[key] = usage_total.get(key, 0) + value
            if last.get("supplier_quota"):
                # 限额窗口内重试无意义：不重试，立即上抛 SUPPLIER_QUOTA。
                last["usage"] = usage_total
                raise ClosedLoopError(QUOTA_CODE, "供应商限额（429/usage limit）",
                                      attempts=attempt)
            if last.get("rc") in STALL_RC:
                # 4h 墙帽：流证显示 agent 仍在工作（非供应商），不重试。
                last["usage"] = usage_total
                raise ClosedLoopError(WALL_CODE, "单会话 4h 墙帽耗尽",
                                      attempts=attempt)
            if last.get("rc") not in STALL_RC:
                last["usage"] = usage_total
                return last, attempt
            # 超时=供应商停滞：换新 workspace 重试；连续 3 次上抛由调用方判 BLOCKED。
            last["usage"] = usage_total
        raise ClosedLoopError("SESSION_TIMEOUT",
                              f"{stage} 连续 {MAX_STALL_RETRIES} 次超时",
                              attempts=MAX_STALL_RETRIES)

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
              run_tag: str = "", preload_stages: "list[str] | None" = None) -> dict:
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
    supplier_quota = False
    hb_state = {"chain": chain_key, "stage": "init"}
    exec_stages = list(stages)
    preloaded: "list[str]" = []
    if resume_path:
        # 仪器失效重跑：复用已验证的阶段交付件（同一 workroot 挂载，路径仍有效）。
        allowed_preload = (set(preload_stages) if preload_stages
                           else set(stages))
        for stage in list(stages):
            if stage not in allowed_preload:
                break
            cands = sorted(workroot.glob(f"{stage}_response_*.json"),
                           reverse=True)
            done = False
            for cand in cands:
                try:
                    resp = json.loads(cand.read_text(encoding="utf-8"))
                except ValueError:
                    continue
                kwargs = {}
                if stage in ("T1-ADAPT", "T1-RUN", "T1-BATCH"):
                    kwargs["task"] = dict(task)
                if stage == "T1-RUN":
                    kwargs["thresholds"] = thresholds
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
            stage_aborted = False
            attempts_detail: "list[dict[str, Any]]" = []
            while True:
                request = B.stage_brief(
                    chain=dict(chain), stage=stage,
                    task=AUDIT.visible_task(task), thresholds=thresholds,
                    batch_n=batch_n, upstream=dict(deliverables))
                audit = AUDIT.audit_stage_request(stage, request)
                if not audit["ok"]:
                    outcomes.append({"stage": stage, "ok": False,
                                     "failure_class": "HARNESS_BUG",
                                     "reasons": ["STAGE_PROJECTION_AUDIT"],
                                     "detail": audit["problems"],
                                     "attempts": stage_sessions,
                                     "repairs": repairs})
                    first_failure = first_failure or stage
                    stage_aborted = True
                    break
                if previous is not None:
                    request["repair"] = {
                        "attempt": repairs, "reasons": list(last_reasons),
                        "previous": previous}
                try:
                    record, attempts = session_fn(
                        stage, request, sessions_dir / stage)
                except ClosedLoopError as exc:
                    if exc.code == QUOTA_CODE:
                        supplier_quota = True
                    wall = exc.code == WALL_CODE
                    # 实际会话数以异常携带为准（quota 可能 1..3，墙=1）。
                    n_sessions = getattr(exc, "attempts", None) or (
                        1 if wall else MAX_STALL_RETRIES)
                    cls = WALL_CODE if wall else "SUPPLIER_STALL"
                    stage_sessions += n_sessions
                    sessions += n_sessions
                    for i in range(n_sessions):
                        attempts_detail.append({
                            "attempt": i + 1, "repairs": repairs, "ok": False,
                            "failure_class": cls,
                            "reasons": [exc.code], "session_rc": None})
                    outcomes.append({"stage": stage, "ok": False,
                                     "failure_class": cls,
                                     "reasons": [exc.code],
                                     "attempts": stage_sessions,
                                     "repairs": repairs,
                                     "attempts_detail": attempts_detail,
                                     "session_rc": None,
                                     "hit_max_turns": False,
                                     "usage": {},
                                     "verify": {}})
                    first_failure = first_failure or stage
                    stage_aborted = True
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
                    if stage in ("T1-ADAPT", "T1-RUN", "T1-BATCH"):
                        kwargs["task"] = dict(task)
                    if stage == "T1-RUN":
                        kwargs["thresholds"] = thresholds
                    ver = VERIFIERS[stage](resp, workspace,
                                           container_root=workroot, **kwargs)
                except Exception as exc:  # noqa: BLE001 - 我方验证器缺陷=仪器类
                    ver = {"ok": False, "reasons": ["HARNESS_BUG"],
                           "failure_class": "HARNESS_BUG",
                           "detail": f"{type(exc).__name__}: {exc}"}
                last_ver = ver
                attempts_detail.append({
                    "attempt": len(attempts_detail) + 1,
                    "repairs": repairs,
                    "ok": bool(ver["ok"]),
                    "failure_class": ver.get("failure_class"),
                    "reasons": list(ver.get("reasons") or []),
                    "session_rc": record.get("rc"),
                })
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
            if stage_aborted:
                break
            outcome = {"stage": stage, "ok": stage_ok,
                       "session_rc": record.get("rc"),
                       "hit_max_turns": (record.get("rc") == 1),
                       "attempts": stage_sessions, "repairs": repairs,
                       "attempts_detail": attempts_detail,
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
        "supplier_quota": supplier_quota,
        "preloaded_stages": preloaded,
        "task_id": task.get("task_id"),
        "stages": stages,
        "outcomes": outcomes,
        "stage_first_failure": first_failure,
        # 名实一致：全阶段首过 = 每阶段 ok 且 repairs==0（无修复）。
        "first_attempt": all(bool(o.get("ok")) and int(o.get("repairs") or 0) == 0
                             for o in outcomes),
        "first_repair_stage": next(
            (o["stage"] for o in outcomes
             if o.get("ok") and int(o.get("repairs") or 0) > 0), None),
        "sessions": sessions,
        "tokens": tokens,
        "cost_usd": cost_usd if cost_usd is not None else None,
        "finished_iso": utc_now_iso_z(),
    }
    # 失败类分布（逐 attempt；AC-03）。
    attempts = []
    for outcome in outcomes:
        for att in outcome.get("attempts_detail") or []:
            if att.get("failure_class"):
                attempts.append({"failure_class": att["failure_class"]})
        if not outcome.get("attempts_detail") and outcome.get("failure_class"):
            attempts.append({"failure_class": outcome["failure_class"]})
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
    ap.add_argument("--max-turns", type=int, default=400)
    ap.add_argument("--keep-container", action="store_true")
    ap.add_argument("--resume-from", default="",
                    help="仪器失效重跑：复用该 workroot 中已验证的阶段交付件")
    ap.add_argument("--run-tag", default="")
    ap.add_argument("--preload-stages", default="",
                    help="逗号分隔：只预载这些阶段（其余重跑）")
    args = ap.parse_args(argv)
    task = json.loads(Path(args.task_json).read_text(encoding="utf-8"))
    res = run_chain(args.chain, task=task, workroot=Path(args.workroot),
                    stages=[s.strip() for s in args.stages.split(",") if s.strip()],
                    batch_n=args.batch_n, timeout_s=args.timeout_s,
                    max_turns=args.max_turns,
                    keep_container=args.keep_container,
                    resume_from=Path(args.resume_from) if args.resume_from else None,
                    run_tag=args.run_tag,
                    preload_stages=[s.strip() for s in
                                    args.preload_stages.split(",") if s.strip()]
                    or None)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["first_attempt"] else 3


if __name__ == "__main__":
    sys.exit(main())
