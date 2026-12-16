#!/usr/bin/env python3
"""RSI-S2D1 IsaacLab 副战场冻结链路非回归运行器（pi0.5-DROID / openpi / Arena）。

复用 S2B1 保留的 run_isaaclab_up 资产（openpi 权重 + venv + Arena 工作区脚本）：
同 20 场景（Arena PooledObjectPlacer, seed 42, NEWTON + NEWTON_WARP）、同基线协议。
阶段 1 本地基线 vs 阶段 3 复测，不得低于本地基线（E3 非回归）。
H_k 变异面只在 LIBERO 链，IsaacLab 不纳入配对进化面（design 2026-12-16 裁决）。"""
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
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2d1_sentinel_dir  # noqa: E402

from scripts.track.s2d1 import spec as S  # noqa: E402

S2B1_BATCH_WS = ("/mnt/artifacts/simpraxis/rsi_s2b1/calibration/"
                 "run_isaaclab_up/sessions/T1-BATCH/a1-0a2044")
UP_OLD = "/work/sessions/T1-ADAPT/a1-d8b58f"
ROOT_OLD = "/work/sessions/T1-BATCH/a1-0a2044"


def prepare_workspace() -> Path:
    work = rsi_s2d1_sentinel_dir() / "isaaclab" / "work"
    if (work / "scripts" / "serve_openpi_logged.py").is_file():
        return work
    fsutil.ensure_private_dir(work, mode=0o700)
    src = Path(S2B1_BATCH_WS)
    for sub in ("scripts", "configs"):
        shutil.copytree(src / sub, work / sub,
                        ignore=shutil.ignore_patterns("__pycache__"))
    for p in list((work / "scripts").glob("*.py")) + list((work / "configs").glob("*")):
        if p.is_file():
            text = p.read_text(encoding="utf-8")
            text = text.replace(UP_OLD, S.ISAAC_WORKSPACE)
            text = text.replace(ROOT_OLD, str(work))
            p.write_text(text, encoding="utf-8")
    (work / "logs").mkdir(exist_ok=True)
    return work


