#!/usr/bin/env python3
"""RSI-S2-E1 校准战役驱动：按预注册顺序串行跑 8 个单元。

驱动可重入：已有有效终态 ``<blind_id>_result.json`` 的单元跳过；污染/仪器缺陷/
供应侧无效结果留档后用储备重跑（全战役储备 2）；短时供应侧配额/瞬时错误致停并
写状态。长跑必须由 ``watch_campaign.sh`` 包装（工程看门狗 + 心跳防静默误判）。

字节级口径：一个单元 = 全新 actor 会话（墙 14400s；墙到未完可续跑，最多 3 会话/
单元，全战役续跑储备 4），隐藏判分在单元结束后宿主侧执行；actor 只见 dev。
"""
from __future__ import annotations

import sys
from pathlib import Path as _Path

_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

import argparse
import json
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2e1_prereg_dir, rsi_s2e1_units_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger, SessionLedgerError
from orchestrator.track.session_runner import TrackSessionError

from scripts.track.s2e1 import net_isolation as NI
from scripts.track.s2e1 import prereg as PR
from scripts.track.s2e1 import run_unit as RU
from scripts.track.s2e1 import spec as S

MIN_FREE_BYTES = 5 * 1024 ** 3


def _load_result(path: Path) -> "dict[str, Any] | None":
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def _invalid_for_campaign(result: "dict[str, Any]") -> str | None:
    iso = (result.get("isolation") or {}).get("verdict")
    if iso == "INVALID_CONTAMINATED":
        return "INVALID_CONTAMINATED"
    if result.get("supplier_quota"):
        return "SUPPLIER_QUOTA"
    if result.get("transient_failure"):
        return "SUPPLIER_STALL"
    if "INSTRUMENT_DEFECT" in (result.get("failure_classes") or []):
        return "INSTRUMENT_DEFECT"
    return None


def _unit_cost(result: "dict[str, Any]") -> float:
    return float((result.get("usage_total") or {}).get("total_cost_usd") or 0.0)


