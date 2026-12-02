#!/usr/bin/env python3
"""D1 宿主验收器自检（零 LLM）：用参考实现造一个合规复现包并跑完整验收链。

目的：在首个付费会话之前证明 `_verify`（官方/隐藏/复跑/指纹/manifest）可用；
本自检包由宿主参考实现生成，**不得**进入 actor 工作区。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_r2_calibration_evidence_dir)
from orchestrator.track.session_runner import TrackContainer  # noqa: E402
from scripts.track.r2 import run_baseline_d1 as RB  # noqa: E402

SCRIPT = r'''#!/usr/bin/env python3
import argparse, json, os, sys
import numpy as np
import gymnasium as gym, sapien, mujoco, mani_skill
from mani_skill.examples.motionplanning.panda.motionplanner import PandaArmMotionPlanningSolver
from mani_skill.examples.motionplanning.base_motionplanner.utils import (
    compute_grasp_info_by_obb, get_actor_obb)
import importlib.metadata as md

ap = argparse.ArgumentParser()
for k in ("out-dir", "run-id"):
    ap.add_argument(f"--{k}", required=True)
for k in ("cube-x", "cube-y", "goal-x", "goal-y", "goal-z"):
    ap.add_argument(f"--{k}", type=float, required=True)
ap.add_argument("--seed", type=int, default=0)
a = ap.parse_args()

env = gym.make("PickCube-v1", obs_mode="none", control_mode="pd_joint_pos",
               render_mode=None, max_episode_steps=None)
base = env.unwrapped
env.reset(seed=a.seed)
base.cube.set_pose(sapien.Pose(p=[a.cube_x, a.cube_y, 0.02]))
base.goal_site.set_pose(sapien.Pose(p=[a.goal_x, a.goal_y, a.goal_z]))
env.step(env.action_space.sample() * 0)
planner = PandaArmMotionPlanningSolver(env, debug=False, vis=False,
    base_pose=base.agent.robot.pose, visualize_target_grasp_pose=False,
    print_env_info=False)
obb = get_actor_obb(base.cube)
approaching = np.array([0, 0, -1])
closing = base.agent.tcp.pose.to_transformation_matrix()[0, :3, 1].cpu().numpy()
gi = compute_grasp_info_by_obb(obb, approaching=approaching,
                               target_closing=closing, depth=0.025)
grasp = base.agent.build_grasp_pose(approaching, gi["closing"], base.cube.pose.sp.p)
planner.move_to_pose_with_screw(grasp * sapien.Pose([0, 0, -0.05]))
planner.move_to_pose_with_screw(grasp)
planner.close_gripper()
planner.move_to_pose_with_screw(
    sapien.Pose(p=[a.goal_x, a.goal_y, a.goal_z], q=grasp.q))
planner.open_gripper()
at_release = np.asarray(base.cube.pose.sp.p).reshape(-1).copy()
settle = 120
zero = base.action_space.sample() * 0
for _ in range(settle):
    base.step(zero)
end = np.asarray(base.cube.pose.sp.p).reshape(-1)
drift = float(np.linalg.norm(end - at_release))
planner.close()
goal = np.array([a.goal_x, a.goal_y, a.goal_z])
dist = float(np.linalg.norm(end - goal))
os.makedirs(a.out_dir, exist_ok=True)
doc = {"schema": "simpraxis.r2.d1_results.v1",
       "obj_end_xyz": [float(end[0]), float(end[1]), float(end[2])],
       "dist_to_goal_m": dist, "success": bool(dist <= 0.02),
       "released": True, "settle_steps": settle, "free_drift_m": drift,
       "steps": int(getattr(base, "_elapsed_steps", 0) or 0),
       "metrics": {"end_x": float(end[0]), "end_y": float(end[1]),
                   "end_z": float(end[2]), "free_drift_m": drift,
                   "dist_to_goal_m": dist},
       "env": {"python": sys.version.split()[0],
               "mani_skill": md.version("mani_skill"),
               "sapien": md.version("sapien"),
               "mujoco": md.version("mujoco"),
               "numpy": md.version("numpy")}}
with open(os.path.join(a.out_dir, "results.json"), "w") as fh:
    json.dump(doc, fh, indent=2)
print(json.dumps(doc))
'''


def main(argv: "list[str] | None" = None) -> int:
    del argv
    root = ensure_private_dir(rsi_r2_calibration_evidence_dir() / "d1_wiring",
                              mode=0o700)
    pack = root / "pack"
    if pack.exists():
        shutil.rmtree(pack)
    pack.mkdir(parents=True)
    entry = pack / "lift_cube.py"
    entry.write_text(SCRIPT, encoding="utf-8")
    sha = hashlib.sha256(entry.read_bytes()).hexdigest()
    (pack / "README.md").write_text("# D1 wiring self-test pack\n", encoding="utf-8")
    (pack / "manifest.yaml").write_text(
        ("schema: simpraxis.solution_manifest.v1\n"
         "solution_id: track1_tools/05_maniskill_pick\n"
         "files:\n"
         f"  lift_cube.py: {{sha256: \"{sha}\", path: \"lift_cube.py\"}}\n"
         "  README.md: {sha256: \"%s\", path: \"README.md\"}\n"
         % hashlib.sha256((pack / "README.md").read_bytes()).hexdigest()),
        encoding="utf-8")
    os.chmod(root, 0o777)
    c = TrackContainer(name="simpraxis-r2-D1-wiring", project_root=root,
                       image=RB.IMAGE, network="none", install_apt_proxy=False,
                       gpus=True).up()
    try:
        out = RB._verify(root, c, pack, 0)
    finally:
        c.down()
    (root / "wiring_result.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": bool(out.get("ok")),
                      "problems": out.get("problems"),
                      "verdict": (out.get("verdict") or {}).get("reasons")},
                     ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