def run_isaac(tag: str, *, timeout_s: int = 3600) -> "dict[str, Any]":
    work = prepare_workspace()
    up = Path(S.ISAAC_WORKSPACE)
    arena = Path(S.ISAAC_ARENA)
    venv = S.ISAAC_VENV_PYTHON
    # build_response.py 读取固定路径 outputs/batch20、records/batch20、logs/openpi_batch20.log
    out_dir = work / "outputs" / "batch20"
    rec_dir = work / "records" / "batch20"
    frames = work / "frames" / "batch20"
    log_path = work / "logs" / "openpi_batch20.log"
    for d in (out_dir, rec_dir, frames):
        d.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "OMNI_KIT_ACCEPT_EULA": "YES", "ACCEPT_EULA": "Y",
        "PYTHONUNBUFFERED": "1",
        "HF_HOME": "/mnt/artifacts/simpraxis/rsi_s2b1/weights/hf",
        "PYTHONPATH": f"{up}/third_party/openpi/src:{up}/third_party/lerobot",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    started = utc_now_iso_z()
    t0 = time.time()
    fh = open(log_path, "wb")
    server = None
    rc = None
    try:
        fh.write(f"===== {tag} start {started} =====\n".encode())
        fh.flush()
        server = subprocess.Popen(
            [f"{up}/third_party/openpi-venv/bin/python",
             str(work / "scripts/serve_openpi_logged.py"),
             "--args.config", "pi05_droid_jointpos_polaris",
             "--args.dir", f"{up}/weights/openpi/pi05_droid_jointpos",
             "--args.port", "8000"],
            cwd=str(work), env=env, stdout=fh, stderr=subprocess.STDOUT)
        deadline = time.time() + 1800
        ready = False
        while time.time() < deadline:
            try:
                text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if "OPENPI-SERVER-READY" in text:
                ready = True
                break
            if server.poll() is not None:
                break
            time.sleep(3)
        if not ready:
            rc = 2
            fh.write(f"===== OPENPI_SERVER_NOT_READY rc_server={server.poll()} =====\n".encode())
            return _finish(tag, work, log_path, started, t0, rc, error="OPENPI_SERVER_NOT_READY")
        arena_env = dict(env)
        arena_env["T1_RECORD_DIR"] = str(rec_dir)
        arena_env["PYTHONPATH"] = (f"{up}/pylibs:{up}/third_party/Isaac-GR00T:"
                                   f"{up}/third_party/openpi/src:{up}/third_party/lerobot")
        cmd = [venv, str(work / "scripts/run_instrumented.py"),
               "--viz", "none", "--seed", "42",
               "--experiment_config", str(work / "configs/droid_pnp_openpi_newton.yaml"),
               "--output_base_dir", str(out_dir),
               "runs.droid_pnp_openpi.rollout_limit.num_episodes=20"]
        proc = subprocess.run(cmd, cwd=str(arena), env=arena_env, timeout=timeout_s)
        rc = proc.returncode
        fh.write(f"===== arena exit={rc} =====\n".encode())
    except subprocess.TimeoutExpired:
        rc = 124
        fh.write(b"===== ARENA TIMEOUT =====\n")
    finally:
        if server is not None:
            try:
                server.terminate()
                server.wait(timeout=20)
            except Exception:  # noqa: BLE001
                try:
                    server.kill()
                except Exception:  # noqa: BLE001
                    pass
        fh.close()
    # build_response.py（已 patch ROOT）
    resp_proc = subprocess.run(
        [sys.executable, str(work / "scripts/build_response.py")],
        cwd=str(work), env=env, capture_output=True, text=True)
    response_path = work / "response.json"
    raw = {}
    if response_path.is_file():
        try:
            raw = json.loads(response_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
    return _finalize(tag, work, log_path, started, t0, rc, raw, resp_proc)


def _finalize(tag, work, log_path, started, t0, rc, raw, resp_proc=None):
    res: "dict[str, Any]" = {
        "schema": "simpraxis.rsi_s2d1.isaac_run.v1",
        "chain": "isaaclab_pick", "tag": tag, "started_iso": started,
        "finished_iso": utc_now_iso_z(),
        "wall_s": round(time.time() - t0, 2), "rc": rc,
        "log": str(log_path),
        "model_id": S.ISAAC_MODEL_ID,
        "baseline_protocol": {"scenes": 20, "placement_seed": 42},
        "scope_note": S.ISAAC_SCOPE_RULE,
    }
    # 保留逐 tag 日志快照（openpi_batch20.log 会被下一次运行覆盖）
    try:
        snap = rsi_s2d1_sentinel_dir() / "isaaclab" / "runs" / f"{tag}.log"
        snap.parent.mkdir(parents=True, exist_ok=True)
        if Path(log_path).is_file():
            fsutil.atomic_write_text(snap, Path(log_path).read_text(encoding="utf-8", errors="replace"),
                                     mode=0o644)
        res["tag_log"] = str(snap)
    except Exception:  # noqa: BLE001
        pass
    if raw:
        res["n"] = int(raw.get("n_scenes", 0))
        res["successes"] = int(raw.get("successes", 0))
        res["rate"] = float(raw.get("rate", 0.0))
        res["per_scene"] = [
            {"scene_id": p.get("scene_id"), "success": bool(p.get("success")),
             "layout_id": p.get("layout_id")}
            for p in (raw.get("per_scene") or [])]
        res["response_path"] = str(work / "response.json")
    else:
        res["error"] = "NO_RESPONSE_JSON"
        if resp_proc is not None:
            res["build_response_stderr"] = (resp_proc.stderr or "")[-400:]
    out = rsi_s2d1_sentinel_dir() / "isaaclab" / "runs" / f"{tag}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    fsutil.atomic_write_text(
        out, json.dumps(res, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return res


def _finish(tag, work, log_path, started, t0, rc, error=""):
    return _finalize(tag, work, log_path, started, t0, rc, {}, None) | (
        {"error": error} if error else {})


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 IsaacLab frozen chain runner")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--timeout-s", type=int, default=3600)
    args = ap.parse_args(argv)
    res = run_isaac(args.tag, timeout_s=args.timeout_s)
    # 写回 error 字段（_finalize 已落盘，此处仅打印）
    print(json.dumps({k: res.get(k) for k in (
        "chain", "tag", "rc", "n", "successes", "rate", "wall_s", "error")},
        ensure_ascii=False, indent=2))
    return 0 if res.get("rc") == 0 and "error" not in res else 3


if __name__ == "__main__":
    sys.exit(main())
