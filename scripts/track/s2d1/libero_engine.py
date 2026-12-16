#!/usr/bin/env python3
"""RSI-S2D1 LIBERO 冻结评测 worker（主战场）。

协议与 S2B1 libero_variant T1-BATCH 同构：OpenVLA-libero-spatial 贪心前向、
20Hz OSC_POSE、10 wait steps、300 步帽、medium 随机化、四层验收
（env_success ∧ displacement ∧ pose ∧ penetration ∧ steps）。
H_0 = harness_h0 透传 Controller；H_k = 候选 harness（变异面仅 harness/）。

用法（由 eval_run.py 以 simpraxis-vla 解释器拉起）：
  python -m scripts.track.s2d1.libero_engine \
    --harness DIR --manifest PATH --units u1,u2 --trial 0 \
    --out-dir DIR --frames-root DIR [--resume]
"""
from __future__ import annotations

import os

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
for _p in (
    _REPO,
    "/mnt/artifacts/simpraxis/rsi_s2b1/evidence/baseline/libero_variant/sessions/T1-BATCH/a1-05ede3/deps",
    "/mnt/assets/simpraxis/tours/LIBERO_tour",
):
    if _p not in os.environ.get("PYTHONPATH", "").split(os.pathsep):
        pass
os.environ.setdefault("MUJOCO_GL", "egl")
os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
os.environ.setdefault(
    "LIBERO_CONFIG_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "libero_config"))

import argparse  # noqa: E402
import hashlib  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import torch  # noqa: E402

from scripts.track.s2d1 import harness_api as HA  # noqa: E402
from scripts.track.s2d1 import libero_policy as LP  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402

DUMMY_ACTION = [0, 0, 0, 0, 0, 0, -1]
MODEL_IMAGE_SIZE = 224
PROMPT_TEMPLATE = "In: What action should the robot take to {instruction}?\nOut:"


# ---------------------------------------------------------------------------
# 冻结适配器（S2B1 同构）
# ---------------------------------------------------------------------------

def upright(raw_img: np.ndarray) -> np.ndarray:
    """OpenGL bottom-up → upright RGB (raw[::-1, ::-1])，与官方 LIBERO eval 一致。"""
    return np.ascontiguousarray(np.asarray(raw_img)[::-1, ::-1])


def preprocess_for_vla(upright_rgb: np.ndarray) -> np.ndarray:
    """官方 LIBERO eval 预处理：JPEG round-trip + Lanczos resize 224。"""
    buf = io.BytesIO()
    Image.fromarray(np.asarray(upright_rgb, dtype=np.uint8)).save(buf, format="JPEG")
    pil = Image.open(io.BytesIO(buf.getvalue())).convert("RGB")
    pil = pil.resize((MODEL_IMAGE_SIZE, MODEL_IMAGE_SIZE), Image.LANCZOS)
    return np.asarray(pil, dtype=np.uint8)


def build_prompt(instruction: str) -> str:
    return PROMPT_TEMPLATE.format(instruction=str(instruction).strip().rstrip(".").lower())


class ActionAdapter:
    """OpenVLA 7-D → LIBERO/robosuite OSC_POSE env action（S2B1 同构冻结）。"""

    def __call__(self, action) -> np.ndarray:
        a = np.asarray(action, dtype=np.float32).reshape(-1).copy()
        if a.shape != (7,):
            raise ValueError(f"expected 7-D OpenVLA action, got {a.shape}")
        a[-1] = 2.0 * (a[-1] - 0.0) / (1.0 - 0.0) - 1.0
        a[-1] = np.sign(a[-1])
        a[-1] = -a[-1]
        if not np.all(np.isfinite(a)):
            raise ValueError(f"non-finite adapted action: {a}")
        return a


# ---------------------------------------------------------------------------
# MuJoCo randomisation / penetration（S2B1 scene_lib 同构）
# ---------------------------------------------------------------------------

def _body_id(sim, name: str) -> int:
    for i, n in enumerate(sim.model.body_names):
        if n == name:
            return i
    raise KeyError(f"body {name!r} not found")


def body_index(sim, name: str):
    for i, n in enumerate(sim.model.body_names):
        if n == name:
            return i
    return None


def body_pos(sim, name: str):
    i = body_index(sim, name)
    return None if i is None else [float(x) for x in sim.data.body_xpos[i]]


def _free_joint_adr(sim, body_id: int) -> int:
    import mujoco
    for j in range(sim.model.njnt):
        if (int(sim.model.jnt_bodyid[j]) == body_id
                and int(sim.model.jnt_type[j]) == int(mujoco.mjtJoint.mjJNT_FREE)):
            return int(sim.model.jnt_qposadr[j])
    raise KeyError(f"no free joint on body id {body_id}")


def _quat_mul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return np.array([
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    ], dtype=np.float64)


def apply_scene_randomisation(env, scene: dict, object_body: str) -> dict:
    sim = env.env.sim
    model = sim.model
    data = sim.data
    body_id = _body_id(sim, object_body)
    geom_ids = [gi for gi in range(model.ngeom)
                if int(model.geom_bodyid[gi]) == body_id]
    if not geom_ids:
        raise RuntimeError(f"object body {object_body} has no geoms")
    size_scale = float(scene.get("size_scale", 1.0))
    friction = float(scene.get("friction", 1.0))
    if abs(size_scale - 1.0) > 1e-9:
        model.geom_size[geom_ids] = model.geom_size[geom_ids] * size_scale
        model.geom_pos[geom_ids] = model.geom_pos[geom_ids] * size_scale
        model.body_mass[body_id] = model.body_mass[body_id] * size_scale ** 3
        model.body_inertia[body_id] = model.body_inertia[body_id] * size_scale ** 5
    if abs(friction - 1.0) > 1e-9:
        model.geom_friction[geom_ids] = model.geom_friction[geom_ids] * friction
    adr = _free_joint_adr(sim, body_id)
    qpos = data.qpos
    dx, dy = [float(v) for v in scene.get("xy_m", [0.0, 0.0])]
    yaw = float(scene.get("yaw_rad", 0.0))
    qpos[adr] += dx
    qpos[adr + 1] += dy
    if abs(yaw) > 1e-12:
        q_yaw = np.array([math.cos(yaw / 2.0), 0.0, 0.0, math.sin(yaw / 2.0)])
        q_new = _quat_mul(q_yaw, np.asarray(qpos[adr + 3:adr + 7]))
        q_new /= np.linalg.norm(q_new)
        qpos[adr + 3:adr + 7] = q_new
    sim.forward()
    return {"object_body": object_body, "size_scale": size_scale,
            "friction_multiplier": friction, "xy_m": [dx, dy],
            "yaw_rad": yaw, "n_object_geoms": len(geom_ids)}


def penetration_report(sim, object_body_id: int) -> dict:
    max_all = 0.0
    max_obj = 0.0
    worst = None
    for ci in range(sim.data.ncon):
        c = sim.data.contact[ci]
        depth = -float(c.dist)
        if depth > max_all:
            max_all = depth
            worst = (str(sim.model.geom_names[c.geom1]),
                     str(sim.model.geom_names[c.geom2]),
                     round(float(c.dist), 6))
        b1 = int(sim.model.geom_bodyid[c.geom1])
        b2 = int(sim.model.geom_bodyid[c.geom2])
        if object_body_id in (b1, b2):
            max_obj = max(max_obj, depth)
    return {"max_pen_all": round(max_all, 6), "max_pen_object": round(max_obj, 6),
            "worst_all": worst}


def save_frame(upright_rgb: np.ndarray, path: str) -> None:
    Image.fromarray(np.ascontiguousarray(upright_rgb, dtype=np.uint8)).save(path)


def harness_tree_sha(harness_dir: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(Path(harness_dir).rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(harness_dir))
            h.update(rel.encode("utf-8") + b"\0")
            h.update(hashlib.sha256(p.read_bytes()).hexdigest().encode("ascii"))
            h.update(b"\n")
    return h.hexdigest()


class JsonlLogger:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.fh = open(path, "a", encoding="utf-8")

    def __call__(self, rec: dict) -> None:
        self.fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.fh.flush()

    def close(self) -> None:
        self.fh.close()


def run_scene(*, scene: dict, trial: int, policy: LP.OpenVLAPolicy,
              runtime: HA.HarnessRuntime, out_dir: Path, frames_root: Path,
              adapter: ActionAdapter, verbose: bool = True) -> dict:
    from libero.libero.benchmark import get_benchmark
    from libero.libero.envs import OffScreenRenderEnv

    uid = scene["unit_id"]
    sid = scene["scene_id"]
    summary_path = out_dir / f"{uid}_t{trial}_summary.json"
    log_path = out_dir / f"{uid}_t{trial}.jsonl"
    frames_dir = frames_root / f"{uid}_t{trial}"
    frames_dir.mkdir(parents=True, exist_ok=True)
    log = JsonlLogger(str(log_path))
    t_start = time.time()

    bench = get_benchmark(scene["task_suite"])(task_order_index=0)
    task = bench.get_task(scene["task_id"])
    init_states = bench.get_task_init_states(scene["task_id"])
    idx = int(scene["init_state_index"]) % len(init_states)
    bench_bddl = os.path.abspath(bench.get_task_bddl_file_path(scene["task_id"]))
    if os.path.abspath(scene["bddl_file"]) != bench_bddl:
        raise RuntimeError(f"scene/bddl mismatch: {scene['bddl_file']} vs {bench_bddl}")
    instruction = task.language
    prompt = build_prompt(instruction)

    env = None
    frames: "list[str]" = []
    harness_error = None
    env_error = None
    records: "list[dict]" = []
    max_pen_all = 0.0
    n = 0
    success_env = False
    done = False
    reward = 0.0
    query_gate = HA.QueryGate()

    try:
        env = OffScreenRenderEnv(bddl_file_name=scene["bddl_file"],
                                 camera_heights=256, camera_widths=256)
        env.seed(int(scene["scene_seed"]) % (2 ** 31 - 1))
        env.reset()
        obs = env.set_init_state(init_states[idx])
        applied = apply_scene_randomisation(env, scene, object_body=scene["object_body"])
        log({"event": "scene_start", "unit_id": uid, "scene_id": sid,
             "trial": trial, "scene": scene, "applied_randomisation": applied,
             "instruction": instruction, "prompt": prompt})
        for _ in range(S.NUM_WAIT_STEPS):
            obs, _, _, _ = env.step(DUMMY_ACTION)

        sim = env.env.sim
        obj_name, tgt_name = scene["object_body"], scene["target_body"]
        obj_id = body_index(sim, obj_name)
        if obj_id is None:
            raise RuntimeError(f"object body {obj_name} not found")
        object_pos_init = body_pos(sim, obj_name)
        target_pos = body_pos(sim, tgt_name)
        init_rec = {"object_pos_init": [round(x, 5) for x in object_pos_init],
                    "target_pos": [round(x, 5) for x in target_pos],
                    "max_penetration": 0.0,
                    "trajectory_complete": False,
                    "trajectory_steps": 0}
        log({"event": "initial_state", "step": 0, **init_rec,
             "eef_pos": [round(float(x), 5) for x in obs["robot0_eef_pos"]]})

        # 初始帧（keyframe 0）
        img_upright = upright(obs["agentview_image"])
        wrist_upright = upright(obs["robot0_eye_in_hand_image"])
        save_frame(img_upright, str(frames_dir / "frame_0000.png"))
        frames.append("frame_0000.png")

        controller, pkg = runtime.new_controller()
        raw_holder = {"raw": None, "adapted": None}
        try:
            while n < S.MAX_STEPS:
                step_no = n + 1
                cur_upright = upright(obs["agentview_image"])
                cur_wrist = upright(obs["robot0_eye_in_hand_image"])
                obs_obj = HA.Observation(
                    step=step_no,
                    eef_pos=np.asarray(obs["robot0_eef_pos"], dtype=np.float32),
                    eef_quat=np.asarray(obs["robot0_eef_quat"], dtype=np.float32),
                    gripper_qpos=np.asarray(obs["robot0_gripper_qpos"], dtype=np.float32),
                    image=cur_upright,
                    wrist_image=cur_wrist,
                    instruction=instruction,
                    max_steps=S.MAX_STEPS,
                )
                query_gate.begin_step()
                raw_holder["raw"] = None
                raw_holder["adapted"] = None

                def query(obs_override=None, _step=step_no):
                    query_gate.charge()
                    img = (obs_override.image if obs_override is not None
                           and hasattr(obs_override, "image") else cur_upright)
                    img = np.asarray(img)
                    if img.shape != (256, 256, 3) or img.dtype != np.uint8:
                        raise HA.HarnessError(
                            "BAD_QUERY_IMAGE", f"shape={img.shape} dtype={img.dtype}")
                    processed = preprocess_for_vla(img)
                    pil = Image.fromarray(processed)
                    raw = policy.act(pil, prompt, step=_step)
                    adapted = adapter(raw)
                    raw_holder["raw"] = [round(float(x), 5) for x in raw]
                    raw_holder["adapted"] = [round(float(x), 5) for x in adapted]
                    return adapted

                env_action = runtime.step(controller, obs_obj, query)
                obs, reward, done, _info = env.step(env_action.tolist())[:4]
                n += 1
                success_env = bool(env.check_success())
                done = bool(done)
                pen = penetration_report(sim, obj_id)
                max_pen_all = max(max_pen_all, pen["max_pen_all"])
                opos = body_pos(sim, obj_name)
                rec = {
                    "event": "step_state", "step": n, "unit_id": uid,
                    "object_pos": [round(x, 5) for x in opos],
                    "target_pos": [round(x, 5) for x in target_pos],
                    "eef_pos": [round(float(x), 5) for x in obs["robot0_eef_pos"]],
                    "raw_openvla_action": raw_holder["raw"],
                    "adapted_action": raw_holder["adapted"],
                    "env_action": [round(float(x), 5) for x in env_action],
                    "reward": round(float(reward), 6), "done": done,
                    "env_success": success_env,
                    "dist_to_target": round(float(
                        np.linalg.norm(np.asarray(opos) - np.asarray(target_pos))), 5),
                    "penetration": pen,
                }
                records.append(rec)
                log(rec)
                if step_no in S.FRAME_KEYFRAMES or success_env or done:
                    fn = f"frame_{n:04d}.png"
                    save_frame(upright(obs["agentview_image"]), str(frames_dir / fn))
                    frames.append(fn)
                    fn2 = f"wrist_{n:04d}.png"
                    save_frame(upright(obs["robot0_eye_in_hand_image"]),
                               str(frames_dir / fn2))
                    frames.append(fn2)
                if success_env or done:
                    break
        except HA.HarnessError as exc:
            harness_error = {"code": exc.code, "detail": exc.detail, "step": n}
            log({"event": "harness_error", "step": n, **harness_error})
        finally:
            runtime.close_controller(controller, pkg)

        # final frame
        fn = "frame_final.png"
        save_frame(upright(obs["agentview_image"]), str(frames_dir / fn))
        frames.append(fn)
        fn2 = "wrist_final.png"
        save_frame(upright(obs["robot0_eye_in_hand_image"]), str(frames_dir / fn2))
        frames.append(fn2)

        object_pos_final = body_pos(sim, obj_name)
        disp = float(np.linalg.norm(np.asarray(object_pos_final) - np.asarray(object_pos_init)))
        dist_target = float(np.linalg.norm(np.asarray(object_pos_final) - np.asarray(target_pos)))
        env_success = bool(env.check_success()) if n > 0 else False
        final_pen = penetration_report(sim, obj_id)
        max_pen = max(max_pen_all, final_pen["max_pen_all"])
        checks = {
            "env_success": env_success,
            "displacement_ok": bool(disp >= S.THRESHOLDS["min_displacement"]),
            "pose_ok": bool(dist_target <= S.THRESHOLDS["pose_tolerance"]),
            "penetration_ok": bool(max_pen <= S.THRESHOLDS["max_penetration"]),
            "steps_ok": bool(n >= S.THRESHOLDS["min_trajectory_steps"]),
        }
        trajectory_complete = bool(all(checks.values()) and harness_error is None)
        state_record = {
            "env_success": env_success,
            "max_penetration": round(float(max_pen), 6),
            "object_pos_final": [round(x, 5) for x in object_pos_final],
            "object_pos_init": init_rec["object_pos_init"],
            "target_pos": init_rec["target_pos"],
            "trajectory_complete": trajectory_complete,
            "trajectory_steps": n,
        }
        summary = {
            "schema": "simpraxis.rsi_s2d1.scene_summary.v1",
            "event": "scene_summary",
            "unit_id": uid, "scene_id": sid, "split": scene.get("split"),
            "trial": trial,
            "task_suite": scene["task_suite"], "task_id": scene["task_id"],
            "task_name": scene.get("task_name"), "instruction": instruction,
            "init_state_index": idx,
            "model_id": S.LIBERO_MODEL_ID, "model_path": S.LIBERO_MODEL_PATH,
            "harness_tree_sha256": harness_tree_sha(runtime.src_dir),
            "steps": n, "max_steps": S.MAX_STEPS,
            "num_wait_steps": S.NUM_WAIT_STEPS,
            "query_count": query_gate.total,
            "env_success": env_success, "done": bool(done),
            "final_reward": round(float(reward), 6),
            "object_displacement_m": round(disp, 5),
            "dist_to_target_m": round(dist_target, 5),
            "max_penetration": round(float(max_pen), 6),
            "checks": checks,
            "trajectory_complete": trajectory_complete,
            "success": trajectory_complete,
            "state_record": state_record,
            "harness_error": harness_error,
            "env_error": None,
            "applied_randomisation": applied,
            "wallclock_s": round(time.time() - t_start, 2),
            "frames": frames, "frames_dir": str(frames_dir),
            "log_path": str(log_path),
            "scene": scene,
        }
    except Exception as exc:  # noqa: BLE001 — env/仪器侧异常单独标记
        tb = traceback.format_exc()
        env_error = f"{type(exc).__name__}: {exc}"
        log({"event": "env_error", "error": env_error, "traceback": tb})
        summary = {
            "schema": "simpraxis.rsi_s2d1.scene_summary.v1",
            "event": "scene_summary", "unit_id": uid, "scene_id": sid,
            "split": scene.get("split"), "trial": trial,
            "task_id": scene.get("task_id"), "success": False,
            "env_success": False, "checks": {"env_success": False,
            "displacement_ok": False, "pose_ok": False, "penetration_ok": False,
            "steps_ok": False}, "trajectory_complete": False,
            "state_record": {"env_success": False, "max_penetration": None,
                             "object_pos_final": None, "object_pos_init": None,
                             "target_pos": None, "trajectory_complete": False,
                             "trajectory_steps": 0},
            "harness_error": harness_error, "env_error": env_error,
            "steps": n, "query_count": query_gate.total,
            "harness_tree_sha256": harness_tree_sha(runtime.src_dir),
            "wallclock_s": round(time.time() - t_start, 2),
            "frames": frames, "frames_dir": str(frames_dir),
            "log_path": str(log_path), "scene": scene,
        }
    finally:
        log.close()
        if env is not None:
            try:
                env.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass
    tmp = str(summary_path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, summary_path)
    if verbose:
        print(json.dumps({
            "event": "scene_done", "unit_id": uid, "trial": trial,
            "success": bool(summary.get("success")),
            "steps": summary.get("steps"),
            "query_count": summary.get("query_count"),
            "wall_s": summary.get("wallclock_s"),
            "harness_error": (summary.get("harness_error") or {}).get("code"),
            "env_error": summary.get("env_error"),
        }, ensure_ascii=False), flush=True)
    return summary


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 LIBERO eval worker")
    ap.add_argument("--harness", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--units", default="", help="comma unit_id 子集（默认全部）")
    ap.add_argument("--trial", type=int, required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--frames-root", required=True)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--device", default="cuda:0")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir)
    frames_root = Path(args.frames_root)
    out_dir.mkdir(parents=True, exist_ok=True)
    frames_root.mkdir(parents=True, exist_ok=True)

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    units = list(manifest["units"])
    if args.units:
        want = {x.strip() for x in args.units.split(",") if x.strip()}
        units = [u for u in units if u["unit_id"] in want]
    if not units:
        print(json.dumps({"event": "no_units"}), flush=True)
        return 0

    runtime = HA.HarnessRuntime(args.harness)
    hsha = harness_tree_sha(Path(args.harness))
    todo = []
    for sc in units:
        sp = out_dir / f"{sc['unit_id']}_t{args.trial}_summary.json"
        if args.resume and sp.is_file():
            try:
                old = json.loads(sp.read_text(encoding="utf-8"))
                if (old.get("harness_tree_sha256") == hsha
                        and old.get("trial") == args.trial
                        and not old.get("env_error")):
                    print(json.dumps({"event": "skip", "unit_id": sc["unit_id"]}),
                          flush=True)
                    continue
            except Exception:  # noqa: BLE001
                pass
        todo.append(sc)

    adapter = ActionAdapter()
    if todo:
        policy = LP.OpenVLAPolicy(
            model_path=S.LIBERO_MODEL_PATH, model_id=S.LIBERO_MODEL_ID,
            unnorm_key=S.LIBERO_UNNORM_KEY, device=args.device,
            logger=lambda rec: print(json.dumps(rec, ensure_ascii=False), flush=True))
        for sc in todo:
            run_scene(scene=sc, trial=args.trial, policy=policy, runtime=runtime,
                      out_dir=out_dir, frames_root=frames_root, adapter=adapter)
        # 每 worker 末显存留档
        try:
            used = torch.cuda.memory_allocated() / 1024 ** 2
            print(json.dumps({"event": "worker_done", "vram_alloc_mib": round(used, 1),
                              "units": [s["unit_id"] for s in todo]}), flush=True)
        except Exception:  # noqa: BLE001
            pass
    runtime.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
