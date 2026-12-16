#!/usr/bin/env python3
"""RSI-S2D1 阶段 0 预检（零 LLM；可含 GPU 双试自检）。"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    assert_rsi_s2d1_roots_isolated, rsi_s2d1_instruments_dir,
    rsi_s2d1_prereg_dir)
from orchestrator.gateway.quota_ledger import (  # noqa: E402
    LEDGER_RSI_S2D1, QuotaLedger, RSI_S2D1_TASK_CAPS)

from scripts.track.s2d1 import assets as AS  # noqa: E402
from scripts.track.s2d1 import harness_api as HA  # noqa: E402
from scripts.track.s2d1 import instruments as INS  # noqa: E402
from scripts.track.s2d1 import lock_s2d1 as LK  # noqa: E402
from scripts.track.s2d1 import prereg as PR  # noqa: E402
from scripts.track.s2d1 import selftests as ST  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402

MIN_FREE_BYTES = S.BUDGET["disk_min_free_bytes"]


def _gpu_mib():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=30).stdout
        vals = [tuple(int(x.strip()) for x in line.split(","))
                for line in out.splitlines() if line.strip()]
        return vals
    except Exception:  # noqa: BLE001
        return []


def _containers():
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, timeout=30).stdout
        return [x for x in out.splitlines() if x.strip()]
    except Exception:  # noqa: BLE001
        return []


def precheck(*, with_gpu: bool = False, require_lock: bool = False,
             skip_assets: bool = False) -> "dict":
    problems = []
    # AC-01 账套/预算/根隔离
    try:
        assert_rsi_s2d1_roots_isolated()
        iso_ok = True
    except Exception as exc:  # noqa: BLE001
        iso_ok = False
        problems.append(f"AC-01 root isolation: {exc}")
    led = QuotaLedger.rsi_s2d1()
    if (led.ns.phase != LEDGER_RSI_S2D1 or sum(RSI_S2D1_TASK_CAPS.values()) != 60
            or led.ns.hard_cap != 60):
        problems.append("AC-01 namespace/caps mismatch")
    # AC-02 仪器与切分
    iroot = rsi_s2d1_instruments_dir()
    vm = INS.verify_manifest(iroot)
    if not vm["ok"]:
        problems.extend(f"AC-02 instruments:{x}" for x in vm["problems"])
    pre = {
        "namespace": {"phase": led.ns.phase, "hard_cap": led.ns.hard_cap,
                      "caps_sum": sum(RSI_S2D1_TASK_CAPS.values()),
                      "root_isolated": iso_ok},
        "instruments": vm,
    }
    # AC-03/04/05 仪器自检（统计正负控、越界负控、隔离、隐藏种子、双试）
    st = ST.run_all(with_gpu=with_gpu)
    pre["selftests"] = {"ok": st["ok"], "problems": st["problems"],
                        "checks": {k: bool(v.get("ok"))
                                   for k, v in st["checks"].items()}}
    if not st["ok"]:
        problems.extend(f"selftests:{x}" for x in st["problems"])
    # H0 runtime 加载冒烟
    try:
        rt = HA.HarnessRuntime(iroot / "harness_h0")
        ctrl, pkg = rt.new_controller()
        class _O:
            step = 1
        act = rt.step(ctrl, HA.Observation(
            step=1, eef_pos=__import__("numpy").zeros(3),
            eef_quat=__import__("numpy").zeros(4),
            gripper_qpos=__import__("numpy").zeros(2),
            image=__import__("numpy").zeros((256, 256, 3), dtype=__import__("numpy").uint8),
            wrist_image=__import__("numpy").zeros((256, 256, 3), dtype=__import__("numpy").uint8),
            instruction="x", max_steps=300),
            lambda: __import__("numpy").zeros(7))
        rt.close_controller(ctrl, pkg)
        rt.cleanup()
        pre["h0_runtime_smoke"] = {"ok": bool(act.shape == (7,))}
        if act.shape != (7,):
            problems.append("H0 runtime smoke bad shape")
    except Exception as exc:  # noqa: BLE001
        pre["h0_runtime_smoke"] = {"ok": False, "error": str(exc)}
        problems.append(f"H0 runtime smoke: {exc}")
    # 资产清单
    lock_path = rsi_s2d1_prereg_dir() / "S2D1-PREREG-LOCK.json"
    if not skip_assets:
        am = AS.verify_assets_manifest()
        pre["assets"] = am
        if not am["ok"]:
            problems.extend(f"assets:{x}" for x in am["problems"])
        lock_am = None
        if lock_path.is_file():
            try:
                lock_am = json.loads(lock_path.read_text(encoding="utf-8")).get(
                    "assets_manifest_sha256")
            except Exception:  # noqa: BLE001
                lock_am = None
        pre["assets"]["lock_bound_sha"] = lock_am
        if require_lock and not lock_am:
            problems.append("assets manifest not bound in LOCK")
    # LOCK
    if require_lock:
        if skip_assets:
            problems.append("REQUIRE_LOCK_WITH_ASSETS: --skip-assets not allowed with --require-lock")
        lv = LK.verify_lock(lock_path)
        pre["lock"] = lv
        if not lv["ok"]:
            problems.extend(f"lock:{x}" for x in lv["problems"])
        spend = rsi_s2d1_prereg_dir() / "signs.json"
        signs = json.loads(spend.read_text(encoding="utf-8")) if spend.is_file() else {}
        cur = LK.lock_sha(lock_path)
        ok = LK.valid_lock_signs(signs, cur, lv.get("engine_head"))
        channels = sorted(s.get("channel") for s in ok)
        pre["lock_signs"] = {"ok_count": len(ok), "channels": channels,
                             "ok": len(ok) >= 2 and channels == ["A", "B"]}
        if not pre["lock_signs"]["ok"]:
            problems.append("lock not double-signed (latest per channel) on engine_head")
    # 磁盘/GPU/容器
    free = shutil.disk_usage("/mnt").free
    pre["disk_free_bytes"] = free
    if free < MIN_FREE_BYTES:
        problems.append(f"disk free {free} < {MIN_FREE_BYTES}")
    pre["gpu"] = _gpu_mib()
    pre["containers"] = _containers()
    pre["ok"] = not problems
    pre["problems"] = problems
    pre["created_iso"] = utc_now_iso_z()
    fsutil.atomic_write_text(
        rsi_s2d1_prereg_dir() / "precheck_s2d1.json",
        json.dumps(pre, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return pre


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 预检")
    ap.add_argument("--with-gpu", action="store_true")
    ap.add_argument("--require-lock", action="store_true")
    ap.add_argument("--skip-assets", action="store_true")
    args = ap.parse_args(argv)
    res = precheck(with_gpu=args.with_gpu, require_lock=args.require_lock,
                   skip_assets=args.skip_assets)
    print(json.dumps({"ok": res["ok"], "problems": res["problems"],
                      "selftests": res.get("selftests"),
                      "namespace": res["namespace"],
                      "instruments": {"ok": res["instruments"]["ok"],
                                      "files": res["instruments"].get("files")},
                      "lock": res.get("lock"), "lock_signs": res.get("lock_signs"),
                      "disk_free_gib": round(res["disk_free_bytes"] / 1024 ** 3, 2)},
                     ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
