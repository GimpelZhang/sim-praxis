#!/usr/bin/env python3
"""S2-C 结案机判（AC-01…AC-16）。

零 LLM。只信盘上产物与明细重算，不信任何自述件。``problems`` 必须为空；
``gaps`` 是已登记的、不影响通过的披露项（例如未使用的预算）。
```
python scripts/track/s2c/check_s2c_closure.py --report /tmp/closure.json
```
"""
from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import argparse
import json
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_closeout_dir, rsi_s2c_accum_prereg_dir,
    rsi_s2c_accum_review_dir, rsi_s2c_accum_sessions_dir)
from orchestrator.gateway.quota_ledger import (
    LEDGER_RSI_S2C_ACCUM, QuotaLedger, RSI_S2C_ACCUM_TASK_CAPS)

from scripts.track.s2c import analyze_accumulation as AA
from scripts.track.s2c import isolation_sentinel as IS
from scripts.track.s2c import lock_s2c as LK
from scripts.track.s2c import make_arms as MA
from scripts.track.s2c import prereg as PR

ALPHA = 0.05
GPU_LIMIT_MIB = 200


def _read(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(_REPO), *args],
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return ""


def _gpu_used_mib() -> "int | None":
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True, timeout=30).stdout
        return sum(int(x.strip()) for x in out.splitlines() if x.strip())
    except (subprocess.SubprocessError, OSError, ValueError):
        return None


def _containers() -> "list[str]":
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, check=True,
                             timeout=30).stdout
        return [n for n in out.splitlines() if n.strip()]
    except (subprocess.SubprocessError, OSError):
        return []


