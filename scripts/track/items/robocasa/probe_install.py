#!/usr/bin/env python3
"""T1-5 RoboCasa 宿主安装探针（零 LLM）：容器/宿主 venv 内真实 reset/step。

A4 口径：环境创建成功 + `env.reset()` + N 步 `env.step` 真实推进（sim 时间前进、
qpos 变化），并登记环境指纹（python/robosuite/mujoco/robocasa 版本与 git sha）。

用法：
  MUJOCO_GL=egl /mnt/venvs/robocasa/bin/python scripts/track/items/robocasa/probe_install.py \
      --out <dir>/host/probe.json [--task robocasa/PickPlaceCounterToCabinet] [--steps 10]
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import time
from pathlib import Path


def _git_sha(repo: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True,
                              timeout=30).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def probe(task: str, steps: int) -> dict:
    import gymnasium as gym  # noqa: PLC0415
    import mujoco  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    import robocasa  # noqa: PLC0415

    t0 = time.perf_counter()
    try:
        env = gym.make(task, split="pretrain", seed=0)
    except TypeError:
        env = gym.make(task)   # v0.2 部分注册器不接受 split/seed
    create_s = time.perf_counter() - t0
    try:
        obs, info = env.reset(seed=0)
    except TypeError:
        obs, info = env.reset()
    def _sim(e):
        for cand in (e, getattr(e, "unwrapped", None), getattr(e, "env", None),
                     getattr(getattr(e, "unwrapped", None), "env", None)):
            if cand is not None and hasattr(cand, "sim"):
                return cand.sim
        raise RuntimeError("environment has no .sim (robosuite wrapper 缺失)")
    sim = _sim(env)
    q0 = np.array(sim.data.qpos, dtype=float).copy()
    sim0 = float(sim.data.time)
    rng = np.random.default_rng(0)
    sp = env.action_space
    # robocasa 环境在 done 后可能把 action_space 置空：动作维在步进前取样
    action_dim = int(sp.shape[0]) if sp is not None and getattr(sp, "shape", None) \
        else int(getattr(sim.model, "nu", 0))
    act = sp.sample()
    rewards = []
    for _ in range(steps):
        if env.action_space is not None:
            act = env.action_space.sample()
        obs, rew, term, trunc, info = env.step(act)
        rewards.append(float(rew))
        if term or trunc:
            break
    q1 = np.array(sim.data.qpos, dtype=float).copy()
    sim1 = float(sim.data.time)
    env.close()
    nq = int(q0.shape[0])
    dq = float(np.abs(q1 - q0).max()) if nq else 0.0
    try:
        import robosuite  # noqa: PLC0415
        rs = getattr(robosuite, "__version__", "")
    except Exception:  # noqa: BLE001
        rs = ""
    import robocasa as rc  # noqa: PLC0415
    return {
        "schema": "simpraxis.rsi_s2h.robocasa_probe.v1",
        "task": task, "steps_requested": steps, "steps_done": len(rewards),
        "create_s": round(create_s, 3),
        "sim_time_start": sim0, "sim_time_end": sim1,
        "sim_advanced": bool(sim1 > sim0),
        "nq": nq, "max_abs_dq": round(dq, 6),
        "qpos_changed": bool(dq > 0),
        "reward_sum": round(float(sum(rewards)), 6),
        "action_dim": action_dim,
        "obs_keys": sorted(obs.keys())[:8] if isinstance(obs, dict) else None,
        "versions": {"python": platform.python_version(),
                     "mujoco": getattr(mujoco, "__version__", ""),
                     "robosuite": rs,
                     "robocasa": getattr(rc, "__version__", "0.0.0-dev"),
                     "numpy": np.__version__},
        "robocasa_git": _git_sha(Path(rc.__file__).resolve().parents[1]),
        "env": {"MUJOCO_GL": os.environ.get("MUJOCO_GL", ""),
                "host": platform.platform()},
        "ok": bool(sim1 > sim0 and dq > 0 and len(rewards) == steps),
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T1-5 RoboCasa 安装探针（A4）")
    ap.add_argument("--out", default="")
    ap.add_argument("--task", default="robocasa/PickPlaceCounterToCabinet")
    ap.add_argument("--steps", type=int, default=10)
    args = ap.parse_args(argv)
    out = probe(args.task, args.steps)
    txt = json.dumps(out, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(txt, encoding="utf-8")
    print(txt)
    return 0 if out["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
