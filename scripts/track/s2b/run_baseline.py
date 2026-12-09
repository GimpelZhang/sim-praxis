#!/usr/bin/env python3
"""S2-B1 阶段 4：付费基线执行器（LOCK ready_for_paid 后）。

5 个 D 集任务 × pattern-1→2 全流程（``run_closedloop`` 容器 actor），GPU 串行；
每任务写 ``loop_result.json``（判据写盘守卫）；宿主对批量场景做**逐场景位姿
复算抽样**（design 硬前置：读数不依赖 actor 自报）：

* ≥2 个任务全场景复算（``--full-rerun-tasks`` 可指定），其余抽样前 5 场景；
* 复算与 actor 自报不一致 → loop_result 标 ``host_rerun_divergence=true``，
  按 design 要求先报再解读；
* 供应商停滞 ≥2 任务 → 停基线并报 ``TWO_TASKS_SUPPLIER_STALL``。

用法：
  scripts/track/s2b/run_baseline.py [--task TASK_ID ...] [--dry] [--full-rerun-task TASK_ID ...]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_baseline_evidence_dir, rsi_s2b1_baseline_prereg_dir)
from orchestrator.track import s2i_admission as ADM  # noqa: E402

from scripts.track.s2b import acceptance_state as AS  # noqa: E402
from scripts.track.s2b import failure_taxonomy as FT  # noqa: E402
from scripts.track.s2b import lock_s2b as LOCK  # noqa: E402
from scripts.track.s2b import run_closedloop as RC  # noqa: E402

#: 阶段 4 追加链（不修改 LOCK 冻结的 run_closedloop.py；运行时并入其 CHAINS）。
EXTRA_CHAINS = {
    "maniskill": {
        "key": "maniskill", "platform": "ManiSkill",
        "venv": "/mnt/venvs/simpraxis", "assets": "/mnt/assets/simpraxis",
        "container_image": "sim-praxis/track-base:1",
        "volumes": ["/mnt/venvs/simpraxis:/mnt/venvs/simpraxis:ro",
                    "/mnt/assets/simpraxis:/mnt/assets/simpraxis:ro",
                    f"{RC.WEIGHTS_DIR}:{RC.WEIGHTS_DIR}:rw"],
        "gpus": True, "network": "host",
        "extra_env": {"MUJOCO_GL": "egl",
                      "HF_ENDPOINT": "https://hf-mirror.com",
                      "HF_HOME": f"{RC.WEIGHTS_DIR}/hf",
                      "PYTHONUNBUFFERED": "1"},
        "task_type": "ManiSkill 机械臂抓取/推动到目标区",
    },
    "mujoco": {
        "key": "mujoco", "platform": "MuJoCo",
        "venv": "/mnt/venvs/simpraxis", "assets": "/mnt/assets/simpraxis",
        "container_image": "sim-praxis/track-base:1",
        "volumes": ["/mnt/venvs/simpraxis:/mnt/venvs/simpraxis:ro",
                    "/mnt/assets/simpraxis:/mnt/assets/simpraxis:ro",
                    f"{RC.WEIGHTS_DIR}:{RC.WEIGHTS_DIR}:rw"],
        "gpus": True, "network": "host",
        "extra_env": {"MUJOCO_GL": "egl",
                      "HF_ENDPOINT": "https://hf-mirror.com",
                      "HF_HOME": f"{RC.WEIGHTS_DIR}/hf",
                      "PYTHONUNBUFFERED": "1"},
        "task_type": "MuJoCo 接触推动/抓取闭环",
    },
    "libero": {
        "key": "libero", "platform": "LIBERO",
        "venv": "/mnt/venvs/simpraxis-vla",
        "assets": "/mnt/assets/simpraxis/tours/LIBERO_tour",
        "container_image": "sim-praxis/track-base:1",
        "volumes": ["/mnt/venvs/simpraxis:/mnt/venvs/simpraxis:ro",
                    "/mnt/venvs/simpraxis-vla:/mnt/venvs/simpraxis-vla:ro",
                    "/mnt/assets/simpraxis/tours:/mnt/assets/simpraxis/tours:ro",
                    f"{RC.WEIGHTS_DIR}:{RC.WEIGHTS_DIR}:rw"],
        "gpus": True, "network": "host",
        "extra_env": {"MUJOCO_GL": "egl",
                      "HF_ENDPOINT": "https://hf-mirror.com",
                      "HF_HOME": f"{RC.WEIGHTS_DIR}/hf",
                      "PYTHONUNBUFFERED": "1"},
        "task_type": "LIBERO 任务族抓取-放置闭环",
    },
}
RC.CHAINS.update(EXTRA_CHAINS)

#: 判据写盘守卫锚定键（首写后不得静默翻转）。
ANCHORED = ("first_attempt", "stage_first_failure", "sessions", "tokens",
            "failure_summary", "judge_accuracy", "state",
            "instrument_blocked")


def load_d_set(path: Path | None = None) -> dict:
    p = Path(path or (rsi_s2b1_baseline_prereg_dir() / "d_set.json"))
    return json.loads(p.read_text(encoding="utf-8"))


def summarize_result(task: Mapping[str, Any], result: Mapping[str, Any]) -> dict:
    outcomes = list(result.get("outcomes") or [])
    stages = list(result.get("stages") or [])
    attempts = []
    judge_pairs = []
    repairs = 0
    supplier_blocked = False
    for outcome in outcomes:
        repairs += int(outcome.get("repairs") or 0)
        if outcome.get("failure_class") == "SUPPLIER_STALL":
            supplier_blocked = True
        for att in outcome.get("attempts_detail") or []:
            if att.get("failure_class"):
                attempts.append({"failure_class": att["failure_class"]})
        if outcome.get("judge"):
            judge_pairs.append(outcome["judge"])
    done = all(bool(o.get("ok")) for o in outcomes) and \
        {o.get("stage") for o in outcomes} == set(stages)
    # run_chain 的 failure_summary 已逐 attempt 且含无 attempts_detail 的兜底；
    # 直接复用，避免类别丢失（复核 B 阻断项 1）。
    failure_summary = dict(result.get("failure_summary") or FT.summarize(attempts))
    instrument_blocked = int(failure_summary.get("instrument_count") or 0) > 0
    supplier_quota = bool(result.get("supplier_quota"))
    wall_clock = any(o.get("failure_class") == "WALL_CLOCK_EXCEEDED"
                     for o in outcomes) or bool(
        (failure_summary.get("counts") or {}).get("WALL_CLOCK_EXCEEDED"))
    if done:
        state = "DONE"
    elif instrument_blocked:
        state = "BLOCKED_INSTRUMENT"
    elif wall_clock:
        state = "BLOCKED_WALL_CLOCK"
    elif supplier_blocked:
        state = "BLOCKED_SUPPLIER"
    else:
        state = "FAILED"
    return {
        "schema": "simpraxis.s2b1.loop_result.v1",
        "task_id": task.get("task_id"),
        "chain": task.get("chain"),
        "difficulty_band": task.get("difficulty_band"),
        "state": state,
        "instrument_blocked": instrument_blocked,
        "supplier_quota": supplier_quota,
        "wall_clock": wall_clock,
        "first_attempt": bool(result.get("first_attempt")),
        "stage_first_failure": result.get("stage_first_failure"),
        "sessions": int(result.get("sessions") or 0),
        "tokens": int(result.get("tokens") or 0),
        "cost_usd": result.get("cost_usd"),
        "avoidable_retries": repairs,
        "attempts": attempts,
        "failure_summary": failure_summary,
        "judge_accuracy": AS.judge_accuracy(judge_pairs),
        "outcomes": outcomes,
    }


def _scene_records(response: Mapping[str, Any]) -> "list[dict[str, Any]]":
    for key in ("per_scene", "per_scenario", "scenes"):
        if isinstance(response.get(key), list):
            return [s for s in response[key] if isinstance(s, Mapping)]
    batch = response.get("batch")
    if isinstance(batch, Mapping):
        for key in ("per_scene", "per_scenario", "scenes"):
            if isinstance(batch.get(key), list):
                return [s for s in batch[key] if isinstance(s, Mapping)]
    return []


def _scene_env_success(scene: Mapping[str, Any]) -> "bool | None":
    val = scene.get("env_success")
    if isinstance(val, bool):
        return val
    sr = scene.get("state_record")
    if isinstance(sr, Mapping):
        if isinstance(sr.get("env_success"), bool):
            return sr["env_success"]
        comps = sr.get("state_record_components")
        if isinstance(comps, Mapping) and isinstance(
                comps.get("state_record_env_success"), bool):
            return comps["state_record_env_success"]
    return None


def _recompute_scene(scene: Mapping[str, Any],
                     thresholds: AS.StateThresholds) -> "bool | None":
    sr = scene.get("state_record")
    if not isinstance(sr, Mapping):
        return None
    try:
        if all(k in sr for k in AS.RECORD_KEYS):
            record = dict(sr)
        else:
            record = AS.build_record(
                initial_position=sr["object_pos_init"],
                final_position=sr["object_pos_final"],
                target_position=sr["target_pos"],
                max_penetration=sr["max_penetration"],
                trajectory_steps=sr["trajectory_steps"],
                trajectory_complete=sr["trajectory_complete"],
                thresholds=thresholds)
        return bool(AS.evaluate(record, thresholds)["success"])
    except (KeyError, TypeError, ValueError):
        return None


def host_rerun(task: Mapping[str, Any], root: Path, *,
               full: bool = False, sample: int = 5) -> dict:
    """从 actor 交付的 per-scene 位姿做宿主复算抽样（不是重跑模拟器）。"""
    responses = []
    for stage in ("T1-BATCH", "T1-RUN"):
        responses.extend(sorted(root.glob(f"{stage}_response_*.json")))
    scenes = []
    source = None
    for path in responses:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        found = _scene_records(doc)
        if found:
            scenes = found
            source = path.name
            break
    if not scenes:
        return {"schema": "simpraxis.s2b1.host_rerun.v1", "task_id": task.get("task_id"),
                "available": False, "reason": "NO_PER_SCENE_RECORDS"}
    th = AS.StateThresholds(**(dict(task.get("state_thresholds") or {})))
    env_pose = ((task.get("state_criteria") or {}).get("pose")
                == "env_success")
    chosen = scenes if full else scenes[:max(1, sample)]
    recomputed = 0
    recomputable = 0
    actor_successes = 0
    mismatches = 0
    point_checked = 0
    point_successes = 0
    for scene in chosen:
        point_ok = _recompute_scene(scene, th)
        if point_ok is not None:
            point_checked += 1
            point_successes += int(point_ok)
        if env_pose:
            ok = _scene_env_success(scene)
        else:
            ok = point_ok
        actor = bool(scene.get("success"))
        if ok is None:
            continue
        recomputable += 1
        recomputed += int(ok)
        actor_successes += int(actor)
        mismatches += int(ok != actor)
    return {
        "schema": "simpraxis.s2b1.host_rerun.v1",
        "task_id": task.get("task_id"),
        "available": recomputable > 0,
        # 独立复跑=在宿主重新执行仿真；本件只做**判据复算**（actor 记录的位姿
        # → 四字段）。VLA 推理含未播种采样，同 seed 状态复跑本就不逐位可复现。
        "criteria_recompute": True,
        "independent_state_rerun": False,
        "source": source,
        "mode": "full" if full else f"sample_first_{sample}",
        "n_total": len(scenes),
        "n_checked": recomputable,
        "recomputed_successes": recomputed,
        "actor_successes": actor_successes,
        "mismatches": mismatches,
        "agreement": (mismatches == 0),
        "pose_criterion": "env_success" if env_pose else "point",
        "point_checked": point_checked,
        "point_successes": point_successes,
        "note": "宿主按四字段/原始位姿复算；不是模拟器重跑",
    }


MAX_STEP_DISPLACEMENT_M = 0.02   # 轨迹合理性上界：2 cm/步（保守）


def plausibility_check(scene: Mapping[str, Any]) -> dict:
    """轨迹合理性门（零仿真成本）：位移上界/NaN/瞬移。"""
    sr = scene.get("state_record")
    if not isinstance(sr, Mapping):
        return {"ok": False, "reason": "NO_STATE"}
    try:
        init = [float(x) for x in sr["object_pos_init"]]
        final = [float(x) for x in sr["object_pos_final"]]
        steps = int(sr["trajectory_steps"])
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "reason": "BAD_STATE"}
    if steps <= 0:
        return {"ok": False, "reason": "BAD_STEPS"}
    if any(x != x or abs(x) == float("inf") for x in init + final):
        return {"ok": False, "reason": "NON_FINITE"}
    disp = sum((a - b) ** 2 for a, b in zip(init, final)) ** 0.5
    cap = steps * MAX_STEP_DISPLACEMENT_M
    return {"ok": disp <= cap, "displacement_m": round(disp, 6),
            "cap_m": round(cap, 6), "steps": steps,
            "reason": None if disp <= cap else "DISPLACEMENT_OVER_CAP"}


def frame_samples(root: Path, response: Mapping[str, Any],
                  sample: int = 3) -> dict:
    """帧证据抽样登记（供人类/后续目检交叉核对；不作判词）。"""
    frames_dir = response.get("frames_dir")
    # 优先按场景取帧（≥3 个不同场景）；不足再退回文件扫描。
    per_scene = []
    for scene in _scene_records(response):
        for key in ("frames", "frame_paths", "frame", "video", "video_path"):
            val = scene.get(key)
            if isinstance(val, str) and val:
                per_scene.append(val)
                break
            if isinstance(val, list) and val:
                per_scene.append(str(val[0]))
                break
        if len(per_scene) >= sample:
            break
    candidates = []
    for path in sorted(root.rglob("*")):
        text = str(path)
        if "/.venv" in text or "site-packages" in text:
            continue
        if path.suffix.lower() in (".png", ".jpg", ".jpeg", ".mp4", ".webm"):
            candidates.append(path)
    samples = (per_scene[:sample] if per_scene else
               [str(p.relative_to(root)) for p in candidates[:sample]])
    return {"frames_dir": str(frames_dir) if frames_dir else None,
            "n_scenes_sampled": len(per_scene),
            "n_frame_files_found": len(candidates),
            "samples": samples,
            "available": bool(samples),
            "judged": False,
            "note": "帧证据仅交叉核对留档，不作判词"}


def _gpu_mib() -> "int | None":
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15)
        return int(str(out.stdout).strip().splitlines()[0]) \
            if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def run_task(task: Mapping[str, Any], *, full_rerun: bool = False,
             timeouts_s: int = 14400, max_turns: int = 400,
             evidence_root: Path | None = None) -> dict:
    base = Path(evidence_root) if evidence_root else \
        rsi_s2b1_baseline_evidence_dir()
    root = fsutil.ensure_private_dir(base / task["task_id"], mode=0o700)
    result = RC.run_chain(
        task["chain"], task=task, workroot=root,
        stages=list(task.get("stages") or RC.B.STAGE_KEYS),
        batch_n=int(task.get("batch_n") or 20),
        timeout_s=timeouts_s, max_turns=max_turns)
    summary = summarize_result(task, result)
    gpu_after = _gpu_mib()
    summary["gpu_used_mib_after"] = gpu_after
    summary["gpu_cleanup_ok"] = (gpu_after is not None and gpu_after <= 200)
    rerun = host_rerun(task, root, full=full_rerun)
    # 反伪造：轨迹合理性（对复算的每个场景）+ 帧证据抽样
    responses = sorted(root.glob("T1-BATCH_response_*.json")) or \
        sorted(root.glob("T1-RUN_response_*.json"))
    batch_resp = {}
    if responses:
        try:
            batch_resp = json.loads(responses[-1].read_text(encoding="utf-8"))
        except ValueError:
            batch_resp = {}
    scenes = _scene_records(batch_resp)
    plaus = [plausibility_check(s) for s in scenes] if scenes else []
    summary["plausibility"] = {
        "n": len(plaus),
        "ok": all(p.get("ok") for p in plaus) if plaus else None,
        "failures": [p for p in plaus if not p.get("ok")],
    }
    summary["frame_samples"] = frame_samples(root, batch_resp)
    # 定向真复跑触发器（design 2026-12-08）：边缘读数（门槛 ±15%）须真复跑
    threshold = (task.get("batch_acceptance") or {}).get("min_success_rate")
    rate = None
    if rerun.get("available") and rerun.get("n_checked"):
        rate = rerun["recomputed_successes"] / rerun["n_checked"]
    if rate is not None and isinstance(threshold, (int, float)):
        summary["true_rerun_triggered"] = abs(rate - float(threshold)) <= 0.15
        summary["true_rerun_reason"] = (
            f"边缘读数 rate={rate:.2f} vs 门槛 {threshold}"
            if summary["true_rerun_triggered"] else None)
    fsutil.atomic_write_text(
        root / "host_rerun.json",
        json.dumps(rerun, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    if rerun.get("available") and not rerun.get("agreement", True):
        summary["host_rerun_divergence"] = True
    ADM.write_criteria_guarded(
        root / "loop_result.json", summary, anchor_path=root / ".loop_anchor.json",
        anchored_keys=ANCHORED)
    return summary


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 阶段 4 付费基线")
    ap.add_argument("--task", action="append", default=[])
    ap.add_argument("--full-rerun-task", action="append", default=[])
    ap.add_argument("--timeout-s", type=int, default=14400)
    ap.add_argument("--max-turns", type=int, default=400)
    ap.add_argument("--evidence-root", default="",
                    help="覆盖证据根（触发器真复跑用，避免覆盖原读数）")
    ap.add_argument("--dry", action="store_true",
                    help="只列任务与 LOCK 状态，不跑")
    args = ap.parse_args(argv)
    lock = LOCK.verify()
    if args.dry:
        print(json.dumps({"ready_for_paid": lock.get("ready_for_paid"),
                          "rules_sha256": lock.get("rules_sha256")},
                         ensure_ascii=False))
        return 0 if lock.get("ready_for_paid") else 3
    if not lock.get("ready_for_paid"):
        print(json.dumps({"refused": "LOCK_NOT_READY", "verify": lock},
                         ensure_ascii=False), file=sys.stderr)
        return 3
    d_set = load_d_set()
    tasks = d_set.get("tasks") or []
    if args.task:
        tasks = [t for t in tasks if t["task_id"] in set(args.task)]
    if not tasks:
        print("no tasks", file=sys.stderr)
        return 2
    full = set(args.full_rerun_task)
    results = []
    supplier_stalled = 0
    for task in tasks:
        summary = run_task(
            task, full_rerun=(task["task_id"] in full),
            timeouts_s=args.timeout_s, max_turns=args.max_turns,
            evidence_root=Path(args.evidence_root) if args.evidence_root else None)
        results.append({k: summary.get(k) for k in
                        ("task_id", "state", "first_attempt",
                         "stage_first_failure", "sessions", "tokens",
                         "cost_usd", "avoidable_retries",
                         "host_rerun_divergence")})
        if summary.get("supplier_quota"):
            print(json.dumps({"stopped": "SUPPLIER_QUOTA",
                              "task": summary.get("task_id"),
                              "done": [r["task_id"] for r in results]},
                             ensure_ascii=False))
            break
        if summary.get("state") == "BLOCKED_INSTRUMENT":
            print(json.dumps({"stopped": "BLOCKED_INSTRUMENT",
                              "task": summary.get("task_id"),
                              "done": [r["task_id"] for r in results]},
                             ensure_ascii=False))
            break
        if summary.get("state") == "BLOCKED_SUPPLIER":
            supplier_stalled += 1
            if supplier_stalled >= 2:
                print(json.dumps({"stopped": "TWO_TASKS_SUPPLIER_STALL",
                                  "done": [r["task_id"] for r in results]},
                                 ensure_ascii=False))
                break
    print(json.dumps({"results": results}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
