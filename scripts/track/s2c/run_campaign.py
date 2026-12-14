#!/usr/bin/env python3
"""S2-C 战役驱动：按预注册顺序串行跑 14 个单元（GPU 单任务纪律）。

每单元 = 一个 fresh actor 单会话（墙到无闭环时可续跑，最多 3 会话）。
驱动可重入：已有终态 ``<unit>_result.json`` 的单元跳过；供应商配额/磁盘不足
立即停并写状态。长跑必须由 ``watch_campaign.sh`` 包装（工程看门狗）。

输出：
* ``sessions/<unit_id>/``（工作区）
* ``sessions/<unit_id>_result.json``（单元结果）
* ``sessions/<unit_id>_sessions.jsonl``（会话面账，全战役共享）
* ``sessions/campaign_state.json``（驱动状态）
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import argparse
import json
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_arms_dir, rsi_s2c_accum_prereg_dir,
    rsi_s2c_accum_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger, SessionLedgerError

from scripts.track.s2c import prereg as PR
from scripts.track.s2c.prune_workspace import prune_root
from scripts.track.s2c.run_arm_session import UnitRunner
from orchestrator.track.session_runner import TrackSessionError

MIN_FREE_BYTES = 5 * 1024 ** 3
COST_PROJECTION_CAP = 840.0   # design 2026-12-14：阶段 1 后推算 >2×计划上限
                              # （420）则不开阶段 2，先报 design/用户。


def _unit_cost(result: Mapping[str, Any]) -> float:
    return sum(float((x.get("usage") or {}).get("total_cost_usd") or 0.0)
               for x in (result.get("sessions") or []))


def _sha256(path: Path) -> str:
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _arm_file_for(unit: Mapping[str, Any], arms_dir: Path,
                  prereg: Mapping[str, Any]) -> "Path | None":
    arm = unit["arm"]
    if arm == "N":
        return None
    name = (f"{unit['chain']}_experiment.md" if arm == "P"
            else f"{unit['chain']}_negative.md")
    src = arms_dir / name
    if not src.is_file():
        raise FileNotFoundError(f"缺经验包：{src}（先跑 make_arms.py）")
    entry = prereg["arms"][unit["chain"]]
    key = ("experiment_sha256" if arm == "P" else "negative_sha256")
    expected = entry.get(key)
    actual = _sha256(src)
    if expected != actual:
        raise ValueError(f"ARM_SHA_MISMATCH:{unit['chain']}:{arm}: "
                         f"{actual} != {expected}")
    return src


def run_campaign(*, prereg_path: Path, arms_dir: Path, sessions_dir: Path,
                 units: "list[str] | None" = None, wall_s: int,
                 max_sessions: int, dry_run: bool = False,
                 allow_continuation: bool = False) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    problems = PR.validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    by_id = {u["unit_id"]: u for u in prereg["units"]}
    order = [u for u in prereg["run_order"] if not units or u in units]
    ledger = SessionLedger(
        sessions_dir / "sessions.jsonl",
        hard_cap_sessions=int(prereg["budget"].get(
            "actor_session_cap", prereg["budget"]["session_cap"])))
    state: "dict[str, Any]" = {
        "schema": "simpraxis.rsi_s2c.campaign_state.v1",
        "started_iso": utc_now_iso_z(),
        "order": order, "completed": [], "stopped": None, "results": {},
    }
    # 看门狗心跳：单单元可达 4h，驱动定期打行，避免被静默签名误判。
    hb_stop = threading.Event()

    def _heartbeat() -> None:
        while not hb_stop.wait(120):
            print(f"[s2c-heartbeat] {utc_now_iso_z()} completed="
                  f"{len(state['completed'])}/{len(order)}", flush=True)

    threading.Thread(target=_heartbeat, daemon=True).start()
    if dry_run:
        state["dry_run"] = True
        hb_stop.set()
        return state
    for unit_id in order:
        unit = by_id[unit_id]
        result_path = sessions_dir / f"{unit_id}_result.json"
        if result_path.is_file():
            try:
                old = json.loads(result_path.read_text(encoding="utf-8"))
                if ((old.get("isolation") or {}).get("verdict")
                        != "INVALID_CONTAMINATED"
                        and not old.get("supplier_quota")
                        and not old.get("transient_failure")
                        and not old.get("paused_needs_continuation")):
                    state["completed"].append(unit_id)
                    state["results"][unit_id] = {"skipped": True,
                                                 "delivered": old.get("delivered")}
                    continue
                # 受污染结果不得跳过；走下面的重跑（会在受污染分支留档）。
            except ValueError:
                pass
        # 阶段 1 完整性闸：进入阶段 2 前，8 个 Isaac 单元必须全部有效
        # （无 transient/quota/paused/污染）；否则先停、重跑无效单元。
        if unit["chain"] == "robocasa" and not state.get("stage1_gate_checked"):
            isaac_ids = [u["unit_id"] for u in prereg["units"]
                         if u["chain"] == "isaaclab"]
            invalid = []
            for uid in isaac_ids:
                rp = sessions_dir / f"{uid}_result.json"
                if not rp.is_file():
                    invalid.append(f"{uid}:MISSING")
                    continue
                r = json.loads(rp.read_text(encoding="utf-8"))
                if (r.get("transient_failure") or r.get("supplier_quota")
                        or r.get("paused_needs_continuation")
                        or (r.get("isolation") or {}).get("verdict")
                        == "INVALID_CONTAMINATED"):
                    invalid.append(uid)
            state["stage1_gate_checked"] = True
            if invalid:
                state["stopped"] = f"STAGE1_INCOMPLETE:{','.join(invalid)}"
                break
        # 成本闸（design 2026-12-14）：阶段 1 八单元跑完后，若按实际单价
        # 推算全战役 > 840 美元，则在进入阶段 2 前停，报 design/用户。
        if unit["chain"] == "robocasa" and not state.get("cost_gate_checked"):
            isaac = [u["unit_id"] for u in prereg["units"]
                     if u["chain"] == "isaaclab"]
            done_isaac = [uid for uid in isaac
                          if (sessions_dir / f"{uid}_result.json").is_file()]
            if len(done_isaac) == len(isaac):
                spent = 0.0
                for uid in done_isaac:
                    r = json.loads((sessions_dir / f"{uid}_result.json")
                                   .read_text(encoding="utf-8"))
                    spent += _unit_cost(r)
                projected = spent / len(isaac) * len(prereg["units"])
                state["cost_gate_checked"] = True
                state["stage1_cost_usd"] = round(spent, 2)
                state["projected_total_cost_usd"] = round(projected, 2)
                if projected > COST_PROJECTION_CAP:
                    state["stopped"] = (
                        f"COST_PROJECTION_EXCEEDS_{int(COST_PROJECTION_CAP)}:"
                        f"{projected:.2f}")
                    break
        free = shutil.disk_usage("/mnt").free
        if free < MIN_FREE_BYTES:
            state["stopped"] = f"DISK_LOW:{free}"
            break
        workroot = sessions_dir / unit_id
        prior_sessions: "list[dict[str, Any]] | None" = None
        resume_paused = False
        if result_path.is_file():
            try:
                old = json.loads(result_path.read_text(encoding="utf-8"))
            except ValueError:
                old = {}
            if old.get("paused_needs_continuation"):
                if not allow_continuation:
                    # 用户裁决前：暂停单元保持原样，不重跑、不占预算。
                    state["completed"].append(unit_id)
                    state["results"][unit_id] = {
                        "skipped_paused": True,
                        "cost_usd": round(_unit_cost(old), 2)}
                    continue
                # 用户已授权续跑：保留工作区，读取既有会话记录续跑。
                prior_sessions = old.get("sessions") or []
                resume_paused = True
                ts = utc_now_iso_z().replace(":", "")
                # 复制归档（不 rename）：若 ledger.start 因帽/配额中止，
                # 原 result 仍在盘上，不会丢失 prior_sessions（C 复审）。
                import shutil as _shutil
                _shutil.copy2(
                    result_path,
                    sessions_dir / f"{unit_id}_result.paused_{ts}.json")
        if workroot.exists() and not resume_paused:
            # 删除守卫：只动 simpraxis 自有 sessions/ 下的字面路径；旧工作区
            # 改名留档而不是删除（受污染/仪器重跑要保留审计面）。
            if not workroot.resolve().is_relative_to(sessions_dir.resolve()):
                raise RuntimeError(f"REFUSE_RMTREE_OUTSIDE_SESSIONS: {workroot}")
            archive = sessions_dir / (
                f"{unit_id}.rerun_{utc_now_iso_z().replace(':', '')}")
            workroot.rename(archive)
            print(f"[s2c] archived previous workroot -> {archive}", flush=True)
        workroot.mkdir(parents=True, exist_ok=True)
        arm_file = _arm_file_for(unit, arms_dir, prereg)
        runner = UnitRunner(chain=unit["chain"],
                            chain_spec=prereg["chains"][unit["chain"]],
                            task=prereg["chains"][unit["chain"]]["task"],
                            workroot=workroot, ledger=ledger,
                            arm_file=arm_file, wall_s=wall_s,
                            max_sessions=max_sessions,
                            allow_continuation=allow_continuation)
        print(f"[s2c] {utc_now_iso_z()} start {unit_id} order={unit['order']}",
              flush=True)
        retried = False
        weak_units = int(state.get("weak_units") or 0)
        while True:
            try:
                result = runner.run(unit_id=unit_id, blind_id=unit["blind_id"],
                                    arm=unit["arm"],
                                    prior_sessions=prior_sessions)
            except SessionLedgerError as exc:
                state["stopped"] = f"SESSION_CAP:{exc.code}"
                break
            except TrackSessionError as exc:
                state["stopped"] = f"LAUNCH_FAILED:{exc.code}"
                break
            iso = (result.get("isolation") or {}).get("verdict")
            if iso == "INVALID_CONTAMINATED" and not retried:
                # 计划 §3.0-0.6/§4.3：受污染即从储备重跑一次；旧工作区与
                # 结果留档（不删除），新会话从头开始。
                ts = utc_now_iso_z().replace(":", "")
                result_path.rename(sessions_dir /
                                   f"{unit_id}_result.contaminated_{ts}.json")
                workroot.rename(sessions_dir / f"{unit_id}.contaminated_{ts}")
                workroot.mkdir(parents=True, exist_ok=True)
                arm_file = _arm_file_for(unit, arms_dir, prereg)
                runner = UnitRunner(chain=unit["chain"],
                                    chain_spec=prereg["chains"][unit["chain"]],
                                    task=prereg["chains"][unit["chain"]]["task"],
                                    workroot=workroot, ledger=ledger,
                                    arm_file=arm_file, wall_s=wall_s,
                                    max_sessions=max_sessions,
                                    allow_continuation=allow_continuation)
                retried = True
                print(f"[s2c] {unit_id} contaminated -> reserve rerun", flush=True)
                continue
            break
        if state.get("stopped"):
            break
        state["completed"].append(unit_id)
        state["results"][unit_id] = {
            "delivered": result.get("delivered"),
            "session_count": result.get("session_count"),
            "e2": (result.get("e2") or {}).get("status"),
            "supplier_quota": result.get("supplier_quota"),
            "cost_usd": round(_unit_cost(result), 2),
            "paused_needs_continuation": result.get(
                "paused_needs_continuation"),
            "transient_failure": result.get("transient_failure"),
        }
        if (not result.get("paused_needs_continuation")
                and (result.get("isolation") or {}).get("verdict")
                != "INVALID_CONTAMINATED"):
            try:
                m = prune_root(workroot)
                state["pruned_bytes"] = int(state.get("pruned_bytes") or 0) + \
                    int(m.get("total_bytes") or 0)
            except Exception as exc:  # noqa: BLE001 - 清理失败不掩盖读数
                print(f"[s2c] prune failed {unit_id}: {exc}", flush=True)
        if result.get("supplier_quota"):
            state["stopped"] = "SUPPLIER_QUOTA"
            break
        # 系统性故障保护：连续两个单元 0/极少工具调用且提前结束 → 停并查。
        e2 = result.get("e2") or {}
        if (not result.get("delivered")
                and e2.get("status") == "censored_early"
                and int(e2.get("tool_calls") or 0) < 3):
            weak_units += 1
            state["weak_units"] = weak_units
            if weak_units >= 2:
                state["stopped"] = "SUSPECTED_SYSTEMIC_FAILURE"
                break
        else:
            weak_units = 0
            state["weak_units"] = 0
        fsutil.atomic_write_text(
            sessions_dir / "campaign_state.json",
            json.dumps(state, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    hb_stop.set()
    state["finished_iso"] = utc_now_iso_z()
    fsutil.atomic_write_text(
        sessions_dir / "campaign_state.json",
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return state


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 战役驱动（付费 actor 会话）")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--arms-dir", default=str(rsi_s2c_accum_arms_dir()))
    ap.add_argument("--sessions-dir", default=str(rsi_s2c_accum_sessions_dir()))
    ap.add_argument("--units", default="", help="逗号分隔的子集（默认全部）")
    ap.add_argument("--wall-s", type=int, default=14400)
    ap.add_argument("--max-sessions-per-unit", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-continuation", action="store_true",
                    help="用户裁决议会帽前默认关闭：需续跑的单元只暂停")
    args = ap.parse_args(argv)
    state = run_campaign(
        prereg_path=Path(args.prereg), arms_dir=Path(args.arms_dir),
        sessions_dir=Path(args.sessions_dir),
        units=[u.strip() for u in args.units.split(",") if u.strip()] or None,
        wall_s=args.wall_s, max_sessions=args.max_sessions_per_unit,
        dry_run=args.dry_run, allow_continuation=args.allow_continuation)
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0 if state.get("stopped") in (None, "") else 3


if __name__ == "__main__":
    sys.exit(main())
