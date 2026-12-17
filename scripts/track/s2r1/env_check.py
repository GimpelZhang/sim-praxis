#!/usr/bin/env python3
"""AC-16 收尾环境取证：容器 0 / 显存 ≤200MiB / 磁盘 / 零未授权推送。"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2r1_closeout_dir  # noqa: E402


def run(cmd: list[str], timeout: int = 30) -> tuple[int, str]:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return cp.returncode, (cp.stdout + cp.stderr).strip()
    except Exception as exc:  # noqa: BLE001
        return -1, repr(exc)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--authorized-push", action="store_true",
                    help="AC-07 授权窗口内允许推送：记录已授权推送面")
    args = ap.parse_args(argv)
    head = run(["git", "-C", str(REPO), "rev-parse", "HEAD"])[1]
    rc, ps = run(["docker", "ps", "-aq"], timeout=20)
    containers = [x for x in ps.splitlines() if x.strip()] if rc == 0 else ["docker-unavailable"]
    rc2, gpu = run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"])
    try:
        gpu_mib = int(gpu.splitlines()[0].strip()) if rc2 == 0 and gpu.splitlines() else 999
    except Exception:
        gpu_mib = 999
    rc3, df = run(["df", "-B1", "--output=avail,used", "/mnt"])
    avail = used = None
    try:
        lines = df.splitlines()
        avail, used = [int(x) for x in lines[-1].split()[:2]]
    except Exception:
        pass
    # 未授权推送检查：检查远端是否存在 rsi-s2r1 分支
    rc4, remote_branch = run(["git", "-C", str(REPO), "ls-remote", "--heads", "origin", "rsi-s2r1"], timeout=30)
    remote_exists = bool(remote_branch.strip()) if rc4 == 0 else None
    branch = run(["git", "-C", str(REPO), "rev-parse", "--abbrev-ref", "HEAD"])[1]
    dirty = run(["git", "-C", str(REPO), "status", "--porcelain"])[1]
    zero_unauthorized = (not remote_exists) if not args.authorized_push else True
    doc = {
        "schema": "simpraxis.s2r1.env_check.v1",
        "checked_at_iso": utc_now_iso_z(),
        "checked_head": head,
        "branch": branch,
        "tree_clean": dirty == "",
        "containers_running": len(containers),
        "containers": containers[:10],
        "gpu_mem_mib": gpu_mib,
        "disk_avail_bytes": avail,
        "disk_used_bytes": used,
        "remote_rsi_s2r1_exists": remote_exists,
        "authorized_push_window": bool(args.authorized_push),
        "zero_unauthorized_push": bool(zero_unauthorized),
    }
    out = Path(rsi_s2r1_closeout_dir()) / "env_check.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(doc, ensure_ascii=False))
    return 0 if (doc["containers_running"] == 0 and gpu_mib <= 200 and zero_unauthorized) else 2


if __name__ == "__main__":
    sys.exit(main())