def run_campaign(*, prereg_path: Path, units_dir: Path, units: "list[str] | None" = None,
                 wall_s: int = 14400, max_sessions: int = 3,
                 dry_run: bool = False, exec_mode: str = "docker"
                 ) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    problems = PR.validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    units_dir = Path(units_dir)
    fsutil.ensure_private_dir(units_dir, mode=0o700)
    by_q = {u["unit_id"]: u for u in prereg["units"]}
    order = [u for u in prereg["run_order"] if not units or u in units]
    budget = prereg["budget"]
    state: "dict[str, Any]" = {
        "schema": "simpraxis.rsi_s2e1.campaign_state.v1",
        "started_iso": utc_now_iso_z(),
        "order": order,
        "completed": [],
        "stopped": None,
        "reserve_used": 0,
        "continuation_used": 0,
        "results": {},
    }
    hb_stop = threading.Event()

    def _heartbeat() -> None:
        while not hb_stop.wait(120):
            print(f"[s2e1-heartbeat] {utc_now_iso_z()} completed="
                  f"{len(state['completed'])}/{len(order)} "
                  f"reserve_used={state['reserve_used']} "
                  f"continuation_used={state['continuation_used']}", flush=True)

    threading.Thread(target=_heartbeat, daemon=True).start()
    if dry_run:
        state["dry_run"] = True
        hb_stop.set()
        return state
    try:
        ledger = SessionLedger(units_dir / "sessions.jsonl",
                               hard_cap_sessions=int(budget["actor_session_cap"]))
        for q in order:
            unit = by_q[q]
            blind = unit["blind_id"]
            res_path = units_dir / f"{blind}_result.json"
            workroot = units_dir / blind
            old = _load_result(res_path)
            if old is not None:
                bad = _invalid_for_campaign(old)
                if bad is None:
                    state["completed"].append(q)
                    state["continuation_used"] += int(old.get("continuation_count") or 0)
                    state["results"][q] = {
                        "blind_id": blind, "skipped": True,
                        "hidden_pass": old.get("hidden_pass"),
                        "e1_first_pass": old.get("e1_first_pass"),
                        "failure_classes": old.get("failure_classes"),
                        "cost_usd": round(_unit_cost(old), 4),
                    }
                    continue
                # 无效读数：留档后从储备重跑
                if state["reserve_used"] >= int(budget["rerun_reserve"]):
                    state["stopped"] = f"RESERVE_EXHAUSTED:{q}:{bad}"
                    break
                ts = utc_now_iso_z().replace(":", "")
                res_path.rename(units_dir / f"{blind}_result.invalid_{ts}.json")
                grade_p = units_dir / "grades" / f"{blind}.json"
                if grade_p.is_file():
                    grade_p.rename(units_dir / "grades" / f"{blind}.invalid_{ts}.json")
                if workroot.exists():
                    if not workroot.resolve().is_relative_to(units_dir.resolve()):
                        raise RuntimeError(f"REFUSE_RMTREE_OUTSIDE_UNITS: {workroot}")
                    workroot.rename(units_dir / f"{blind}.invalid_{ts}")
                state["reserve_used"] += 1
                print(f"[s2e1] {q} invalid result ({bad}) archived; reserve rerun",
                      flush=True)
            free = shutil.disk_usage("/mnt").free
            if free < MIN_FREE_BYTES:
                state["stopped"] = f"DISK_LOW:{free}"
                break
            remaining = max(0, int(budget["continuation_budget"])
                            - int(state["continuation_used"]))
            allow_cont = remaining > 0
            unit_max_sessions = min(int(max_sessions), (1 + remaining) if allow_cont else 1)
            runner = RU.UnitRunner(
                question=q, blind_id=blind, workroot=workroot, ledger=ledger,
                wall_s=wall_s, max_sessions=unit_max_sessions,
                allow_continuation=allow_cont, exec_mode=exec_mode)
            print(f"[s2e1] {utc_now_iso_z()} start {q} blind={blind} "
                  f"order={unit['order']} cont_remaining={remaining}", flush=True)
            try:
                result = runner.run()
            except SessionLedgerError as exc:
                state["stopped"] = f"SESSION_CAP:{exc.code}"
                break
            except TrackSessionError as exc:
                state["stopped"] = f"LAUNCH_FAILED:{exc.code}:{exc.detail[:200]}"
                break
            except Exception as exc:  # noqa: BLE001
                state["stopped"] = f"RUNNER_EXCEPTION:{type(exc).__name__}:{exc}"
                break
            state["completed"].append(q)
            state["continuation_used"] += int(result.get("continuation_count") or 0)
            state["results"][q] = {
                "blind_id": blind,
                "hidden_pass": result.get("hidden_pass"),
                "e1_first_pass": result.get("e1_first_pass"),
                "failure_classes": result.get("failure_classes"),
                "session_count": result.get("session_count"),
                "continuation_count": result.get("continuation_count"),
                "tool_calls_total": result.get("tool_calls_total"),
                "cost_usd": round(_unit_cost(result), 4),
                "isolation": (result.get("isolation") or {}).get("verdict"),
            }
            if result.get("supplier_quota"):
                state["stopped"] = "SUPPLIER_QUOTA"
                break
            if result.get("transient_failure"):
                state["stopped"] = "SUPPLIER_STALL"
                break
            fsutil.atomic_write_text(
                units_dir / "campaign_state.json",
                json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                mode=0o600)
    finally:
        hb_stop.set()
        try:
            NI.teardown_network()
        except Exception:  # noqa: BLE001
            pass
    hb_stop.set()
    state["finished_iso"] = utc_now_iso_z()
    fsutil.atomic_write_text(
        units_dir / "campaign_state.json",
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return state


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2E1 校准战役驱动（付费 actor 会话）")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--units-dir", default=str(rsi_s2e1_units_dir()))
    ap.add_argument("--units", default="", help="逗号分隔子集（默认全部）")
    ap.add_argument("--wall-s", type=int, default=14400)
    ap.add_argument("--max-sessions-per-unit", type=int, default=3)
    ap.add_argument("--exec-mode", default="docker", choices=("docker", "local"))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    state = run_campaign(
        prereg_path=Path(args.prereg), units_dir=Path(args.units_dir),
        units=[u.strip() for u in args.units.split(",") if u.strip()] or None,
        wall_s=args.wall_s, max_sessions=args.max_sessions_per_unit,
        dry_run=args.dry_run, exec_mode=args.exec_mode)
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0 if state.get("stopped") in (None, "") else 3


if __name__ == "__main__":
    sys.exit(main())
