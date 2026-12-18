#!/usr/bin/env python3
"""RSI-S2-R2 干净 Isaac Sim 6.2/Isaac Lab 3 物理回放（E1/N8）。

在 Lab 3 SimulationContext（dt=1/240，全新进程）中生成 twin.usdz，步进 300 步：
- 刚体状态 finite 且重力沉降有界（位移/速度有界）；
- 有 drive 的关节（螺纹瓶盖 revolute、齿轮 revolute、抽屉 prismatic）跟踪目标误差 <=0.05
  （revolute rad / prismatic m）；
输出 runs/stage2/<name>/physics_replay.json。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SCRIPTS = Path("/mnt/assets/simpraxis/rsi_s2r2/upstream/real2worlds2real/real2sim/scripts")
sys.path.insert(0, str(_SCRIPTS))
from isaac_physx_compat import runtime  # noqa: E402

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--usdz", required=True)
parser.add_argument("--out", required=True)
parser.add_argument("--meta", default="")
parser.add_argument("--steps", type=int, default=300)
parser.add_argument("--dt", type=float, default=1.0 / 240.0)
runtime.add_launcher_args(parser)
args = parser.parse_args()
runtime.prepare(args)


def main():
    payload = {"steps": args.steps, "dt": args.dt}
    with runtime.launch(args) as physics:
        import isaaclab.sim as sim_utils
        from isaaclab.sim import SimulationContext
        from isaaclab.assets import RigidObject, RigidObjectCfg, Articulation, ArticulationCfg
        import torch

        sim = SimulationContext(runtime.simulation_cfg(physics, dt=args.dt, device="cuda:0"))
        cfg = sim_utils.UsdFileCfg(usd_path=args.usdz)
        cfg.func("/World/Twin", cfg)

        if args.meta and Path(args.meta).is_file():
            meta = json.loads(Path(args.meta).read_text(encoding="utf-8"))
            # meta object paths are authored paths inside the USD; spawned under /World/Twin
            def _spawned(path: str) -> str:
                path = str(path)
                if path.startswith("/World/"):
                    path = path[len("/World"):]
                return "/World/Twin" + path
            rigid_cfg = {k: _spawned(v["path"]) for k, v in meta.get("objects", {}).items()}
        else:
            rigid_cfg = {
                "can": "/World/Twin/objects/can/geom",
                "box_2": "/World/Twin/objects/box_2/geom",
                "box": "/World/Twin/objects/box/geom",
            }
        rigids = {}
        for k, v in rigid_cfg.items():
            try:
                rigids[k] = RigidObject(RigidObjectCfg(prim_path=v, spawn=None))
            except Exception as exc:  # noqa: BLE001
                payload.setdefault("asset_creation_errors", {})[v] = repr(exc)

        art_cfg = {
            "threaded_cap": ("/World/Twin/mechanisms/cap_rig/threaded_cap", 30.0, 50.0, 5.0, 50.0),
            "gear_train": ("/World/Twin/mechanisms/gear_rig/gear_train", [45.0, -45.0], 20.0, 2.0, 20.0),
            "drawer": ("/World/Twin/mechanisms/drawer_rig/drawer", 0.08, 100.0, 10.0, 50.0),
        }
        arts = {}
        for name, (prim_path, _target, stiff, damp, effort) in art_cfg.items():
            if prim_path in arts:
                continue
            try:
                arts[prim_path] = Articulation(ArticulationCfg(
                    prim_path=prim_path, spawn=None,
                    actuators={"a": runtime.actuator_cfg(
                        joint_names_expr=[".*"], stiffness=stiff, damping=damp, joint_effort_limit=effort)},
                ))
            except Exception as exc:  # noqa: BLE001
                payload.setdefault("asset_creation_errors", {})[prim_path] = repr(exc)

        sim.reset()
        for obj in list(rigids.values()) + list(arts.values()):
            obj.update(args.dt)

        def pose3(obj):
            return [float(v) for v in runtime.pose_xyzw(obj.data.root_link_pose_w)[0, :3].tolist()]

        start = {k: pose3(o) for k, o in rigids.items()}
        # joint targets: convert deg -> rad for revolute, m for prismatic
        targets = {}
        joint_targets = {}
        for name, (prim_path, target, _s, _d, _e) in art_cfg.items():
            if prim_path not in arts:
                continue
            art = arts[prim_path]
            n = int(runtime.tensor(art.data.joint_pos).shape[-1])
            if name == "gear_train":
                vals = [float(v) * (torch.pi / 180.0) for v in target]
                vals = (vals + [0.0] * n)[:n]
                tgt = torch.tensor([vals], dtype=runtime.tensor(art.data.joint_pos).dtype,
                                   device=runtime.tensor(art.data.joint_pos).device)
                joint_targets["gear_0"] = vals[0]
                joint_targets["gear_1"] = vals[1] if n > 1 else None
                targets["gear_train"] = (prim_path, tgt)
            elif name == "threaded_cap":
                val = float(target) * (torch.pi / 180.0)
                tgt = torch.full_like(runtime.tensor(art.data.joint_pos), val)
                joint_targets["threaded_cap"] = val
                targets[name] = (prim_path, tgt)
            else:
                val = float(target)
                tgt = torch.full_like(runtime.tensor(art.data.joint_pos), val)
                joint_targets["drawer"] = val
                targets[name] = (prim_path, tgt)

        finite = True
        for _ in range(args.steps):
            for tp, tgt in targets.values():
                runtime.set_position(arts[tp], tgt)
                arts[tp].write_data_to_sim()
            sim.step()
            for o in rigids.values():
                o.update(args.dt)
            for a in arts.values():
                a.update(args.dt)
            for k, o in rigids.items():
                p = runtime.pose_xyzw(o.data.root_link_pose_w)
                if not bool(torch.isfinite(p).all()):
                    finite = False
            for a in arts.values():
                if not bool(torch.isfinite(runtime.tensor(a.data.joint_pos)).all()):
                    finite = False

        end = {k: pose3(o) for k, o in rigids.items()}
        rigid_out = {}
        bounded = True
        for k, o in rigids.items():
            disp = float(sum((a - b) ** 2 for a, b in zip(end[k], start[k])) ** 0.5)
            vel = runtime.tensor(o.data.root_link_vel_w)[0, :3]
            speed = float(vel.norm().item()) if hasattr(vel, "norm") else float((vel ** 2).sum() ** 0.5)
            ok = bool(disp < 0.5 and speed < 0.5 and end[k][2] > -0.1)
            bounded = bounded and ok
            rigid_out[k] = {"start": start[k], "end": end[k], "displacement_m": disp,
                            "final_speed_m_s": speed, "bounded": ok}

        joint_out = {}
        max_err = 0.0
        all_track = True
        for tp, art in arts.items():
            pos = runtime.tensor(art.data.joint_pos)
            if tp.endswith("gear_train"):
                pairs = [("gear_0", 0), ("gear_1", 1)]
            elif tp.endswith("threaded_cap"):
                pairs = [("threaded_cap", 0)]
            else:
                pairs = [("drawer", 0)]
            for name, idx in pairs:
                if idx >= pos.shape[-1] or joint_targets.get(name) is None:
                    continue
                val = float(joint_targets[name])
                got = float(pos[0, idx].item())
                err = abs(got - val)
                max_err = max(max_err, err)
                ok = err <= 0.05
                all_track = all_track and ok
                joint_out[name] = {"target": val, "final": got, "error": err,
                                   "unit": "rad" if name != "drawer" else "m", "pass": ok}

        checks = {
            "replay_states_finite": bool(finite),
            "gravity_settle_bounded": bool(bounded),
            "joint_track_ok": bool(all_track),
        }
        payload.update({
            "schema": "simpraxis.s2r2.isaac_physics_replay.v1",
            "engine": "Isaac Sim 6.2 / Isaac Lab 3",
            "rigid_objects": rigid_out,
            "joints": joint_out,
            "max_joint_track_err": max_err,
            "checks": checks,
            "all_pass": all(checks.values()),
            "note": "Stability/Penetration 的 Appendix D 权威读数由 PyBullet 300 步@240Hz 给出（N11）；本回放仅作 1-D 打开/物理回放断言。",
        })
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"all_pass": payload["all_pass"], "checks": checks,
                          "max_joint_track_err": max_err}, ensure_ascii=False))
        runtime.stop(sim)


if __name__ == "__main__":
    main()
