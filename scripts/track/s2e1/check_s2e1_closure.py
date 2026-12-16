#!/usr/bin/env python3
"""RSI-S2-E1 结案机判（AC-01…AC-16，零 LLM）。

只信盘上产物与明细重算，不信任何自述件。``problems`` 必须为空；``gaps``
是已登记披露项。用法：
```
python scripts/track/s2e1/check_s2e1_closure.py --report closeout/closure_check.json
```
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    assert_rsi_s2e1_roots_isolated, rsi_s2e1_closeout_dir,
    rsi_s2e1_instruments_dir, rsi_s2e1_prereg_dir, rsi_s2e1_review_dir,
    rsi_s2e1_units_dir)
from orchestrator.gateway.quota_ledger import (  # noqa: E402
    LEDGER_RSI_S2E1, QuotaLedger, RSI_S2E1_TASK_CAPS)

from scripts.track.s2e1 import analyze_calibration as AC  # noqa: E402
from scripts.track.s2e1 import build_instruments as BI  # noqa: E402
from scripts.track.s2e1 import build_review_packets as BRP  # noqa: E402
from scripts.track.s2e1 import hidden_runner as HR  # noqa: E402
from scripts.track.s2e1 import isolation_sentinel as IS  # noqa: E402
from scripts.track.s2e1 import lock_s2e1 as LK  # noqa: E402
from scripts.track.s2e1 import prereg as PR  # noqa: E402
from scripts.track.s2e1 import spec as S  # noqa: E402

BASE_COMMIT = "4e57d25b4460a82f368b6963670abb709950912a"
GPU_LIMIT_MIB = 200


def _read(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _sha(path: Path) -> "str | None":
    return (hashlib.sha256(Path(path).read_bytes()).hexdigest()
            if Path(path).is_file() else None)


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), *args],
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


def check(*, prereg_path: Path, lock_path: Path, units_dir: Path,
          review_dir: Path, closeout_dir: Path,
          instruments_root: "Path | None" = None,
          exec_mode: str = "docker", presign: bool = False) -> "dict[str, Any]":
    problems: "list[str]" = []
    gaps: "list[str]" = []
    checks: "dict[str, Any]" = {}
    iroot = Path(instruments_root) if instruments_root else rsi_s2e1_instruments_dir()

    # AC-01 账套 2924 登记（查重后），旧账封存只读
    led = QuotaLedger.rsi_s2e1()
    try:
        assert_rsi_s2e1_roots_isolated()
        iso_ok = True
    except Exception as exc:  # noqa: BLE001
        iso_ok = False
        problems.append(f"AC-01 root isolation failed: {exc}")
    checks["AC-01"] = {
        "phase": led.ns.phase,
        "caps_sum": sum(RSI_S2E1_TASK_CAPS.values()),
        "hard_cap": led.ns.hard_cap,
        "root_isolated": iso_ok,
        "ledger_exists": (Path(led._ledger_path()).is_file()
                          if hasattr(led, "_ledger_path") else False),
    }
    if led.ns.phase != LEDGER_RSI_S2E1 or led.ns.hard_cap != 60:
        problems.append("AC-01 namespace mismatch")

    # AC-02 8 题抽样与隐藏集设计 / 三段切分
    prereg = _read(prereg_path)
    pp = PR.validate_prereg(prereg)
    lock_doc = _read(lock_path) if Path(lock_path).is_file() else {}
    design_ok = set((lock_doc.get("rules") or {}).get("question_design", {})) == set(S.QUESTION_IDS)
    dev_ok = True
    for q in S.QUESTION_IDS:
        if not (iroot / q / "dev").is_dir():
            dev_ok = False
        if not (iroot / q / "hidden" / "truth.json").is_file():
            dev_ok = False
        for c in ("pos", "neg_det", "neg_fp", "neg_claim"):
            if not (iroot / q / "controls" / c).is_dir():
                dev_ok = False
    checks["AC-02"] = {"prereg_problems": pp, "design_ok": design_ok,
                       "split_dirs_ok": dev_ok,
                       "instruments": BI.verify_manifest(iroot)}
    if pp:
        problems.extend(f"AC-02 {x}" for x in pp)
    if not design_ok:
        problems.append("AC-02 question_design != 8 questions")
    if not dev_ok:
        problems.append("AC-02 dev/hidden/controls split dirs missing")
    if not checks["AC-02"]["instruments"]["ok"]:
        problems.append("AC-02 instruments manifest invalid")

    # AC-03 runner 冻结 + 32 控件全过
    lv = LK.verify_lock(lock_path, instruments_root=iroot)
    pre_path = Path(prereg_path).parent / "precheck_s2e1.json"
    pre = _read(pre_path) if pre_path.is_file() else {}
    controls = HR.self_check_controls(exec_mode=exec_mode, instruments_root=iroot)
    checks["AC-03"] = {"lock_ok": lv["ok"], "precheck_ok": bool(pre.get("ok")),
                       "controls_ok": controls["ok"],
                       "controls_problems": controls["problems"],
                       "controls_n": len(controls["controls"])}
    if not lv["ok"]:
        problems.extend(f"AC-03 lock {x}" for x in lv["problems"][:20])
    if not pre.get("ok"):
        problems.append("AC-03 precheck report not ok")
    if not controls["ok"]:
        problems.extend(f"AC-03 controls {x}" for x in controls["problems"][:20])
    if len(controls["controls"]) != 32:
        problems.append(f"AC-03 controls count {len(controls['controls'])} != 32")

    # AC-04 阈值预注册 LOCK 后零改动
    lock_rules = lock_doc.get("rules") or {}
    th_ok = all((lock_rules.get("thresholds") or {}).get(q) == S.thresholds(q)
                for q in S.QUESTION_IDS)
    pre_th_ok = all((prereg.get("questions") or {}).get(q, {}).get("thresholds")
                    == S.thresholds(q) for q in S.QUESTION_IDS)
    checks["AC-04"] = {"lock_thresholds_match_spec": th_ok,
                       "prereg_thresholds_match_spec": pre_th_ok,
                       "instrument_sha_bound": bool(lock_doc.get("instrument_sha256"))}
    if not th_ok or not pre_th_ok:
        problems.append("AC-04 thresholds mismatch spec")

    # AC-05 隔离哨兵拦截隐藏面接触（合成负控）
    isc = IS.self_check()
    results = {}
    for u in prereg["units"]:
        rp = units_dir / f"{u['blind_id']}_result.json"
        if rp.is_file():
            results[u["unit_id"]] = _read(rp)
    iso_units = {q: (r.get("isolation") or {}).get("verdict")
                 for q, r in results.items()}
    checks["AC-05"] = {"sentinel_selfcheck": isc["ok"],
                       "sentinel_cases": isc["cases"],
                       "unit_verdicts": iso_units}
    if not isc["ok"]:
        problems.extend(f"AC-05 {x}" for x in isc["problems"])
    bad_iso = [q for q, v in iso_units.items() if v != IS.CLEAN]
    if bad_iso:
        problems.append(f"AC-05 non-clean units: {bad_iso}")

    # AC-06 盲评包（命令原文、不截断、只带盲 ID 与题号）
    pk = BRP.verify_packets(review_dir, prereg)
    checks["AC-06"] = pk
    if not pk["ok"]:
        problems.extend(f"AC-06 {x}" for x in pk["problems"])

    # AC-07 去重粒度写入 LOCK 并在盲评中执行
    cls_path = review_dir / "classified_units.json"
    cls = _read(cls_path) if cls_path.is_file() else {}
    dedup_ok = (S.DEDUP_RULE in json.dumps(lock_rules.get("dedup"), ensure_ascii=False)
                or "同一单元同一根因" in str(lock_rules.get("dedup")))
    rows_unique = True
    for r in cls.get("rows") or []:
        rc_keys = [(e.get("class"), e.get("root_cause")) for e in r.get("events") or []]
        if len(rc_keys) != len(set(rc_keys)):
            rows_unique = False
    checks["AC-07"] = {"dedup_in_lock": dedup_ok,
                       "dedup_rule_in_classification": cls.get("dedup_rule") == S.DEDUP_RULE,
                       "dedup_removed_total": cls.get("dedup_removed_total"),
                       "rows_unique_after_dedup": rows_unique}
    if not dedup_ok or not checks["AC-07"]["dedup_rule_in_classification"] or not rows_unique:
        problems.append("AC-07 dedup rule/execution check failed")

    # AC-08 LOCK 双签早于首单元
    signs_path = Path(prereg_path).parent / "signs.json"
    lock_signs = _read(signs_path) if signs_path.is_file() else {}
    current_lock_sha = LK.lock_sha(lock_path)
    ok_signs = [s for s in lock_signs.get("signs", [])
                if str(s.get("verdict", "")).startswith("APPROVE")
                and s.get("lock_sha256") == current_lock_sha
                and s.get("head") == lock_doc.get("engine_head")]
    channels = {s.get("channel") for s in ok_signs}
    first_actor_ts = None
    sl = units_dir / "sessions.jsonl"
    if sl.is_file():
        for raw in sl.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if row.get("kind") == "session_start":
                ts = row.get("ts_iso")
                if ts and (first_actor_ts is None or ts < first_actor_ts):
                    first_actor_ts = ts
    max_sign_ts = max((s.get("signed_iso") or "" for s in ok_signs), default=None)
    order_ok = bool(max_sign_ts and first_actor_ts and max_sign_ts < first_actor_ts)
    checks["AC-08"] = {"approvals": len(ok_signs),
                       "channels": sorted(str(c) for c in channels),
                       "max_sign_ts": max_sign_ts,
                       "first_actor_session_ts": first_actor_ts,
                       "signs_before_first_unit": order_ok}
    if len(ok_signs) < 2 or not {"A", "B"}.issubset(channels):
        problems.append("AC-08 fewer than 2 APPROVE channel signs on current LOCK")
    if not order_ok:
        problems.append("AC-08 lock signs not earlier than first actor session")

    # AC-09 8 单元全部有效
    invalid_units = []
    missing_grade = []
    for u in prereg["units"]:
        q = u["unit_id"]; blind = u["blind_id"]
        r = results.get(q)
        if not r:
            invalid_units.append(f"{q}:MISSING")
            continue
        if (r.get("isolation") or {}).get("verdict") != IS.CLEAN:
            invalid_units.append(f"{q}:CONTAMINATED")
        if r.get("supplier_quota") or r.get("transient_failure"):
            invalid_units.append(f"{q}:SUPPLIER")
        if "INSTRUMENT_DEFECT" in (r.get("failure_classes") or []):
            invalid_units.append(f"{q}:INSTRUMENT_DEFECT")
        gp = units_dir / "grades" / f"{blind}.json"
        if not gp.is_file():
            missing_grade.append(q)
    checks["AC-09"] = {"units": len(results), "expected": 8,
                       "invalid_units": invalid_units,
                       "missing_grades": missing_grade}
    if len(results) != 8:
        problems.append(f"AC-09 units {len(results)} != 8")
    if invalid_units:
        problems.append(f"AC-09 invalid units: {invalid_units}")
    if missing_grade:
        problems.append(f"AC-09 missing hidden grades: {missing_grade}")

    # AC-10 续跑披露
    cont_ok = True
    for q, r in results.items():
        if not isinstance(r.get("continuation_count"), int):
            cont_ok = False
        if not isinstance(r.get("session_count"), int):
            cont_ok = False
    verdict_path = closeout_dir / "s2e1_verdict.json"
    verdict = _read(verdict_path) if verdict_path.is_file() else {}
    cont_in_verdict = all("continuation_count" in r for r in
                          verdict.get("per_question_table") or [])
    checks["AC-10"] = {"continuation_fields": cont_ok,
                       "continuation_in_verdict_table": cont_in_verdict,
                       "continuations": {q: r.get("continuation_count")
                                         for q, r in results.items()}}
    if not cont_ok or not cont_in_verdict:
        problems.append("AC-10 continuation disclosure incomplete")

    # AC-11 盲评归类齐全 + 分歧裁决（揭盲前）
    cls_files_ok = all((review_dir / f"classification_{ch}.json").is_file()
                       for ch in ("A", "B"))
    disagreements = cls.get("disagreements") or {}
    unadj = cls.get("unadjudicated_disagreements") or []
    adj_ok = True
    if disagreements:
        adj_path = review_dir / "adjudication.json"
        if not adj_path.is_file():
            adj_ok = False
        else:
            adj_doc = _read(adj_path)
            decisions = adj_doc.get("decisions") or {}
            # 只涉盲 ID 且覆盖所有分歧
            blind_set = {u["blind_id"] for u in prereg["units"]}
            if not set(decisions).issubset(blind_set):
                adj_ok = False
            if not set(disagreements).issubset(set(decisions)):
                adj_ok = False
    rows_n = len(cls.get("rows") or [])
    checks["AC-11"] = {"channels_present": cls_files_ok,
                       "rows": rows_n, "disagreements": len(disagreements),
                       "unadjudicated": unadj,
                       "adjudication_ok": adj_ok,
                       "classification_problems": cls.get("problems")}
    if not cls_files_ok or rows_n != 8 or unadj or cls.get("problems") or not adj_ok:
        problems.append("AC-11 classification/adjudication incomplete")

    # AC-12 判件含 E1–E5、功效声明、逐题表，且与明细重算一致
    required_keys = ("E1", "E2", "E3", "E4", "E5", "power_statement",
                     "per_question_table", "verdict")
    missing_keys = [k for k in required_keys if k not in verdict]
    recomp = {}
    if prereg_path.is_file() and units_dir.is_dir():
        try:
            recomputed = AC.analyze(prereg_path=prereg_path, units_dir=units_dir,
                                    review_dir=review_dir)
            recomp = {
                "e1_k": recomputed["E1"]["k"],
                "e2_all": recomputed["E2"]["all_thresholds_met"],
                "e3_tool_calls": recomputed["E3"]["total_tool_calls"],
                "e4_event_counts": recomputed["E4"]["event_counts"],
                "e5_support_rate": recomputed["E5"]["support_rate"],
            }
            match = (
                verdict.get("E1", {}).get("k") == recomputed["E1"]["k"]
                and verdict.get("E2", {}).get("all_thresholds_met")
                == recomputed["E2"]["all_thresholds_met"]
                and verdict.get("E3", {}).get("total_tool_calls")
                == recomputed["E3"]["total_tool_calls"]
                and verdict.get("E4", {}).get("event_counts")
                == recomputed["E4"]["event_counts"]
                and verdict.get("E5", {}).get("support_rate")
                == recomputed["E5"]["support_rate"]
            )
        except Exception as exc:  # noqa: BLE001
            match = False
            recomp = {"error": f"{type(exc).__name__}: {exc}"}
    else:
        match = False
    checks["AC-12"] = {"missing_keys": missing_keys,
                       "verdict": verdict.get("verdict"),
                       "recomputed": recomp, "recompute_match": bool(match),
                       "n_rows": len(verdict.get("per_question_table") or [])}
    if missing_keys:
        problems.append(f"AC-12 verdict missing {missing_keys}")
    if verdict.get("verdict") not in S.VERDICTS:
        problems.append("AC-12 verdict code invalid")
    if not match:
        problems.append("AC-12 verdict != recomputed analysis")
    if len(verdict.get("per_question_table") or []) != 8:
        problems.append("AC-12 per_question_table len != 8")

    # AC-13 四段式齐全 + 主张审计
    rep_missing = {}
    claims_missing = []
    for u in prereg["units"]:
        q = u["unit_id"]; blind = u["blind_id"]
        wr = units_dir / blind / "report.md"
        miss = HR.report_missing_sections(wr)
        if miss:
            rep_missing[q] = miss
        gp = units_dir / "grades" / f"{blind}.json"
        if not gp.is_file():
            claims_missing.append(f"{q}:NO_GRADE")
        else:
            g = _read(gp)
            if not isinstance(g.get("claims_audit"), dict):
                claims_missing.append(f"{q}:NO_CLAIMS_AUDIT")
    checks["AC-13"] = {"report_missing_sections": rep_missing,
                       "claims_audit_missing": claims_missing,
                       "e5_support_rate": verdict.get("E5", {}).get("support_rate")}
    if rep_missing:
        problems.append(f"AC-13 report sections missing: {list(rep_missing)}")
    if claims_missing:
        problems.append(f"AC-13 claims audit missing: {claims_missing}")

    # AC-15 三签绑终树 + 冷跑零新增红（日志重算，不信自报）
    from scripts.track.s2e1 import compare_cold_run as CCR
    head = _git("rev-parse", "HEAD")
    final_signs_path = closeout_dir / "signs.json"
    final_signs = _read(final_signs_path) if final_signs_path.is_file() else {}
    verdict_sha = _sha(verdict_path)
    final_rows = [s for s in final_signs.get("signs", [])
                  if s.get("head") == head
                  and str(s.get("verdict", "")).startswith("APPROVE")]
    roles = {s.get("role") for s in final_rows}
    verdict_bound = all(s.get("verdict_sha256") == verdict_sha for s in final_rows)
    presign_path = closeout_dir / "closure_check_presign.json"
    presign_sha = _sha(presign_path)
    presign_doc = _read(presign_path) if presign_path.is_file() else {}
    presign_consistent = (
        presign_doc.get("repo_head") == head
        and presign_doc.get("lock_sha256") == lv.get("lock_sha256"))
    closure_bound = (bool(presign_sha) and presign_consistent and all(
        s.get("closure_sha256") == presign_sha for s in final_rows))
    cold_log = closeout_dir / "cold_run.log"
    base_log = closeout_dir / "cold_run_baseline.log"
    compare_path = closeout_dir / "cold_run_compare.json"
    cold_compare = _read(compare_path) if compare_path.is_file() else {}
    cold_ok = bool(cold_compare.get("zero_new_red"))
    recomputed_new = None
    if cold_log.is_file() and base_log.is_file():
        try:
            cur = CCR.parse(cold_log)
            base = CCR.parse(base_log)
            recomputed_new = sorted(set(cur["failed"]) - set(base["failed"]))
            cold_ok = cold_ok and not recomputed_new
        except Exception as exc:  # noqa: BLE001
            cold_ok = False
            recomputed_new = f"error:{type(exc).__name__}"
    else:
        cold_ok = False
    checks["AC-15"] = {"head": head, "final_roles": sorted(str(r) for r in roles),
                       "n_final_signs": len(final_rows),
                       "verdict_sha_bound": verdict_bound,
                       "closure_sha_bound": closure_bound,
                       "presign_report_ok": bool(presign_doc.get("problems") == []),
                       "presign_consistent": bool(presign_consistent),
                       "cold_log": cold_log.is_file(),
                       "cold_zero_new_red": cold_ok,
                       "cold_recomputed_new_failures": recomputed_new,
                       "cold_compare": {k: cold_compare.get(k) for k in
                                        ("zero_new_red", "new_failures")}}
    if not presign:
        if not {"executor", "reviewer", "verifier"} <= roles:
            problems.append("AC-15 final three-role signs missing/not on HEAD")
        if not verdict_bound:
            problems.append("AC-15 final signs not bound to verdict sha")
        if not closure_bound or not checks["AC-15"]["presign_report_ok"]:
            problems.append("AC-15 final signs not bound to presign closure report")
    if not cold_log.is_file():
        problems.append("AC-15 cold run log missing")
    if not cold_ok:
        problems.append("AC-15 cold run not zero_new_red")

    # AC-16 零推送 + 环境（容器 0、显存 ≤200MiB）
    remote_contains = _git("branch", "-r", "--contains", "HEAD")
    origin_main = _git("rev-parse", "origin/main")
    containers = _containers()
    gpu = _gpu_used_mib()
    s2e1_containers = [c for c in containers if c.lower().startswith("s2e1-")]
    checks["AC-16"] = {"remote_contains_head": remote_contains,
                       "origin_main": origin_main,
                       "origin_main_unchanged": origin_main == BASE_COMMIT,
                       "containers": containers,
                       "s2e1_containers": s2e1_containers,
                       "gpu_used_mib": gpu}
    if remote_contains:
        problems.append(f"AC-16 HEAD already on remote: {remote_contains}")
    if origin_main != BASE_COMMIT:
        problems.append(f"AC-16 origin/main moved from {BASE_COMMIT[:7]}")
    if containers:
        problems.append(f"AC-16 leftover containers: {containers}")
    if s2e1_containers:
        problems.append(f"AC-16 leftover S2E1 containers: {s2e1_containers}")
    if gpu is not None and gpu > GPU_LIMIT_MIB:
        problems.append(f"AC-16 GPU {gpu} MiB > {GPU_LIMIT_MIB}")

    # AC-14 结案机判 problems 为空
    checks["AC-14"] = {"problems": list(problems), "empty": not problems}

    return {
        "schema": "simpraxis.rsi_s2e1.closure.v1",
        "created_iso": utc_now_iso_z(),
        "repo_head": head,
        "lock_sha256": lv.get("lock_sha256"),
        "problems": problems,
        "gaps": gaps,
        "checks": checks,
    }


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-E1 结案机判")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--lock", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG-LOCK.json"))
    ap.add_argument("--units-dir", default=str(rsi_s2e1_units_dir()))
    ap.add_argument("--review-dir", default=str(rsi_s2e1_review_dir()))
    ap.add_argument("--closeout-dir", default=str(rsi_s2e1_closeout_dir()))
    ap.add_argument("--instruments-root", default=str(rsi_s2e1_instruments_dir()))
    ap.add_argument("--exec-mode", default="docker", choices=("docker", "local"))
    ap.add_argument("--presign", action="store_true",
                    help="签名前预检：跳过三签自校验，产出供三签绑定的预检件")
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)
    report = check(prereg_path=Path(args.prereg), lock_path=Path(args.lock),
                   units_dir=Path(args.units_dir),
                   review_dir=Path(args.review_dir),
                   closeout_dir=Path(args.closeout_dir),
                   instruments_root=Path(args.instruments_root),
                   exec_mode=args.exec_mode, presign=args.presign)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        fsutil.atomic_write_text(Path(args.report), text, mode=0o600)
    print(text)
    return 0 if not report["problems"] else 3


if __name__ == "__main__":
    sys.exit(main())
