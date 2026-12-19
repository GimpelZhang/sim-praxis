"""看门狗适配器（T3.1）：显式传本任务 ledger / pause-state / 监护目录。

复用 ``orchestrator.common.watched`` CLI（``run-watched`` / ``watch-loop``）；
**必须显式**传入全部路径，绝不回落到 phase26 缺省。返回终态与看门狗 rc。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from orchestrator.product.errors import ProductError


def _require_path(value: "str | Path | None", name: str) -> Path:
    if value is None or str(value) == "":
        raise ProductError("WATCHDOG_PARAM_REQUIRED",
                           f"{name} 必须显式传入（禁止旧 phase26 缺省）")
    return Path(value)


def run_watched_command(
    *,
    name: str,
    cmd: "list[str]",
    watchdog_root: "str | Path",
    ledger_path: "str | Path",
    pause_state_path: "str | Path",
    cwd: "str | Path",
    silence_s: int = 600,
    poll_s: float = 15.0,
    max_ticks: int = 240,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    wd = _require_path(watchdog_root, "watchdog_root")
    ledger = _require_path(ledger_path, "ledger_path")
    pause = _require_path(pause_state_path, "pause_state_path")
    if not cmd:
        raise ProductError("WATCHDOG_CMD_EMPTY", "缺少被监护命令")
    wd.mkdir(parents=True, exist_ok=True)
    (wd / "runs").mkdir(parents=True, exist_ok=True)
    for p in (ledger, pause):
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("", encoding="utf-8")
            p.chmod(0o600)
    env_cmd = [
        sys.executable, "-m", "orchestrator.common.watched", "run-watched",
        name, "--watchdog-root", str(wd), "--cwd", str(cwd),
        "--silence-s", str(int(silence_s)), "--", *cmd,
    ]
    proc = subprocess.Popen(env_cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    run_dir: Path | None = None
    deadline = time.time() + min(timeout_s, 30.0)
    while time.time() < deadline:
        cands = sorted((wd / "runs").glob(f"{name}-*"),
                       key=lambda p: p.stat().st_mtime)
        if cands and (cands[-1] / "meta.json").is_file():
            run_dir = cands[-1]
            break
        time.sleep(0.05)
    if run_dir is None:
        proc.kill()
        raise ProductError("WATCHDOG_START_FAILED", "run 目录未创建")
    wl = subprocess.Popen([
        sys.executable, "-m", "orchestrator.common.watched", "watch-loop",
        "--run-dir", str(run_dir), "--watchdog-root", str(wd),
        "--ledger", str(ledger), "--pause-state", str(pause),
        "--notifier", "none", "--poll-s", str(poll_s),
        "--max-ticks", str(max_ticks),
    ], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        out, err = proc.communicate(timeout=timeout_s)
        run_rc = proc.returncode
        wl_out, _ = wl.communicate(timeout=timeout_s)
        wl_rc = wl.returncode
    except subprocess.TimeoutExpired:
        proc.kill()
        wl.kill()
        proc.communicate()
        wl.communicate()
        raise ProductError("WATCHDOG_TIMEOUT", f"{name} 超时") from None
    exit_code_path = run_dir / "exit_code"
    exit_code = None
    if exit_code_path.is_file():
        try:
            exit_code = int(exit_code_path.read_text().strip())
        except ValueError:
            exit_code = None
    return {
        "run_dir": str(run_dir),
        "run_watched_rc": run_rc,
        "watch_loop_rc": wl_rc,
        "exit_code": exit_code,
        "stdout": out,
        "watch_loop_out": wl_out,
        "ledger": str(ledger),
        "pause_state": str(pause),
    }
