#!/usr/bin/env python3
"""D1 宿主参考实现：ManiSkill 离轴向推箱（新验证目标，非 KB 交付件）。

与 KB ``track1_tools/01_maniskill_pushcube`` 的差异（reference_derivation）：
* KB 目标在机器人正前方（+x），推面固定朝 x；本实例目标在**任意离轴方向**，
  参考实现必须按 cube→goal 方向解算 yaw 并旋转夹爪，属于新的方向泛化验证目标；
* 结果契约给出 ``dist_to_goal_m`` / ``obj_end_xy``，隐藏变体改变目标方位与块初始位，
  物理期望随之改变（不是只改质量/推速）。

本文件只作**宿主参考预检**与隐藏变体对照；actor 交付件必须自行从任务书写出，
不得复制本文件。运行于 ManiSkill/SAPIEN 容器或宿主 venv，零 LLM。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time


def _quat_mul(a, b):
    w1, x1, y1, z1 = [float(v) for v in a]
    w2, x2, y2, z2 = [float(v) for v in b]
    return [w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
            w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
            w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
            w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2]


def run(*, seed: int, goal_y: float, goal_x: float, cube_x: float, cube_y: float,
        hold_steps: int, reach: float, push_gap: float) -> dict:
    import gymnasium as gym
    import mani_skill  # noqa: F401
    import numpy as np
    import sapien
    from mani_skill.examples.motionplanning.panda.motionplanner import (
        PandaArmMotionPlanningSolver,
    )

    env = gym.make("PushCube-v1", obs_mode="none", control_mode="pd_joint_pos",
                   render_mode=None, max_episode_steps=None)
    base = env.unwrapped
    env.reset(seed=seed)

    def p(x):
        arr = np.asarray(x.detach().cpu() if hasattr(x, "detach") else x,
                         dtype=float).reshape(-1)
        return arr

    # 新实例：块与目标都放到离轴位置（写死 +x 的解法会失败）
    cube0 = p(base.obj.pose.sp.p)
    base.obj.set_pose(sapien.Pose(p=[cube_x, cube_y, float(cube0[2])]))
    gz = float(p(base.goal_region.pose.sp.p)[2])
    base.goal_region.set_pose(sapien.Pose(p=[goal_x, goal_y, gz]))
    env.step(env.action_space.sample() * 0)   # 让物理状态跟上 set_pose

    cube = p(base.obj.pose.sp.p)
    goal = np.array([goal_x, goal_y], dtype=float)
    d = goal - cube[:2]
    n = float(np.linalg.norm(d))
    assert n > 1e-6, "目标与块重合，实例非法"
    u = d / n
    yaw = math.atan2(float(u[1]), float(u[0]))

    q0 = p(base.agent.tcp.pose.sp.q)
    qz = [math.cos(yaw / 2.0), 0.0, 0.0, math.sin(yaw / 2.0)]
    q = _quat_mul(qz, q0)   # 世界系 yaw：局部 +x 推面转到 u 方向

    class Wrap(gym.Wrapper):
        last_action = None

        def step(self, action):
            self.last_action = action
            return self.env.step(action)

    wrapped = Wrap(env)
    planner = PandaArmMotionPlanningSolver(
        wrapped, debug=False, vis=False, base_pose=base.agent.robot.pose,
        visualize_target_grasp_pose=False, print_env_info=False)
    planner.close_gripper()

    z = float(cube[2])
    reach_p = cube[:2] - u * reach
    push_p = goal + u * push_gap   # 推过目标中心，确保块进入目标
    t0 = time.perf_counter()
    rc1 = planner.move_to_pose_with_screw(
        sapien.Pose(p=[float(reach_p[0]), float(reach_p[1]), z], q=q))
    rc2 = planner.move_to_pose_with_screw(
        sapien.Pose(p=[float(push_p[0]), float(push_p[1]), z], q=q))
    def _ok(rc) -> bool:
        if isinstance(rc, (tuple, list)):
            return bool(rc) and rc[0] != -1
        return rc != -1

    assert _ok(rc1) and _ok(rc2), f"运动规划失败 rc1={rc1!r} rc2={rc2!r}"
    hold = wrapped.last_action
    assert hold is not None
    for _ in range(int(hold_steps)):
        wrapped.step(hold)
    wall = time.perf_counter() - t0

    end = p(base.obj.pose.sp.p)
    dist = float(np.linalg.norm(end[:2] - goal))
    # 接触/真实步进诊断：用 env 内部步数
    steps = int(getattr(base, "_elapsed_steps", 0) or 0)
    return {"seed": seed, "goal_xy": [float(goal_x), float(goal_y)],
            "cube_init_xy": [float(cube_x), float(cube_y)],
            "obj_end_xy": [float(end[0]), float(end[1])],
            "obj_end_z": float(end[2]),
            "dist_to_goal_m": round(dist, 6),
            "hold_steps": int(hold_steps), "steps": steps,
            "plan_ok": [_ok(rc1), _ok(rc2)],
            "wall_s": round(wall, 3)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--goal-x", type=float, default=0.20)
    ap.add_argument("--goal-y", type=float, default=0.10)
    ap.add_argument("--cube-x", type=float, default=0.02)
    ap.add_argument("--cube-y", type=float, default=-0.02)
    ap.add_argument("--hold-steps", type=int, default=80)
    ap.add_argument("--reach", type=float, default=0.05)
    ap.add_argument("--push-gap", type=float, default=0.04)
    args = ap.parse_args(argv)
    out = run(seed=args.seed, goal_x=args.goal_x, goal_y=args.goal_y,
              cube_x=args.cube_x, cube_y=args.cube_y, hold_steps=args.hold_steps,
              reach=args.reach, push_gap=args.push_gap)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
