#!/usr/bin/env python3
"""S2-C 收尾件：cleanup.json / env_check.json / closure report（AC-12/14/15）。

顺序纪律：先做会话完整性检查（结果文件、transcript、finalize 字段齐全），
**再**记录清理决定。本战役不删除会话目录（审计面保留），因此 cleanup 记录
``deleted: []`` 并逐项列出完整性检查结果。
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_closeout_dir, rsi_s2c_accum_prereg_dir,
    rsi_s2c_accum_sessions_dir)

from scripts.track.s2c import prereg as PR


def _containers() -> "list[str]":
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, check=True,
                             timeout=30).stdout
        return [x for x in out.splitlines() if x.strip()]
    except (subprocess.SubprocessError, OSError):
        return []


def _gpu_mib() -> "int | None":
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True, timeout=30).stdout
        return sum(int(x) for x in out.split() if x.strip())
    except (subprocess.SubprocessError, OSError, ValueError):
        return None


def integrity(*, prereg_path: Path, sessions_dir: Path) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    checks: "list[dict[str, Any]]" = []
    for unit in prereg["units"]:
        rp = sessions_dir / f"{unit['unit_id']}_result.json"
        row: "dict[str, Any]" = {"unit_id": unit["unit_id"]}
        if not rp.is_file():
            row.update(ok=False, reason="RESULT_MISSING")
            checks.append(row)
            continue
        res = json.loads(rp.read_text(encoding="utf-8"))
        missing = [k for k in ("sessions", "response_path", "transcripts",
                               "e2", "isolation", "verify") if k not in res]
        transcripts_ok = all(Path(t).is_file() for t in res.get("transcripts") or [])
        row.update(ok=not missing and transcripts_ok, missing=missing,
                   transcripts_ok=transcripts_ok,
                   session_count=res.get("session_count"))
        checks.append(row)
    return {"checked_iso": utc_now_iso_z(),
            "units": len(checks),
            "ok": all(c["ok"] for c in checks),
            "checks": checks}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 收尾件")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--sessions-dir", default=str(rsi_s2c_accum_sessions_dir()))
    ap.add_argument("--closeout-dir", default=str(rsi_s2c_accum_closeout_dir()))
    args = ap.parse_args(argv)
    closeout = fsutil.ensure_private_dir(Path(args.closeout_dir), mode=0o700)
    integ = integrity(prereg_path=Path(args.prereg),
                      sessions_dir=Path(args.sessions_dir))
    env = {"checked_iso": utc_now_iso_z(), "containers": _containers(),
           "gpu_used_mib": _gpu_mib()}
    cleanup = {
        "schema": "simpraxis.rsi_s2c.cleanup.v1",
        "created_iso": utc_now_iso_z(),
        "integrity_checked_before_cleanup": bool(integ["ok"]),
        "integrity": integ,
        "deleted": [],
        "note": ("本战役保留全部会话工作区与 transcript（审计面）；"
                 "不执行 rm。容器收尾由 runner/campaign 的 down 完成。"),
    }
    fsutil.atomic_write_text(
        closeout / "cleanup.json",
        json.dumps(cleanup, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    fsutil.atomic_write_text(
        closeout / "env_check.json",
        json.dumps(env, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    print(json.dumps({"integrity_ok": integ["ok"], "env": env,
                      "cleanup": str(closeout / "cleanup.json")},
                     ensure_ascii=False, indent=2))
    return 0 if integ["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
