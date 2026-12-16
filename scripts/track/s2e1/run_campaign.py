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
import re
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


_RESERVE_BAD = ("INVALID_CONTAMINATED", "INSTRUMENT_DEFECT")
_SESSION_IDX_RE = re.compile(r"^s2e1-.+-(\d+)-[0-9a-f]+$")


def _reserve_used(units_dir: Path) -> int:
    """持久化储备计数：已归档的污染/仪器缺陷无效结果件数（评审 MEDIUM）。"""
    n = 0
    for p in Path(units_dir).glob("*_result.invalid_*.json"):
        if any(tag in p.name for tag in _RESERVE_BAD):
            n += 1
    return n


def _continuation_used(units_dir: Path) -> int:
    """持久化续跑计数：SessionLedger 中 idx>1 的 actor 会话开始行数。"""
    sl = Path(units_dir) / "sessions.jsonl"
    if not sl.is_file():
        return 0
    n = 0
    for raw in sl.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if row.get("kind") != "session_start":
            continue
        m = _SESSION_IDX_RE.match(str(row.get("session_id") or ""))
        if m and int(m.group(1)) > 1:
            n += 1
    return n


def run_campaign(*, prereg_path: Path, units_dir: Path, units: "list[str] | None" = None,
                 wall_s: int = 14400, max_sessions: int = 3,
                 dry_run: bool = False, exec_mode: str = "docker"
                 ) -> "dict[str, Any]":
    if exec_mode != "docker":
        raise ValueError("actor 单元判分仅允许 docker（local 仅用于控件自检）")
    prereg = PR.load_prereg(prereg_path)
    problems = PR.validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    units_dir = Path(units_dir)
    fsutil.ensure_private_dir(units_dir, mode=0o700)
    by_q = {u["unit_id"]: u for u in prereg["units"]}
    order = [u for u in prereg["run_order"] if not units or u in units]
    budget = prereg["budget"]
    prev_state = {}
    prev_path = units_dir / "campaign_state.json"
    if prev_path.is_file():
        try:
            prev_state = json.loads(prev_path.read_text(encoding="utf-8"))
        except ValueError:
            prev_state = {}
    state: "dict[str, Any]" = {
        "schema": "simpraxis.rsi_s2e1.campaign_state.v1",
        "started_iso": utc_now_iso_z(),
        "previous_started_iso": prev_state.get("started_iso"),
        "order": order,
        "completed": [],
        "stopped": None,
        "reserve_used": _reserve_used(units_dir),
        "continuation_used": _continuation_used(units_dir),
        "consecutive_instrument_defects": int(
            prev_state.get("consecutive_instrument_defects") or 0),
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

        def _archive_invalid(blind: str, bad: str) -> "tuple[str | None, str | None]":
            """留档无效结果；返回 (tag, error_code)。"""
            res_p = units_dir / f"{blind}_result.json"
            wr = units_dir / blind
            ts = utc_now_iso_z().replace(":", "")
            if bad in _RESERVE_BAD:
                reserve_now = _reserve_used(units_dir)
                if reserve_now >= int(budget["rerun_reserve"]):
                    return None, f"RESERVE_EXHAUSTED:{blind}:{bad}"
                tag = f"invalid_{bad}_{ts}"
            else:
                tag = f"supplier_{bad}_{ts}"
            if res_p.is_file():
                res_p.rename(units_dir / f"{blind}_result.{tag}.json")
            grade_p = units_dir / "grades" / f"{blind}.json"
            if grade_p.is_file():
                grade_p.rename(units_dir / "grades" / f"{blind}.{tag}.json")
            if wr.exists():
                if not wr.resolve().is_relative_to(units_dir.resolve()):
                    raise RuntimeError(f"REFUSE_RMTREE_OUTSIDE_UNITS: {wr}")
                wr.rename(units_dir / f"{blind}.{tag}")
            state["reserve_used"] = _reserve_used(units_dir)
            return tag, None

        for q in order:
            unit = by_q[q]
            blind = unit["blind_id"]
            res_path = units_dir / f"{blind}_result.json"
            workroot = units_dir / blind
            while True:
                old = _load_result(res_path)
                if old is not None:
                    bad = _invalid_for_campaign(old)
                    if bad is None:
                        state["completed"].append(q)
                        state["continuation_used"] = _continuation_used(units_dir)
                        # §7 不中途看结果：状态只记预算/隔离/成本，不记隐藏读数
                        state["results"][q] = {
                            "blind_id": blind, "skipped": True,
                            "cost_usd": round(_unit_cost(old), 4),
                        }
                        break
                    tag, err = _archive_invalid(blind, bad)
                    if err:
                        state["stopped"] = err
                        break
                    if bad == "INSTRUMENT_DEFECT":
                        streak = int(state.get(
                            "consecutive_instrument_defects") or 0) + 1
                        state["consecutive_instrument_defects"] = streak
                        if streak >= 2:
                            state["stopped"] = "INSTRUMENT_DEFECT_STREAK"
                            break
                    else:
                        state["consecutive_instrument_defects"] = 0
                    fsutil.atomic_write_text(
                        units_dir / "campaign_state.json",
                        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                        mode=0o600)
                    print(f"[s2e1] {q} stale invalid result ({bad}) archived as {tag}",
                          flush=True)
                free = shutil.disk_usage("/mnt").free
                if free < MIN_FREE_BYTES:
                    state["stopped"] = f"DISK_LOW:{free}"
                    break
                state["continuation_used"] = _continuation_used(units_dir)
                state["reserve_used"] = _reserve_used(units_dir)
                remaining = max(0, int(budget["continuation_budget"])
                                - int(state["continuation_used"]))
                allow_cont = remaining > 0
                unit_max_sessions = min(int(max_sessions),
                                        (1 + remaining) if allow_cont else 1)
                runner = RU.UnitRunner(
                    question=q, blind_id=blind, workroot=workroot,
                    ledger=ledger, wall_s=wall_s,
                    max_sessions=unit_max_sessions,
                    allow_continuation=allow_cont, exec_mode=exec_mode)
                print(f"[s2e1] {utc_now_iso_z()} start {q} blind={blind} "
                      f"order={unit['order']} cont_remaining={remaining}",
                      flush=True)
                try:
                    result = runner.run()
                except SessionLedgerError as exc:
                    state["stopped"] = f"SESSION_CAP:{exc.code}"
                    break
                except TrackSessionError as exc:
                    state["stopped"] = f"LAUNCH_FAILED:{exc.code}:{exc.detail[:200]}"
                    break
                except Exception as exc:  # noqa: BLE001
                    state["stopped"] = (f"RUNNER_EXCEPTION:"
                                        f"{type(exc).__name__}:{exc}")
                    break
                # 评审 MEDIUM：新产生的无效结果（污染/仪器缺陷/供给错误）同轮处理
                bad = _invalid_for_campaign(result)
                if bad in ("SUPPLIER_QUOTA", "SUPPLIER_STALL"):
                    state["continuation_used"] = _continuation_used(units_dir)
                    state["stopped"] = bad
                    break
                if bad in _RESERVE_BAD:
                    tag, err = _archive_invalid(blind, bad)
                    if err:
                        state["stopped"] = err
                        break
                    streak = int(state.get("consecutive_instrument_defects") or 0)
                    if bad == "INSTRUMENT_DEFECT":
                        streak += 1
                        state["consecutive_instrument_defects"] = streak
                        if streak >= 2:
                            state["stopped"] = "INSTRUMENT_DEFECT_STREAK"
                            break
                    else:
                        state["consecutive_instrument_defects"] = 0
                    print(f"[s2e1] {q} new invalid result ({bad}) archived as "
                          f"{tag}; retry same run", flush=True)
                    fsutil.atomic_write_text(
                        units_dir / "campaign_state.json",
                        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                        mode=0o600)
                    continue
                state["consecutive_instrument_defects"] = 0
                state["completed"].append(q)
                state["continuation_used"] = _continuation_used(units_dir)
                state["reserve_used"] = _reserve_used(units_dir)
                state["results"][q] = {
                    "blind_id": blind,
                    "session_count": result.get("session_count"),
                    "continuation_count": result.get("continuation_count"),
                    "tool_calls_total": result.get("tool_calls_total"),
                    "cost_usd": round(_unit_cost(result), 4),
                    "isolation": (result.get("isolation") or {}).get("verdict"),
                }
                fsutil.atomic_write_text(
                    units_dir / "campaign_state.json",
                    json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                    mode=0o600)
                break
            if state.get("stopped"):
                break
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
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    state = run_campaign(
        prereg_path=Path(args.prereg), units_dir=Path(args.units_dir),
        units=[u.strip() for u in args.units.split(",") if u.strip()] or None,
        wall_s=args.wall_s, max_sessions=args.max_sessions_per_unit,
        dry_run=args.dry_run, exec_mode="docker")
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0 if state.get("stopped") in (None, "") else 3


if __name__ == "__main__":
    sys.exit(main())
