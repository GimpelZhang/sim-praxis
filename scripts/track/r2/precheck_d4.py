#!/usr/bin/env python3
"""D4 预检：CARLA 受控起服（仅现有镜像/资产）。

design 2026-12-01 裁决：允许用现有 ``carlasim/carla:0.10.0`` 镜像做受控预检；
只允许现有镜像/资产；限时起 1 个 server，结束立即回收；起不来/链路不通/需额外大下载
→ 记 FAIL 并进入后备顺序，不反复重试。

2026-12-01 实测：镜像内 UE5 Shipping 二进制在 carla 用户下静默退出（RC=1，无日志），
root 下报 "Refusing to run with the root privileges"；注入宿主 ``nvidia_icd.json`` 与
``VK_ICD_FILENAMES`` 后仍立即退出，端口 2000 从未监听。按裁决记 FAIL，不再重试。
本脚本只记录一次有界尝试；即使 server 起来，也必须另有客户端传感器 study 才能 PASS。
"""
from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from scripts.track.r2.precheck_common import write_precheck  # noqa: E402

IMAGE = "carlasim/carla:0.10.0"
NAME = "r2-carla-precheck"
ICD = "/usr/share/vulkan/icd.d/nvidia_icd.json"


def _port_open(host: str = "127.0.0.1", port: int = 2000) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex((host, port)) == 0


def _attempt(wait_s: int) -> dict:
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True, text=True)
    cmd = ["docker", "run", "-d", "--name", NAME, "--gpus", "all",
           "-e", "NVIDIA_DRIVER_CAPABILITIES=all",
           "-e", f"VK_ICD_FILENAMES={ICD}", "--shm-size=2g",
           "-p", "2000:2000"]
    if Path(ICD).is_file():
        cmd += ["-v", f"{ICD}:{ICD}:ro"]
    cmd += [IMAGE]
    start = subprocess.run(cmd, capture_output=True, text=True)
    t0 = time.time()
    ready = False
    while time.time() - t0 < wait_s:
        if _port_open():
            ready = True
            break
        running = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                                 capture_output=True, text=True).stdout
        if NAME not in running.split():
            break
        time.sleep(2)
    logs = subprocess.run(["docker", "logs", NAME], capture_output=True,
                          text=True).stdout[-2000:]
    state = subprocess.run(["docker", "inspect", NAME, "--format",
                            "{{.State.ExitCode}}"], capture_output=True,
                           text=True).stdout.strip()
    subprocess.run(["docker", "rm", "-f", NAME], capture_output=True, text=True)
    return {"start_rc": start.returncode, "ready": ready,
            "exit_code": state, "logs_tail": logs,
            "python_client_installed": _has_client()}


def _has_client() -> bool:
    import importlib.util
    return importlib.util.find_spec("carla") is not None


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait-s", type=int, default=30)
    ap.add_argument("--record-fail", action="store_true",
                    help="记录已知不可用（不做新尝试）")
    args = ap.parse_args(argv)
    result = ({"start_rc": None, "ready": False,
               "exit_code": "previously-observed-1",
               "logs_tail": ("UE5 Shipping binary exits 1 silently as user carla; "
                             "root run aborts with 'Refusing to run with the root "
                             "privileges'; port 2000 never listened"),
               "python_client_installed": _has_client()}
              if args.record_fail else _attempt(args.wait_s))
    if result["ready"]:
        # server 起来也不够：客户端传感器 study 尚未实现，不得伪造 PASS
        print(json.dumps({"refused": "SERVER_READY_BUT_CLIENT_STUDY_NOT_IMPLEMENTED",
                          "attempt": result}, ensure_ascii=False, indent=2))
        return 3
    reasons = ["CARLA_SERVER_UNAVAILABLE_IN_EXISTING_IMAGE"]
    path = write_precheck(
        task_id="D4", kind="question", verdict="FAIL",
        evidence={"design_ready": False,
                  "negative_control_non_degenerate": False,
                  "roles_present": [],
                  "attempt": result},
        derivation={"kb_source": "kb/track2_questions/02_lidar_weather（只读技术参考）",
                    "modifications": "计划新天气参数/新场景",
                    "new_verification_target": "LiDAR 雨雪雾衰减/检测退化新主张（本轮未执行）"},
        instance={"id": "D4", "kind": "question",
                  "params": {"image": IMAGE, "port": 2000},
                  "expected": {"design_ready": True}},
        reasons=reasons)
    print(json.dumps({"precheck": str(path), "verdict": "FAIL",
                      "reasons": reasons, "attempt": result},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
