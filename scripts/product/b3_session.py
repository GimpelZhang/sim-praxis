#!/usr/bin/env python3
"""B3 真实容器研究会话执行器（T5/T7）：隔离内网 + 白名单代理 + 看门狗包裹。

在任务 work 目录（挂 /work）内用真实 ``claude -p`` 执行；不挂整仓/密钥目录/
旧证据/判分程序/宿主套接字；容器内仅透传模型会话所需 ANTHROPIC_* 与代理
环境；不传 HF/GitHub/Feishu 凭据。每会话先占额度并起止落 SessionLedger
（usage 缺省 UNKNOWN，不补零）；容器 finally 必 down。本脚本不含模型 ID 字面量。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.product.b3_live import B3_EVIDENCE, b3_config  # noqa: E402
from orchestrator.product.errors import ProductError  # noqa: E402
from orchestrator.product.gate1 import can_start  # noqa: E402
from orchestrator.product.isolation import (  # noqa: E402
    IsolationPlan, validate_isolation)
from orchestrator.product.task_store import TaskStore  # noqa: E402
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track.session_runner import TrackContainer  # noqa: E402
from scripts.track.s2e1 import net_isolation as NI  # noqa: E402

IMAGE = "simpraxis/track-base:t12-mujoco315"
MAX_SESSIONS_PER_ORDER = 6
MAX_ACTIVE_SECONDS = 5400


def _provider_host() -> str:
    return urlparse(os.environ.get("ANTHROPIC_BASE_URL", "")).hostname or ""


def _accounting_path(store: TaskStore, task_id: str) -> Path:
    return store.task_path(task_id, "state", "session_accounting.json")


def _load_accounting(p: Path) -> dict:
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"sessions": [], "active_seconds": 0.0}


def run_session(task_id: str, *, prompt: str, label: str = "s1",
                timeout_s: int = 1800, max_turns: int = 200,
                max_sessions: int = MAX_SESSIONS_PER_ORDER) -> dict:
    cfg = b3_config()
    store = TaskStore(cfg.root)
    task = store.get_task(task_id)
    if task["state"] == "queued":
        ok, reason = can_start(store, task_id, config=cfg)
        if not ok:
            raise ProductError("GATE1_BLOCKED", reason)
    elif task["state"] != "running":
        raise ProductError("BAD_STATE", f"task state={task['state']}")
    if task.get("paused"):
        raise ProductError("TASK_PAUSED", task_id)
    acct_p = _accounting_path(store, task_id)
    acct = _load_accounting(acct_p)
    if len(acct["sessions"]) >= max_sessions:
        raise ProductError("SESSION_CAP", f"会话数已满 {max_sessions}")
    if acct["active_seconds"] >= MAX_ACTIVE_SECONDS:
        raise ProductError("ACTIVE_TIME_CAP", "活动时间帽已到")
    # 隔离校验（显式批准白名单，只允许供应商主机；工作区仅 input 只读资料）
    work = store.task_path(task_id, "work")
    host = _provider_host()
    plan = IsolationPlan(
        workspace=work, materials=[], mounts=[],
        network_mode="allowlist", network_allowlist=[host] if host else [],
        network_approved=True,
        env_passthrough={})
    validate_isolation(plan)
    if not host:
        raise ProductError("NO_PROVIDER_HOST", "ANTHROPIC_BASE_URL 缺主体")
    store.acquire_lease(task_id, f"b3-{label}", int(timeout_s * 2 + 120)) \
        or store.heartbeat_lease(task_id, f"b3-{label}",
                                 int(timeout_s * 2 + 120), max(1, int(timeout_s)))
    # 确保 lease 属主（首次 acquire 可能因 running 且自有 lease? 处理）
    state = store.get_task(task_id)
    owner = state.get("lease_owner")
    if owner is None:
        leased = store.acquire_lease(task_id, f"b3-{label}",
                                     int(timeout_s * 2 + 120))
        owner = f"b3-{label}"
    # Work root 保持 0700（容器 uid=1000 与宿主同号可写），input 保持只读
    os.chmod(work, 0o700)
    evidence = store.task_path(task_id, "evidence")
    evidence.mkdir(parents=True, exist_ok=True, mode=0o700)
    sess_dir = evidence / "sessions"
    sess_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    proxy_log = B3_EVIDENCE / "net_logs" / f"{task_id}_{label}.jsonl"
    proxy_log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    ledger_path = store.task_path(task_id, "state", "sessions.jsonl")
    ledger = SessionLedger(ledger_path, hard_cap_sessions=max_sessions)
    session_id = f"{task_id}-{label}-{uuid.uuid4().hex[:8]}"
    model = os.environ.get("ANTHROPIC_MODEL", "UNKNOWN")
    net = NI.ensure_internal_network()
    proxy_ip = proxy_port = ""
    started = time.time()
    media = {}
    rc = None
    stdout = stderr = ""
    error = None
    container = None
    try:
        proxy_ip, proxy_port = NI.start_sidecar_proxy(
            network=net, log_path=proxy_log, allow=[host],
            chain_host_proxy=True)
        ledger.start(session_id=session_id, model=model, task=task_id,
                     touchpoint=f"T5-{label}")
        extra_env = {
            **NI.proxy_env(proxy_ip, proxy_port),
            "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl",
            "NVIDIA_DRIVER_CAPABILITIES": "graphics,utility,compute,display",
            "PYTHONUNBUFFERED": "1",
        }
        container = TrackContainer(
            name=f"b3-{task_id}-{label}-{uuid.uuid4().hex[:6]}",
            project_root=work, image=IMAGE, network=net, gpus=True,
            extra_env=extra_env, install_apt_proxy=False, volumes=[])
        os.chmod(work, 0o700)
        container.up()
        os.chmod(work, 0o700)
        # 重新收紧 input 只读
        inp = work / "input"
        if inp.is_dir():
            for p in inp.rglob("*"):
                try:
                    os.chmod(p, 0o555 if p.is_dir() else 0o444)
                except OSError:
                    pass
            try:
                os.chmod(inp, 0o555)
            except OSError:
                pass
        argv = ["/opt/claude", "-p", prompt, "--model", model,
                "--output-format", "text", "--max-turns", str(max_turns),
                "--allowedTools", "Bash,Read,Write,Edit",
                "--permission-mode", "acceptEdits"]
        proc = container.exec(argv, workdir="/work", timeout=timeout_s)
        rc = proc.returncode
        stdout, stderr = proc.stdout, proc.stderr
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, Exception) and type(exc).__name__ == "TimeoutExpired":
            rc = 124
            error = "timeout"
        else:
            rc = -1
            error = f"{type(exc).__name__}: {exc}"
    finally:
        elapsed = round(time.time() - started, 2)
        if container is not None:
            try:
                container.down()
            except Exception:  # noqa: BLE001
                pass
        try:
            NI.stop_sidecar()
        except Exception:  # noqa: BLE001
            pass
        try:
            ledger.finish(session_id=session_id, usage=None,
                          exit_status=f"RC={rc}" if rc is not None else "ERROR")
        except Exception:  # noqa: BLE001
            pass
    # 清理任何残留本任务容器名
    log_p = sess_dir / f"{label}.log"
    log_p.write_text((stdout or "") + ("\n--- STDERR ---\n" + stderr
                                       if stderr else ""), encoding="utf-8")
    os.chmod(log_p, 0o600)
    acct["sessions"].append({
        "label": label, "session_id": session_id, "rc": rc,
        "elapsed_s": elapsed, "model": model, "usage": "UNKNOWN",
        "timeout_s": timeout_s, "error": error,
        "proxy": {"allow": host, "log": str(proxy_log)},
        "transcript": str(log_p),
    })
    acct["active_seconds"] = round(acct["active_seconds"] + elapsed, 2)
    acct_p.write_text(json.dumps(acct, ensure_ascii=False, indent=2,
                                sort_keys=True) + "\n", encoding="utf-8")
    try:
        os.chmod(acct_p, 0o600)
    except OSError:
        pass
    try:
        store.release_lease(task_id, owner, requeue=False)
    except Exception:  # noqa: BLE001
        pass
    return {"task_id": task_id, "session_id": session_id, "rc": rc,
            "elapsed_s": elapsed, "active_seconds": acct["active_seconds"],
            "transcript": str(log_p), "stdout_tail": (stdout or "")[-800:],
            "stderr_tail": (stderr or "")[-400:], "error": error}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-id", required=True)
    ap.add_argument("--label", default="s1")
    ap.add_argument("--prompt-file", required=True)
    ap.add_argument("--timeout-s", type=int, default=1800)
    ap.add_argument("--max-turns", type=int, default=200)
    ns = ap.parse_args(argv)
    prompt = Path(ns.prompt_file).read_text(encoding="utf-8")
    res = run_session(ns.task_id, prompt=prompt, label=ns.label,
                      timeout_s=ns.timeout_s, max_turns=ns.max_turns)
    print(json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if res.get("rc") == 0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
