#!/usr/bin/env python3
"""B3 真实容器研究会话执行器（T5/T7）：隔离内网 + 白名单代理 + 看门狗包裹。

T8.3 安全尾债方案 A：凭据隔离启动层
（``orchestrator/product/session_launch.py``）：
* 容器创建零 ``ANTHROPIC_*`` 凭据 env；
* 真供应商凭据仅留宿主侧，经 stdin 交给既有内网+白名单侧车点上的宿主侧
  鉴权代理（``AuthInjectingProxy``），由代理向上游注入真实 Authorization；
* 容器内 claude 启动链只拿到代理 URL + 占位 token；actor shell 读 env
  拿不到真凭据（HF/GitHub/Feishu 凭据也不传）。
每会话先占额度并起止落 SessionLedger（usage 缺省 UNKNOWN，不补零）；
容器 finally 必 down。本脚本不含模型 ID 字面量。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.product import session_launch as SL  # noqa: E402
from orchestrator.product.b3_live import B3_EVIDENCE, b3_config  # noqa: E402
from orchestrator.product.errors import ProductError  # noqa: E402
from orchestrator.product.gate1 import can_start  # noqa: E402
from orchestrator.product.isolation import (  # noqa: E402
    IsolationPlan, validate_isolation)
from orchestrator.product.task_store import TaskStore  # noqa: E402
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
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


def _host_credentials() -> tuple[str, str]:
    """宿主侧读取真实供应商凭据（值不回显/不入容器 env/不入 argv）。"""
    auth = os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""
    api_key = os.environ.get("ANTHROPIC_API_KEY") or ""
    if auth:
        return auth, "bearer"
    if api_key:
        return api_key, "x-api-key"
    return "", "bearer"


def build_runtime_plan(task_id: str, *, label: str, host: str,
                       proxy_url: str, real_token: str) -> dict:
    """供断言与测试：返回容器/claude/actor shell 三层 argv 规格。"""
    work = Path(f"/work")
    create = SL.container_create_argv(
        name=f"b3-{task_id}-{label}", image=IMAGE, workspace=work,
        network=NI.NET_NAME, gpus=True,
        claude_bin=SL.default_claude_bin(),
        extra_env={
            "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl",
            "NVIDIA_DRIVER_CAPABILITIES": "graphics,utility,compute,display",
            "PYTHONUNBUFFERED": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
        })
    claude = SL.claude_exec_argv(
        container=f"b3-{task_id}-{label}",
        claude_argv=["/opt/claude", "-p", "<prompt>"],
        proxy_url=proxy_url, model="<model>")
    shell = SL.actor_shell_argv(
        container=f"b3-{task_id}-{label}",
        shell_argv=["sh", "-lc", "env | grep -c ANTHROPIC_AUTH_TOKEN || true"])
    SL.assert_launch_spec_clean(
        create_argv=create, claude_exec=claude, actor_shell=shell,
        real_secret=real_token)
    return {"container_create": create, "claude_exec": claude,
            "actor_shell": shell, "proxy_url": proxy_url}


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
    base_url = os.environ.get("ANTHROPIC_BASE_URL", "")
    real_token, auth_scheme = _host_credentials()
    plan = IsolationPlan(
        workspace=work, materials=[], mounts=[],
        network_mode="allowlist", network_allowlist=[host] if host else [],
        network_approved=True,
        env_passthrough={})
    validate_isolation(plan)
    if not host:
        raise ProductError("NO_PROVIDER_HOST", "ANTHROPIC_BASE_URL 缺主体")
    if not real_token:
        raise ProductError("CREDENTIAL_MISSING", "宿主缺供应商凭据")
    store.acquire_lease(task_id, f"b3-{label}", int(timeout_s * 2 + 120)) \
        or store.heartbeat_lease(task_id, f"b3-{label}",
                                 int(timeout_s * 2 + 120), max(1, int(timeout_s)))
    state = store.get_task(task_id)
    owner = state.get("lease_owner")
    if owner is None:
        store.acquire_lease(task_id, f"b3-{label}", int(timeout_s * 2 + 120))
        owner = f"b3-{label}"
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
    upstream_hostport = NI._upstream_proxy()  # noqa: SLF001
    proxy_ip = proxy_port = ""
    started = time.time()
    rc = None
    stdout = stderr = ""
    error = None
    container = None
    sidecar = None
    try:
        sidecar = SL.start_auth_sidecar_proxy(
            network=net, log_path=proxy_log, upstream_base_url=base_url,
            allow_hosts=[host], real_token=real_token, auth_scheme=auth_scheme,
            relay_script=REPO / "scripts" / "track" / "net_relay.py",
            host_proxy_hostport=upstream_hostport,
            proxy_script=REPO / "orchestrator" / "product" / "session_launch.py",
            sidecar_image=NI.SIDECAR_IMAGE)
        proxy_ip, proxy_port = sidecar["proxy_ip"], sidecar["port"]
        proxy_url = sidecar["proxy_url"]
        # 启动前断言三层 argv/env 无真凭据（fail-closed）
        SL.assert_launch_spec_clean(
            create_argv=SL.container_create_argv(
                name=f"b3-{task_id}-{label}", image=IMAGE, workspace=work,
                network=net, gpus=True, claude_bin=SL.default_claude_bin(),
                extra_env={
                    "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl",
                    "NVIDIA_DRIVER_CAPABILITIES":
                        "graphics,utility,compute,display",
                    "PYTHONUNBUFFERED": "1",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                    "DISABLE_AUTOUPDATER": "1"}),
            claude_exec=SL.claude_exec_argv(
                container=f"b3-{task_id}-{label}",
                claude_argv=["/opt/claude"], proxy_url=proxy_url,
                model=model),
            actor_shell=SL.actor_shell_argv(
                container=f"b3-{task_id}-{label}", shell_argv=["sh", "-lc", "env"]),
            real_secret=real_token)
        ledger.start(session_id=session_id, model=model, task=task_id,
                     touchpoint=f"T5-{label}")
        container = SL.ProductContainer(
            name=f"b3-{task_id}-{label}-{uuid.uuid4().hex[:6]}",
            image=IMAGE, workspace=work, network=net, gpus=True,
            claude_bin=SL.default_claude_bin(),
            extra_env={
                "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl",
                "NVIDIA_DRIVER_CAPABILITIES":
                    "graphics,utility,compute,display",
                "PYTHONUNBUFFERED": "1",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_AUTOUPDATER": "1"})
        os.chmod(work, 0o700)
        container.up()
        os.chmod(work, 0o700)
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
        claude_argv = ["/opt/claude", "-p", prompt, "--model", model,
                       "--output-format", "text", "--max-turns", str(max_turns),
                       "--allowedTools", "Bash,Read,Write,Edit",
                       "--permission-mode", "acceptEdits"]
        proc = container.exec_claude(
            claude_argv, proxy_url=proxy_url, model=model,
            workdir="/work", timeout=timeout_s)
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
        if sidecar is not None:
            try:
                SL.stop_auth_sidecar_proxy(sidecar)
            except Exception:  # noqa: BLE001
                pass
        try:
            ledger.finish(session_id=session_id, usage=None,
                          exit_status=f"RC={rc}" if rc is not None else "ERROR")
        except Exception:  # noqa: BLE001
            pass
    log_p = sess_dir / f"{label}.log"
    log_p.write_text((stdout or "") + ("\n--- STDERR ---\n" + stderr
                                       if stderr else ""), encoding="utf-8")
    os.chmod(log_p, 0o600)
    acct["sessions"].append({
        "label": label, "session_id": session_id, "rc": rc,
        "elapsed_s": elapsed, "model": model, "usage": "UNKNOWN",
        "timeout_s": timeout_s, "error": error,
        "proxy": {"allow": host, "log": str(proxy_log),
                  "credential_isolation": "host_side_auth_proxy"},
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
            "stderr_tail": (stderr or "")[-400:], "error": error,
            "credential_isolation": "host_side_auth_proxy"}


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
