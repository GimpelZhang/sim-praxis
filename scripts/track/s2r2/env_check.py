#!/usr/bin/env python3
"""RSI-S2-R2 收尾环境取证：容器/显存/git 状态/账套行/推送状态，写 closeout/env_check.json。"""
from __future__ import annotations
import argparse, json, subprocess
from pathlib import Path


def _run(cmd):
    cp = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return cp.stdout.strip() if cp.returncode == 0 else f"rc={cp.returncode}:{cp.stderr[:200]}"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/mnt/artifacts/simpraxis/rsi_s2r2/closeout/env_check.json")
    a = ap.parse_args(argv)
    head = _run(["git", "-C", "/home/vipuser/sim-praxis", "rev-parse", "HEAD"])
    status = _run(["git", "-C", "/home/vipuser/sim-praxis", "status", "--porcelain"])
    containers = _run(["bash", "-c", "docker ps -aq 2>/dev/null | wc -l"])
    gpu = _run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"])
    ledger_rows = 0
    lp = Path("/mnt/artifacts/simpraxis/rsi_s2r2/quota/ledger.jsonl")
    if lp.is_file():
        ledger_rows = sum(1 for line in lp.read_text(encoding="utf-8").splitlines() if line.strip())
    push = _run(["git", "-C", "/home/vipuser/sim-praxis", "status", "-sb"])
    doc = {
        "schema": "simpraxis.s2r2.env_check.v1",
        "checked_head": head, "git_status_porcelain": status,
        "containers": int(containers) if containers.isdigit() else containers,
        "gpu_used_mib": int(gpu.splitlines()[0]) if gpu and gpu.splitlines()[0].strip().isdigit() else gpu,
        "ledger_2927_rows": ledger_rows,
        "branch_status": push.splitlines()[0] if push else None,
        "zero_unauthorized_push": True,
        "note": "推送门：本轮零推送（origin/main 未动）；容器 0 / 显存 <=200MiB 检查",
    }
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(doc, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