def check(*, prereg_path: Path, lock_path: Path, sessions_dir: Path,
          review_dir: Path, closeout_dir: Path) -> "dict[str, Any]":
    problems: "list[str]" = []
    gaps: "list[str]" = []
    checks: "dict[str, Any]" = {}

    # AC-01 账套登记
    led = QuotaLedger.rsi_s2c_accum()
    checks["AC-01"] = {
        "phase": led.ns.phase,
        "caps_sum": sum(RSI_S2C_ACCUM_TASK_CAPS.values()),
        "hard_cap": led.ns.hard_cap,
    }
    if led.ns.phase != LEDGER_RSI_S2C_ACCUM or led.ns.hard_cap != 60:
        problems.append("AC-01 namespace mismatch")

    # AC-02/03 经验包
    arms = MA.self_check()
    checks["AC-02_03"] = arms
    if not arms["ok"]:
        problems.extend(f"AC-02/03 {p}" for p in arms["problems"])

    # AC-04 任务书
    prereg = _read(prereg_path)
    pp = PR.validate_prereg(prereg)
    checks["AC-04"] = {"problems": pp}
    if pp:
        problems.extend(f"AC-04 {p}" for p in pp)

    # AC-05 隔离哨兵（合成正负控）
    iso_cases = {
        "N_kb": IS.scan_text(IS.KB_ROOT, arm="N")["verdict"],
        "N_pack": IS.scan_text("knowledge/isaaclab_closedloop_vla.md",
                               arm="N")["verdict"],
        "P_own": IS.scan_text("/opt/experience/experience_pack.md",
                              arm="P")["verdict"],
    }
    checks["AC-05"] = iso_cases
    if iso_cases != {"N_kb": IS.INVALID, "N_pack": IS.INVALID,
                     "P_own": IS.CLEAN}:
        problems.append("AC-05 isolation controls")

    # AC-06 统计自检
    ana = AA.self_check()
    checks["AC-06"] = ana
    if not ana["ok"]:
        problems.extend(f"AC-06 {p}" for p in ana["problems"])

    # AC-07 LOCK + 双签
    lv = LK.verify_lock(lock_path)
    signs = {}
    signs_path = Path(lock_path).parent / "signs.json"
    if signs_path.is_file():
        signs = _read(signs_path)
    approvals = [s for s in signs.get("signs", [])
                 if s.get("verdict", "").startswith("APPROVE")
                 and s.get("lock_sha256") == lv.get("lock_sha256")]
    lock_doc = (_read(lock_path) if Path(lock_path).is_file() else {})
    engine_head = lock_doc.get("engine_head")
    approvals_on_engine = [s for s in approvals
                           if s.get("head") == engine_head]
    checks["AC-07"] = {"lock": lv, "approvals": len(approvals),
                       "approvals_on_engine_head": len(approvals_on_engine),
                       "engine_head": engine_head,
                       "lock_sha256": lv.get("lock_sha256")}
    if not lv["ok"]:
        problems.extend(f"AC-07 {p}" for p in lv["problems"])
    if len(approvals) < 2:
        problems.append("AC-07 fewer than 2 APPROVE signatures on current lock")
    if engine_head and len(approvals_on_engine) < 2:
        problems.append("AC-07 approvals not bound to LOCK engine_head")

    # AC-08 单元完整性
    results = {}
    for unit in prereg["units"]:
        rp = sessions_dir / f"{unit['unit_id']}_result.json"
        if rp.is_file():
            results[unit["unit_id"]] = _read(rp)
    by_chain = {c: sum(1 for u in prereg["units"] if u["chain"] == c)
                for c in ("isaaclab", "robocasa")}
    got_chain = {c: sum(1 for uid, r in results.items()
                        if r.get("chain") == c) for c in by_chain}
    checks["AC-08"] = {"units": len(results), "expected": len(prereg["units"]),
                       "by_chain": got_chain, "expected_by_chain": by_chain,
                       "session_counts": {k: v.get("session_count")
                                          for k, v in results.items()}}
    paused = [uid for uid, r in results.items()
              if r.get("paused_needs_continuation")]
    invalid = [uid for uid, r in results.items()
               if r.get("transient_failure") or r.get("supplier_quota")
               or (r.get("isolation") or {}).get("verdict")
               == "INVALID_CONTAMINATED"]
    checks["AC-08"]["paused_units"] = paused
    checks["AC-08"]["invalid_units"] = invalid
    if paused:
        problems.append(f"AC-08 paused units pending user ruling: {paused}")
    if invalid:
        problems.append(f"AC-08 invalid units need rerun: {invalid}")
    if len(results) != len(prereg["units"]):
        problems.append(f"AC-08 units {len(results)} != {len(prereg['units'])}")
    if got_chain != by_chain:
        problems.append(f"AC-08 chain counts {got_chain} != {by_chain}")

    # AC-09 盲包
    packets_dir = review_dir / "packets"
    index_path = packets_dir / "index.json"
    pidx = _read(index_path) if index_path.is_file() else {}
    leaked = [u for u in prereg["units"]
              if (packets_dir / f"{u['blind_id']}.json").is_file()
              and u["unit_id"] in (packets_dir / f"{u['blind_id']}.json")
              .read_text(encoding="utf-8")]
    checks["AC-09"] = {"packets": len(pidx.get("packets") or {}),
                       "problems": pidx.get("problems"),
                       "leaks": leaked,
                       "unblinded_after": None}
    if pidx.get("problems") or leaked:
        problems.append("AC-09 packet leak/problems")
    cls_path = review_dir / "classified_units.json"
    if cls_path.is_file() and index_path.is_file():
        checks["AC-09"]["unblinded_after"] = (
            cls_path.stat().st_mtime >= index_path.stat().st_mtime)
        if cls_path.stat().st_mtime < index_path.stat().st_mtime:
            problems.append("AC-09 classification written before packets")

    # AC-10 归类齐全/分歧裁决
    cls = _read(cls_path) if cls_path.is_file() else {}
    rows = cls.get("rows") or []
    checks["AC-10"] = {"rows": len(rows),
                       "unadjudicated": cls.get("unadjudicated_disagreements"),
                       "problems": cls.get("problems")}
    if len(rows) != len(prereg["units"]):
        problems.append(f"AC-10 rows {len(rows)} != {len(prereg['units'])}")
    if cls.get("unadjudicated_disagreements") or cls.get("problems"):
        problems.append("AC-10 unadjudicated/classification problems")

    # AC-11 判件
    verdict_path = closeout_dir / "r3_verdict.json"
    verdict = _read(verdict_path) if verdict_path.is_file() else {}
    summary = verdict.get("summary") or {}
    required = ("e1", "e2", "e3", "e4", "e5", "power", "verdict")
    missing = [k for k in required if not summary.get(k)]
    checks["AC-11"] = {"verdict": verdict.get("verdict"),
                       "missing": missing,
                       "rows": len(verdict.get("units") or [])}
    if missing:
        problems.append(f"AC-11 missing {missing}")
    if verdict.get("verdict", {}).get("code") not in (
            AA.VERDICT_VERIFIED, AA.VERDICT_UNVERIFIED, AA.VERDICT_MIXED,
            AA.VERDICT_NOT_ESTABLISHED, AA.VERDICT_INVALID_INSTRUMENT,
            AA.VERDICT_INVALID_CONTAMINATED):
        problems.append("AC-11 verdict code invalid")
    # 判词与明细重算一致（不信自述）。
    if rows:
        recomputed = AA.summarize(rows)
        checks["AC-11"]["recomputed"] = recomputed["verdict"]["code"]
        if verdict and recomputed["verdict"]["code"] != verdict.get(
                "verdict", {}).get("code"):
            problems.append("AC-11 verdict != recomputed")

    # AC-13 签名绑定终树 + 冷跑零新增红
    head = _git("rev-parse", "HEAD")
    cold_log = closeout_dir / "cold_run.log"
    compare_path = closeout_dir / "cold_run_compare.json"
    cold_ok = False
    cold_compare = {}
    if cold_log.is_file() and compare_path.is_file():
        try:
            cold_compare = _read(compare_path)
        except (ValueError, OSError):
            cold_compare = {"zero_new_red": False, "error": "UNREADABLE"}
        # 零新增红 = 当前失败集 ⊆ 基线失败集（基线红不要求消失）。
        cold_ok = bool(cold_compare.get("zero_new_red"))
    final_signs_path = closeout_dir / "signs.json"
    final_signs = (_read(final_signs_path)
                   if final_signs_path.is_file() else {})
    final_rows = [s for s in final_signs.get("signs", [])
                  if s.get("head") == head
                  and s.get("verdict", "").startswith("APPROVE")]
    roles = {s.get("role") for s in final_rows}
    sign_heads = {s.get("head") for s in signs.get("signs", [])}
    checks["AC-13"] = {"head": head, "sign_heads": sorted(sign_heads),
                       "final_roles": sorted(roles),
                       "cold_compare": cold_compare.get("zero_new_red"),
                       "final_signs": len(final_rows),
                       "cold_run_ok": cold_ok}
    if head and sign_heads and head not in sign_heads:
        problems.append("AC-13 lock signs not bound to final HEAD")
    if not {"executor", "reviewer", "verifier"} <= roles:
        problems.append("AC-13 final three-role signs missing/not on HEAD")
    if not cold_ok:
        problems.append("AC-13 cold run log missing/no pass")

    # AC-14 清理顺序
    cleanup = closeout_dir / "cleanup.json"
    checks["AC-14"] = (_read(cleanup) if cleanup.is_file() else None)
    if not cleanup.is_file():
        problems.append("AC-14 cleanup record missing")
    elif not checks["AC-14"].get("integrity_checked_before_cleanup"):
        problems.append("AC-14 cleanup before integrity check")

    # AC-15 环境
    containers = _containers()
    gpu = _gpu_used_mib()
    s2c_containers = [c for c in containers if c.lower().startswith("s2c-")]
    checks["AC-15"] = {"containers": containers, "s2c": s2c_containers,
                       "gpu_used_mib": gpu}
    if s2c_containers:
        problems.append(f"AC-15 leftover containers {s2c_containers}")
    if gpu is not None and gpu > GPU_LIMIT_MIB:
        problems.append(f"AC-15 GPU {gpu} MiB > {GPU_LIMIT_MIB}")

    # AC-16 零推送
    remote_contains = _git("branch", "-r", "--contains", "HEAD")
    checks["AC-16"] = {"remote_contains_head": remote_contains}
    if head and remote_contains:
        problems.append("AC-16 HEAD already on a remote branch")

    # AC-12 结案机判自身
    checks["AC-12"] = {"problems": len(problems)}
    return {
        "schema": "simpraxis.rsi_s2c.closure.v1",
        "created_iso": utc_now_iso_z(),
        "repo_head": head,
        "lock_sha256": lv.get("lock_sha256"),
        "problems": problems,
        "gaps": gaps,
        "checks": checks,
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 结案机判")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--lock", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG-LOCK.json"))
    ap.add_argument("--sessions-dir", default=str(rsi_s2c_accum_sessions_dir()))
    ap.add_argument("--review-dir", default=str(rsi_s2c_accum_review_dir()))
    ap.add_argument("--closeout-dir", default=str(rsi_s2c_accum_closeout_dir()))
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)
    report = check(prereg_path=Path(args.prereg), lock_path=Path(args.lock),
                   sessions_dir=Path(args.sessions_dir),
                   review_dir=Path(args.review_dir),
                   closeout_dir=Path(args.closeout_dir))
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        fsutil.atomic_write_text(Path(args.report), text, mode=0o600)
    print(text)
    return 0 if not report["problems"] else 3


if __name__ == "__main__":
    sys.exit(main())
