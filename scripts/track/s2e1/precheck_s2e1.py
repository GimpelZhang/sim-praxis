#!/usr/bin/env python3
"""RSI-S2-E1 四闸预检（零 LLM；AC-01…AC-08 的开工前机判）。

顺序：账套/预算 → 生成仪器清单 → 32 控件 runner 自检 → 隔离哨兵自检
→ 预注册合法 → LOCK 冻结校验 → 资源。任一失败非零退出；报告落
``prereg/precheck_s2e1.json``。付费 actor 会话发起前必须 rc=0。"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2e1_instruments_dir, rsi_s2e1_prereg_dir, rsi_s2e1_root)
from orchestrator.gateway.quota_ledger import (
    LEDGER_RSI_S2E1, QuotaLedger, RSI_S2E1_TASK_CAPS)

from scripts.track.s2e1 import build_instruments as BI
from scripts.track.s2e1 import hidden_runner as HR
from scripts.track.s2e1 import isolation_sentinel as IS
from scripts.track.s2e1 import lock_s2e1 as LK
from scripts.track.s2e1 import prereg as PR
from scripts.track.s2e1 import spec as S

MIN_FREE_BYTES = 5 * 1024 ** 3


def _budget_checks(prereg: "dict[str, Any]") -> "dict[str, Any]":
    problems: "list[str]" = []
    caps = dict(RSI_S2E1_TASK_CAPS)
    led = QuotaLedger.rsi_s2e1()
    if led.ns.phase != LEDGER_RSI_S2E1 or led.ns.phase != 2924:
        problems.append("phase != 2924")
    if sum(caps.values()) != led.ns.hard_cap:
        problems.append(f"task caps sum {sum(caps.values())} != hard cap "
                        f"{led.ns.hard_cap}")
    b = prereg["budget"]
    if b["planned_total"] != (b["phase0_sessions"] + b["actor_primary_sessions"]
                              + b["continuation_budget"]
                              + b["phase2_review_sessions"]
                              + b["rerun_reserve"]):
        problems.append("planned_total arithmetic")
    if b["session_cap"] != 24 or b["gateway_cap"] != 60:
        problems.append(f"budget {b['session_cap']}/{b['gateway_cap']} != 24/60")
    if (b["actor_session_cap"] + b["review_sessions_budget"]
            != b["session_cap"]):
        problems.append("actor_session_cap + review_sessions_budget != session_cap")
    if b["max_sessions_per_unit"] != 3:
        problems.append("max_sessions_per_unit != 3")
    if b["wall_seconds_per_session"] != 14400:
        problems.append("wall != 14400")
    return {"ok": not problems, "problems": problems,
            "task_caps": caps, "hard_cap": led.ns.hard_cap,
            "phase": led.ns.phase, "root": str(rsi_s2e1_root())}


def precheck(*, prereg_path: Path, lock_path: Path,
             instruments_root: Path, exec_mode: str = "docker") -> "dict[str, Any]":
    checks: "dict[str, Any]" = {}
    problems: "list[str]" = []
    checks["instruments"] = BI.verify_manifest(instruments_root)
    if not checks["instruments"]["ok"]:
        problems.extend(f"instruments:{x}" for x in checks["instruments"]["problems"][:20])
    checks["isolation"] = IS.self_check()
    if not checks["isolation"]["ok"]:
        problems.extend(f"isolation:{x}" for x in checks["isolation"]["problems"])
    checks["controls"] = HR.self_check_controls(
        exec_mode=exec_mode, instruments_root=instruments_root)
    if not checks["controls"]["ok"]:
        problems.extend(f"controls:{x}" for x in checks["controls"]["problems"][:20])
    if prereg_path.is_file():
        prereg = PR.load_prereg(prereg_path)
        pp = PR.validate_prereg(prereg)
        checks["prereg"] = {"ok": not pp, "problems": pp}
        if pp:
            problems.append("prereg invalid")
        checks["budget"] = _budget_checks(prereg)
        if not checks["budget"]["ok"]:
            problems.extend(f"budget:{x}" for x in checks["budget"]["problems"])
    else:
        checks["prereg"] = {"ok": False, "problems": [f"PREREG_MISSING:{prereg_path}"]}
        problems.append("prereg missing")
    checks["lock"] = LK.verify_lock(lock_path, instruments_root=instruments_root)
    if not checks["lock"]["ok"]:
        problems.extend(f"lock:{x}" for x in checks["lock"]["problems"][:20])
    free = shutil.disk_usage("/mnt").free
    checks["resources"] = {"free_bytes": free, "ok": free >= MIN_FREE_BYTES}
    if not checks["resources"]["ok"]:
        problems.append(f"disk free {free} < {MIN_FREE_BYTES}")
    return {"schema": "simpraxis.rsi_s2e1.precheck.v1",
            "created_iso": utc_now_iso_z(),
            "ok": not problems, "problems": problems, "checks": checks}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2E1 四闸预检（零 LLM）")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--lock", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG-LOCK.json"))
    ap.add_argument("--instruments-root", default=str(rsi_s2e1_instruments_dir()))
    ap.add_argument("--exec-mode", default="docker",
                    choices=("docker", "local"))
    ap.add_argument("--out", default=str(
        Path(rsi_s2e1_prereg_dir()) / "precheck_s2e1.json"))
    args = ap.parse_args(argv)
    res = precheck(prereg_path=Path(args.prereg), lock_path=Path(args.lock),
                   instruments_root=Path(args.instruments_root),
                   exec_mode=args.exec_mode)
    fsutil.atomic_write_text(
        Path(args.out), json.dumps(res, ensure_ascii=False, indent=2) + "\n",
        mode=0o600)
    print(json.dumps({"ok": res["ok"], "problems": res["problems"]},
                     ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
