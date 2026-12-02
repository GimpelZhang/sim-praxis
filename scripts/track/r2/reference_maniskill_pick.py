#!/usr/bin/env python3
"""D1 宿主参考实现：ManiSkill **抓取-提举**新实例（新验证目标，非 KB 交付件）。

reference_derivation（写入预检件）：
* KB ``track1_tools/01_maniskill_pushcube`` 只做**推动**且目标在 +x 固定轴；
* 本实例改为 **PickCube 抓取-提举**：块在离轴位置，目标高度与水平位由实例参数给定，
  验证目标是「按给定目标位完成抓取-提举，并让块末态位于目标位」——推动型解法
  （固定 +x 直推）无法通过；隐藏变体改变块初始位与目标高度，物理期望随之改变。
* 本文件只作宿主参考预检/隐藏变体对照；actor 交付件必须自行从任务书写出。

零 LLM；运行于 ManiSkill/SAPIEN（容器或宿主 venv）。
"""
from __future__ import annotations

import argparse
import json
import os
import time


def run(*, seed: int, cube_xy: "tuple[float, float]", goal_xyz: "tuple[float, float, float]",
        cube_z: float) -> dict:
    import gymnasium as gym
    import mani_skill  # noqa: F401
    import numpy as np
    import sapien
    from mani_skill.examples.motionplanning.panda.motionplanner import (
        PandaArmMotionPlanningSolver,
    )
    from mani_skill.examples.motionplanning.base_motionplanner.utils import (
        compute_grasp_info_by_obb, get_actor_obb,
    )

    env = gym.make("PickCube-v1", obs_mode="none", control_mode="pd_joint_pos",
                   render_mode=None, max_episode_steps=None)
    base = env.unwrapped
    env.reset(seed=seed)

    def p(x):
        return np.asarray(x.detach().cpu() if hasattr(x, "detach") else x,
                          dtype=float).reshape(-1)

    base.cube.set_pose(sapien.Pose(p=[float(cube_xy[0]), float(cube_xy[1]), cube_z]))
    base.goal_site.set_pose(sapien.Pose(p=[float(goal_xyz[0]), float(goal_xyz[1]),
                                           float(goal_xyz[2])]))
    env.step(env.action_space.sample() * 0)

    planner = PandaArmMotionPlanningSolver(
        env, debug=False, vis=False, base_pose=base.agent.robot.pose,
        visualize_target_grasp_pose=False, print_env_info=False)
    FINGER_LENGTH = 0.025
    obb = get_actor_obb(base.cube)
    approaching = np.array([0, 0, -1])
    target_closing = base.agent.tcp.pose.to_transformation_matrix()[0, :3, 1].cpu().numpy()
    grasp_info = compute_grasp_info_by_obb(obb, approaching=approaching,
                                           target_closing=target_closing,
                                           depth=FINGER_LENGTH)
    grasp_pose = base.agent.build_grasp_pose(approaching, grasp_info["closing"],
                                             base.cube.pose.sp.p)
    t0 = time.perf_counter()
    planner.move_to_pose_with_screw(grasp_pose * sapien.Pose([0, 0, -0.05]))
    planner.move_to_pose_with_screw(grasp_pose)
    planner.close_gripper()
    goal_pose = sapien.Pose(p=[float(goal_xyz[0]), float(goal_xyz[1]),
                               float(goal_xyz[2])], q=grasp_pose.q)
    res = planner.move_to_pose_with_screw(goal_pose)
    planner.open_gripper()
    at_release = p(base.cube.pose.sp.p)
    settle_steps = 120
    zero = base.action_space.sample() * 0
    for _ in range(settle_steps):
        base.step(zero)
    wall = time.perf_counter() - t0
    end = p(base.cube.pose.sp.p)
    free_drift = float(np.linalg.norm(end - at_release))
    planner.close()
    dist = float(np.linalg.norm(end[:3] - np.asarray(goal_xyz, dtype=float)))
    return {"seed": seed,
            "cube_init_xyz": [float(cube_xy[0]), float(cube_xy[1]), float(cube_z)],
            "goal_xyz": [float(v) for v in goal_xyz],
            "obj_end_xyz": [float(end[0]), float(end[1]), float(end[2])],
            "dist_to_goal_m": round(dist, 6),
            "lift_m": round(float(end[2]) - float(cube_z), 6),
            "success": bool(float(np.linalg.norm(end[:2] - np.asarray(goal_xyz)[:2]))
                            <= 0.02 and abs(float(end[2]) - float(goal_xyz[2])) <= 0.01),
            "released": True, "settle_steps": settle_steps,
            "free_drift_m": round(free_drift, 6),
            "metrics": {"end_x": float(end[0]), "end_y": float(end[1]),
                        "end_z": float(end[2]),
                        "free_drift_m": round(free_drift, 6)},
            "wall_s": round(wall, 3)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--cube-x", type=float, default=0.05)
    ap.add_argument("--cube-y", type=float, default=-0.05)
    ap.add_argument("--cube-z", type=float, default=0.02)
    ap.add_argument("--goal-x", type=float, default=0.05)
    ap.add_argument("--goal-y", type=float, default=-0.05)
    ap.add_argument("--goal-z", type=float, default=0.10)
    args = ap.parse_args(argv)
    out = run(seed=args.seed, cube_xy=(args.cube_x, args.cube_y),
              goal_xyz=(args.goal_x, args.goal_y, args.goal_z), cube_z=args.cube_z)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
