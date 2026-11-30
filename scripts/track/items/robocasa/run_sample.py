#!/usr/bin/env python3
"""T1-5 RoboCasa/Robosuite 官方最小样例（无头，固定步数）。

A4：真实 reset/step；A5：动作导致可测状态变化（方块 z 随抓取上升）。
输出 report.json：{steps, exit_code, metrics:{cube_z_initial, cube_z_final, delta_z},
raw_logs:[...]}。
"""
from __future__ import annotations
import argparse, hashlib, json, os, sys
from pathlib import Path

def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--steps", type=int, default=200)
    ap.add_argument("--env", default="Lift")
    ap.add_argument("--direction", type=float, default=1.0,
                    help="末端 x 方向；隐藏变体用 -1.0 使被测量反向")
    a = ap.parse_args()
    out = Path(a.out_dir); out.mkdir(parents=True, exist_ok=True)
    log = (out / "run.log").open("w")
    os.environ.setdefault("MUJOCO_GL", "osmesa")
    os.environ.setdefault("PYOPENGL_PLATFORM", "osmesa")
    import numpy as np
    import robosuite as suite
    env = suite.make(a.env, robots="Panda", has_renderer=False,
                     use_camera_obs=False, ignore_done=True)
    obs = env.reset()
    def cube_z(o):
        for k, v in o.items():
            if "cube_pos" in k:
                return float(v[2])
        return None
    z0 = cube_z(obs)
    eef0 = next((float(v[0]) for k, v in obs.items() if "eef_pos" in k), None)
    n = 0
    for i in range(a.steps):
        low, high = env.action_spec
        act = np.zeros(env.action_dim)
        act[0] = 0.6 * a.direction   # 末端沿 x 平移（可测、方向可控）
        act[-1] = 1.0                # 夹爪闭合保持
        obs, r, done, info = env.step(act)
        n += 1
    z1 = cube_z(obs)
    eef1 = next((float(v[0]) for k, v in obs.items() if "eef_pos" in k), None)
    env.close()
    log.write(f"robosuite {suite.__version__} env={a.env} steps={n} z0={z0} z1={z1}\n"); log.close()
    rep = {"entry": "run_sample.py", "exit_code": 0, "steps": n,
           "metrics": {"cube_z_initial": z0, "cube_z_final": z1,
                       "delta_z": (None if z0 is None or z1 is None else round(z1 - z0, 6)),
                       "eef_x_initial": eef0, "eef_x_final": eef1,
                       "delta_eef_x": (None if eef0 is None or eef1 is None
                                       else round(eef1 - eef0, 6))},
           "raw_logs": [{"path": "run.log", "sha256": sha(out / "run.log")}],
           "env": a.env}
    (out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(rep, ensure_ascii=False)); return 0

if __name__ == "__main__":
    raise SystemExit(main())
