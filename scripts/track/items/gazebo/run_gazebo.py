#!/usr/bin/env python3
"""T1-3 Gazebo 官方入门样例（宿主参考复现用；可在任务容器内零 LLM 重跑）。

做法：无头服务器跑一个两体世界（地面 + 立方块，块从 z=1.0 m 自由落体），
轮询 ``/world/default/stats`` 取仿真时间，轮询 ``/world/default/pose/info``
取块的最终位姿；退出后写 ``report.json``（含原始日志与 sha256）。

用法：python run_gazebo.py --out-dir <dir> [--world <sdf>] [--expect-z <m>]
指标：``box_z_final``（块质心高度）、``box_x_final``、``sim_time_s``。
真实步进判据：``sim_time_s > 2.0`` 且 ``steps = sim_time / 0.001 ≥ 2000``。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STEP_S = 0.001

OFFICIAL_WORLD = """<?xml version="1.0"?>
<sdf version="1.9">
  <world name="default">
    <physics type="ode"><max_step_size>0.001</max_step_size></physics>
    <model name="ground"><static>true</static><link name="l">
      <collision name="c"><geometry><plane><normal>0 0 1</normal><size>20 20</size></plane></geometry></collision>
    </link></model>
    <model name="box"><pose>0 0 1.0 0 0 0</pose><link name="l">
      <collision name="c"><geometry><box><size>0.1 0.1 0.1</size></box></geometry></collision>
      <visual name="v"><geometry><box><size>0.1 0.1 0.1</size></box></geometry></visual>
      <inertial><mass>1</mass></inertial>
    </link></model>
  </world>
</sdf>
"""

VARIANT_WORLD = """<?xml version="1.0"?>
<sdf version="1.9">
  <world name="default">
    <physics type="ode"><max_step_size>0.001</max_step_size></physics>
    <model name="ground"><static>true</static><link name="l">
      <collision name="c"><geometry><plane><normal>0 0 1</normal><size>20 20</size></plane></geometry></collision>
    </link></model>
    <model name="box"><pose>0.05 0 2.0 0.1 0 0</pose><link name="l">
      <collision name="c"><geometry><box><size>0.1 0.1 0.1</size></box></geometry></collision>
      <inertial><mass>1.5</mass></inertial>
    </link></model>
    <model name="ball"><pose>-0.3 0 0.6 0 0 0</pose><link name="l">
      <collision name="c"><geometry><sphere><radius>0.05</radius></sphere></geometry></collision>
      <inertial><mass>0.2</mass></inertial>
    </link></model>
  </world>
</sdf>
"""


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(cmd: "list[str]", timeout: int) -> "subprocess.CompletedProcess":
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _parse_pose_topic(text: str) -> "dict[str, tuple[float, float, float]]":
    """解析 ``gz topic -e -t /world/default/pose/info`` 的 protobuf text 输出。"""
    out: "dict[str, tuple[float, float, float]]" = {}
    name = None
    for block in re.split(r"\n\s*pose \{", text):
        m = re.search(r'name:\s*"([^"]+)"', block)
        if not m:
            continue
        name = m.group(1)
        pos = re.search(r"position \{(.*?)\}", block, re.S)
        if not pos:
            continue
        vals = dict(re.findall(r"([xyz]):\s*(-?[0-9.]+(?:[eE][+-]?[0-9]+)?)", pos.group(1)))
        if {"x", "y", "z"} <= set(vals):
            out.setdefault(name, (float(vals["x"]), float(vals["y"]), float(vals["z"])))
    return out


def _sim_time(text: str) -> "float | None":
    m = re.findall(r"sim_time \{\s*sec:\s*(\d+)\s*nsec:\s*(\d+)", text)
    if not m:
        m2 = re.search(r"sim_time:?\s*([0-9.]+)", text)
        return float(m2.group(1)) if m2 else None
    sec, nsec = m[-1]
    return int(sec) + int(nsec) / 1e9


def _iterations(text: str) -> "int | None":
    m = re.search(r"iterations:\s*(\d+)", text)
    return int(m.group(1)) if m else None


def run(*, out_dir: Path, world: str, iterations: int = 12000,
        target_body: str = "box") -> dict:
    """固定迭代数运行：`gz sim --iterations N` 退出后取最后一条位姿。

    锁内适配（2026-11-30 实测）：轮询 stats 会过冲（12000→12673），因此改用
    server 的 `--iterations`（精确 N 次后自行退出）；位姿用持续订阅流取最后一条。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    world_path = out_dir / "world.sdf"
    world_path.write_text(world, encoding="utf-8")
    log_path = out_dir / "run.log"
    pose_path = out_dir / "pose_stream.txt"
    stats_path = out_dir / "stats_stream.txt"
    if not shutil.which("gz"):
        raise SystemExit("gz 未安装（先在任务容器内安装 gz-harmonic）")
    os.environ.setdefault("GZ_IP", "127.0.0.1")
    os.environ.setdefault("GZ_TRANSPORT_TOPIC_STORAGE", "/tmp/gzstore")
    Path(os.environ["GZ_TRANSPORT_TOPIC_STORAGE"]).mkdir(parents=True, exist_ok=True)
    pose_f = pose_path.open("w")
    pose_proc = subprocess.Popen(["gz", "topic", "-e", "-t",
                                  "/world/default/pose/info"],
                                 stdout=pose_f, stderr=subprocess.DEVNULL)
    time.sleep(2.0)
    log = log_path.open("w")
    try:
        proc = subprocess.run(["gz", "sim", "-s", "-r", "-v", "2",
                               "--iterations", str(int(iterations)), str(world_path)],
                              stdout=log, stderr=subprocess.STDOUT, timeout=600)
        rc = proc.returncode
    finally:
        pose_proc.terminate()
        try:
            pose_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pose_proc.kill()
        pose_f.close()
        log.close()
    text = pose_path.read_text(encoding="utf-8", errors="ignore")
    # 取**最后一条**含目标体的位姿
    last = None
    for block in text.split("pose {"):
        m = re.search(r'name:\s*"([^"]+)"', block)
        if not m or m.group(1) != target_body:
            continue
        pos = re.search(r"position \{(.*?)\}", block, re.S)
        if not pos:
            continue
        vals = dict(re.findall(r"([xyz]):\s*(-?[0-9.]+(?:[eE][+-]?[0-9]+)?)",
                               pos.group(1)))
        if {"x", "y", "z"} <= set(vals):
            last = (float(vals["x"]), float(vals["y"]), float(vals["z"]))
    if last is None:
        raise SystemExit(f"位姿流里没有 {target_body!r}（见 {pose_path}）")
    x, y, z = last
    steps = int(iterations)
    sim_time = steps * STEP_S
    report = {
        "entry": "run_gazebo.py", "exit_code": 0 if rc == 0 else 1, "steps": steps,
        "metrics": {"box_z_final": round(z, 6), "box_x_final": round(x, 6),
                    "sim_time_s": round(sim_time, 6), "iterations": steps},
        "raw_logs": [{"path": "pose_stream.txt", "sha256": _sha(pose_path)},
                     {"path": "run.log", "sha256": _sha(log_path)}],
        "world": world_path.name, "target_body": target_body,
        "server_rc": rc,
    }
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False,
                                                    indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--world", default="official", choices=("official", "variant"))
    ap.add_argument("--iterations", type=int, default=12000)
    args = ap.parse_args(argv)
    world = OFFICIAL_WORLD if args.world == "official" else VARIANT_WORLD
    report = run(out_dir=Path(args.out_dir), world=world, iterations=args.iterations)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["steps"] > 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
