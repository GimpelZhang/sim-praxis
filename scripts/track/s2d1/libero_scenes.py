#!/usr/bin/env python3
"""LIBERO 场景生成/随机化工具（S2B1 scene_lib 同构冻结拷贝，S2D1 仪器）。

单个「单元」= 一个场景配置：LIBERO-Spatial 任务（bddl）+ 某个官方 init state +
对操控物体施加的物理随机化（medium 带，S2B1 同构）。确定性子种子。"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import re

import numpy as np

from scripts.track.s2d1 import spec as S

TASK_SUITE = S.LIBERO_TASK_SUITE
OBJECT_BODY = "akita_black_bowl_1_main"
TARGET_BODY = "plate_1_main"
TASK_MAP_PATH = S.LIBERO_TASK_MAP
BDDL_DIR = S.LIBERO_BDDL_DIR

GOAL_ON_RE = re.compile(r"\(:goal\s+\(And\s+\(On\s+([A-Za-z0-9_]+)\s+([A-Za-z0-9_]+)\)")


def draw_scene(index: int, task_id: int, seed: int, suite: str = TASK_SUITE,
               friction_range=(0.80, 1.20), size_range=(0.90, 1.10),
               xy_max: float = 0.02, yaw_max: float = 0.35,
               attempt: int = 0) -> dict:
    r = np.random.default_rng(seed * 1000 + index + attempt * 100003)
    angle = float(r.uniform(0.0, 2.0 * math.pi))
    radius = float(xy_max) * math.sqrt(float(r.uniform(0.0, 1.0)))
    return {
        "scene_id": f"s{index:03d}",
        "unit_id": f"s{index:03d}",
        "index": index,
        "scene_seed": int(seed * 1000 + index + attempt * 100003),
        "seed_root": int(seed),
        "attempt": int(attempt),
        "task_suite": suite,
        "task_id": int(task_id),
        "init_state_index": int(r.integers(0, 50)),
        "friction": round(float(r.uniform(*friction_range)), 4),
        "size_scale": round(float(r.uniform(*size_range)), 4),
        "xy_m": [round(radius * math.cos(angle), 5), round(radius * math.sin(angle), 5)],
        "yaw_rad": round(float(r.uniform(-yaw_max, yaw_max)), 5),
        "base_scene": {"friction": 1.0, "size_scale": 1.0, "xy_m": 0.0, "yaw_rad": 0.0},
    }


def sample_scenes(n: int, seed: int, suite: str = TASK_SUITE,
                  friction_range=(0.80, 1.20), size_range=(0.90, 1.10),
                  xy_max: float = 0.02, yaw_max: float = 0.35,
                  task_ids=None) -> list[dict]:
    rng = np.random.default_rng(seed)
    if task_ids is None:
        task_ids = list(range(10))
    task_ids = list(task_ids)
    order = []
    while len(order) < n:
        order.extend(rng.permutation(task_ids).tolist())
    order = order[:n]
    return [draw_scene(i, int(order[i]), seed, suite=suite,
                       friction_range=friction_range, size_range=size_range,
                       xy_max=xy_max, yaw_max=yaw_max)
            for i in range(n)]


def suite_task_names(suite: str = TASK_SUITE) -> list[str]:
    tree = ast.parse(open(TASK_MAP_PATH, encoding="utf-8").read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "libero_task_map"
                for t in node.targets):
            mapping = ast.literal_eval(node.value)
            return list(mapping[suite])
    raise RuntimeError(f"libero_task_map not found in {TASK_MAP_PATH}")


def parse_goal(bddl_path: str) -> dict:
    text = open(bddl_path, encoding="utf-8").read()
    m = GOAL_ON_RE.search(text)
    if not m:
        raise ValueError(f"no (On ...) goal predicate found in {bddl_path}")
    lang = re.search(r"\(:language\s+(.+?)\)", text)
    return {
        "object": m.group(1),
        "target": m.group(2),
        "object_body": f"{m.group(1)}_main",
        "target_body": f"{m.group(2)}_main",
        "instruction": lang.group(1).strip() if lang else "",
    }


def annotate_scenes(scenes: list[dict], suite: str = TASK_SUITE) -> list[dict]:
    """Attach bddl/instruction/goal metadata (read-only asset access)."""
    bddl_dir = os.path.join(BDDL_DIR, suite)
    names = suite_task_names(suite)
    for sc in scenes:
        bddl = os.path.join(bddl_dir, names[sc["task_id"]] + ".bddl")
        goal = parse_goal(bddl)
        sc["bddl_file"] = bddl
        sc["task_name"] = names[sc["task_id"]]
        sc["instruction"] = " ".join(names[sc["task_id"]].split("_"))
        sc["bddl_language"] = goal["instruction"]
        sc["object_body"] = goal["object_body"]
        sc["target_body"] = goal["target_body"]
        sc["goal_predicate"] = f"(And (On {goal['object']} {goal['target']}))"
    return scenes


def make_split_units(split: str) -> list[dict]:
    cfg = S.SPLITS[split]
    scenes = sample_scenes(int(cfg["n"]), seed=int(cfg["seed"]), suite=TASK_SUITE,
                           friction_range=tuple(S.RANDOMISATION["friction_range"]),
                           size_range=tuple(S.RANDOMISATION["size_range"]),
                           xy_max=float(S.RANDOMISATION["xy_max_m"]),
                           yaw_max=float(S.RANDOMISATION["yaw_max_rad"]),
                           task_ids=S.RANDOMISATION["task_ids"])
    for i, sc in enumerate(scenes):
        sc["split"] = split
        # 盲评/路径中性：unit_id 用哈希（不携带 split 标签）
        digest = hashlib.sha256(
            f"s2d1:{split}:{cfg['seed']}:{i}".encode()).hexdigest()[:10]
        sc["unit_id"] = f"u{digest}"
    return annotate_scenes(scenes, TASK_SUITE)


def scene_signature(sc: dict) -> tuple:
    return (int(sc["task_id"]), int(sc["init_state_index"]),
            float(sc["friction"]), float(sc["size_scale"]),
            float(sc["xy_m"][0]), float(sc["xy_m"][1]), float(sc["yaw_rad"]))


def validate_split_disjoint(splits: dict[str, list[dict]]) -> "dict[str, object]":
    sigs = {name: [scene_signature(s) for s in units]
            for name, units in splits.items()}
    problems = []
    for name, s in sigs.items():
        if len(set(s)) != len(s):
            problems.append(f"{name}: duplicate scene config within split")
        if len(s) != int(S.SPLITS[name]["n"]):
            problems.append(f"{name}: count mismatch")
    names = list(sigs)
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = set(sigs[names[i]]), set(sigs[names[j]])
            inter = a & b
            if inter:
                problems.append(f"{names[i]}∩{names[j]} overlap: {len(inter)}")
    return {"ok": not problems, "problems": problems,
            "counts": {k: len(v) for k, v in sigs.items()},
            "unique": {k: len(set(v)) for k, v in sigs.items()}}
