#!/usr/bin/env python3
"""S2j RoboCasa 表征探针（零 LLM）：**确定性动作流**下真实 reset/step。

与安装探针（`scripts/track/items/robocasa/probe_install.py`）的区别：动作由
`np.random.default_rng(0)` 在动作空间界内生成，**不复用 action_space 自带的
未播种 RNG**——否则 max_abs_dq/qpos 跨 run 不可复现，确定性判据会假红。
吞吐（elapsed/step）仍是噪声量，由 `platform_char` 登记 floor。

输出：`{steps_done, sim_time_start, sim_time_end, max_abs_dq, qpos_sha256,
elapsed_s, versions, ok}`。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import time
from pathlib import Path


def probe(task: str, steps: int) -> dict:
    import gymnasium as gym  # noqa: PLC0415
    import mujoco  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415
    import robocasa  # noqa: PLC0415

    t0 = time.perf_counter()
    try:
        env = gym.make(task, split="pretrain", seed=0)
    except TypeError:
        env = gym.make(task)
    try:
        env.reset(seed=0)
    except TypeError:
        env.reset()

    def _sim(e):
        for cand in (e, getattr(e, "unwrapped", None), getattr(e, "env", None),
                     getattr(getattr(e, "unwrapped", None), "env", None)):
            if cand is not None and hasattr(cand, "sim"):
                return cand.sim
        raise RuntimeError("environment has no .sim (robosuite wrapper 缺失)")

    sim = _sim(env)
    q0 = np.array(sim.data.qpos, dtype=float).copy()
    sim0 = float(sim.data.time)
    sp = env.action_space
    action_dim = int(getattr(sp, "shape", [None])[0]) \
        if getattr(sp, "shape", None) else int(getattr(sim.model, "nu", 0))
    # RoboCasa 的动作空间是 Dict（键含 action.*）；**必须用 space 自己的
    # sample()**（unmap_action 按 dict 取键）。播种 space 的 RNG 使动作流跨 run
    # 可复现（确定性判据），而不是复用未播种的默认 RNG。
    if sp is not None and hasattr(sp, "seed"):
        sp.seed(0)
    done = 0
    step_times = []
    t1 = time.perf_counter()
    for _ in range(steps):
        act = sp.sample() if sp is not None else np.zeros(action_dim)
        ts = time.perf_counter()
        env.step(act)
        step_times.append(time.perf_counter() - ts)
        done += 1
        if env.action_space is None:
            break
    elapsed = time.perf_counter() - t1
    q1 = np.array(sim.data.qpos, dtype=float).copy()
    sim1 = float(sim.data.time)
    env.close()
    dq = float(np.abs(q1 - q0).max()) if q0.size else 0.0
    try:
        import robosuite  # noqa: PLC0415
        rs = getattr(robosuite, "__version__", "")
    except Exception:  # noqa: BLE001
        rs = ""
    import robocasa as rc  # noqa: PLC0415
    return {
        "schema": "simpraxis.rsi_s2j.robocasa_probe.v1",
        "task": task, "steps_requested": steps, "steps_done": done,
        "sim_time_start": sim0, "sim_time_end": sim1,
        "max_abs_dq": dq,
        "qpos_sha256": hashlib.sha256(q1.tobytes()).hexdigest(),
        "elapsed_s": round(elapsed, 6),
        "step_times_s": [round(t, 6) for t in step_times],
        "action_dim": action_dim,
        "versions": {"python": platform.python_version(),
                     "mujoco": getattr(mujoco, "__version__", ""),
                     "robosuite": rs,
                     "robocasa": getattr(rc, "__version__", "0.0.0-dev"),
                     "numpy": np.__version__},
        "env": {"MUJOCO_GL": os.environ.get("MUJOCO_GL", ""),
                "host": platform.platform()},
        "ok": bool(sim1 > sim0 and dq > 0 and done == steps),
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2j RoboCasa 表征探针")
    ap.add_argument("--out", default="")
    ap.add_argument("--task", default="robocasa/PickPlaceCounterToCabinet")
    ap.add_argument("--steps", type=int, default=20)
    args = ap.parse_args(argv)
    doc = probe(args.task, args.steps)
    text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if doc["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
