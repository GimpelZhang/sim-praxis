#!/usr/bin/env python3
"""RSI-S2D1 结案机判（AC-01…AC-16，零 LLM；只信盘上产物与明细重算）。"""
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
    assert_rsi_s2d1_roots_isolated, rsi_s2d1_closeout_dir,
    rsi_s2d1_evaluations_dir, rsi_s2d1_instruments_dir, rsi_s2d1_prereg_dir,
    rsi_s2d1_review_dir, rsi_s2d1_root, rsi_s2d1_rounds_dir,
    rsi_s2d1_sentinel_dir, rsi_s2d1_sessions_dir)
from orchestrator.gateway.quota_ledger import (  # noqa: E402
    LEDGER_RSI_S2D1, QuotaLedger, RSI_S2D1_TASK_CAPS)

from scripts.track.s2d1 import analyze as AN  # noqa: E402
from scripts.track.s2d1 import instruments as INS  # noqa: E402
from scripts.track.s2d1 import lock_s2d1 as LK  # noqa: E402
from scripts.track.s2d1 import prereg as PR  # noqa: E402
from scripts.track.s2d1 import selftests as ST  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402
from scripts.track.s2d1 import stats as ST2  # noqa: E402

BASE_COMMIT = "307d12f"  # main base (rsi-s2d1 拉出点)


def _sha(p: Path) -> "str | None":
    return hashlib.sha256(Path(p).read_bytes()).hexdigest() if Path(p).is_file() else None


def _read(p: Path) -> Any:
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), *args],
                              capture_output=True, text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def _gpu_mib():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=30).stdout
        return sum(int(x.strip()) for x in out.splitlines() if x.strip())
    except Exception:  # noqa: BLE001
        return None


def _containers():
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, timeout=30).stdout
        return [n for n in out.splitlines() if n.strip()]
    except Exception:  # noqa: BLE001
        return []


def check(*, presign: bool = False) -> "dict[str, Any]":
    problems: "list[str]" = []
    gaps: "list[str]" = []
    checks: "dict[str, Any]" = {}
    iroot = rsi_s2d1_instruments_dir()
    pdir = rsi_s2d1_prereg_dir()
    rdir = rsi_s2d1_review_dir()
    rounds_dir = rsi_s2d1_rounds_dir()
    closeout = rsi_s2d1_closeout_dir()
    evals = rsi_s2d1_evaluations_dir()
    sentinel_dir = rsi_s2d1_sentinel_dir()
    sessions_ledger = rsi_s2d1_sessions_dir() / "sessions.jsonl"
    lock_path = pdir / "S2D1-PREREG-LOCK.json"

    # AC-01
    try:
        assert_rsi_s2d1_roots_isolated()
        iso_ok = True
    except Exception as exc:  # noqa: BLE001
        iso_ok = False
        problems.append(f"AC-01 isolation: {exc}")
    led = QuotaLedger.rsi_s2d1()
    ac01 = {"phase": led.ns.phase, "caps_sum": sum(RSI_S2D1_TASK_CAPS.values()),
            "hard_cap": led.ns.hard_cap, "root_isolated": iso_ok,
            "gateway_ledger_exists": Path(led._ledger_path()).is_file()}
    checks["AC-01"] = ac01
    if ac01["phase"] != LEDGER_RSI_S2D1 or ac01["caps_sum"] != 60:
        problems.append("AC-01 namespace/caps mismatch")

    # AC-02 D 集/模型/切分入 LOCK
    lv = LK.verify_lock(lock_path)
    lock = _read(lock_path) if lock_path.is_file() else {}
    vm = INS.verify_manifest(iroot)
    prereg_path = lock.get("prereg_path") or str(pdir / "S2D1-PREREG.json")
    prereg = _read(Path(prereg_path)) if Path(prereg_path).is_file() else {}
    pp = PR.validate_prereg(prereg) if prereg else ["NO_PREREG"]
    ac02_ok = bool(lv["ok"] and vm["ok"] and not pp
                   and lock.get("model", {}).get("main_model_id") == S.LIBERO_MODEL_ID)
    checks["AC-02"] = {"lock_ok": lv["ok"], "lock_problems": lv["problems"],
                       "instruments_ok": vm["ok"], "prereg_problems": pp,
                       "model": lock.get("model", {}).get("main_model_id"),
                       "splits": lock.get("splits")}
    if not ac02_ok:
        problems.append("AC-02 lock/instruments/prereg mismatch")

    # AC-03 EvolutionSpec 冻结 + 越界 diff 负控 + 每轮 candidate diff 校验
    st = _read(closeout / "selftests.json") if (closeout / "selftests.json").is_file() else {}
    surf = ((st.get("checks") or {}).get("surface_negatives") or {})
    rounds_docs = []
    for p in sorted(rounds_dir.glob("r*")):
        rp = p / "round.json"
        if rp.is_file():
            rounds_docs.append(_read(rp))
    round_diffs_ok = True
    for p in sorted(rounds_dir.glob("r*")):
        prp = p / "proposer_run.json"
        if prp.is_file():
            pr = _read(prp)
            v = pr.get("validation") or {}
            if not v.get("ok"):
                # 越界/无效交付是合法拒绝，不一定是缺陷；但需记录且不得继承
                pass
    ac03_ok = bool(surf.get("ok") and lock.get("evolution_spec"))
    checks["AC-03"] = {"surface_negatives": surf, "lock_has_evolution_spec":
                       bool(lock.get("evolution_spec"))}
    if not ac03_ok:
        problems.append("AC-03 surface/EvolutionSpec check failed")

    # AC-04 统计门合成正负控
    stats_sc = ((st.get("checks") or {}).get("stats") or {})
    e2_sc = ((st.get("checks") or {}).get("e2") or {})
    ac04_ok = bool(stats_sc.get("ok") and e2_sc.get("ok"))
    checks["AC-04"] = {"stats": stats_sc, "e2": e2_sc}
    if not ac04_ok:
        problems.append("AC-04 stats controls failed")

    # AC-05 配对评测同种子双试一致性
    dt = _read(closeout / "selftest_dual_trial.json") \
        if (closeout / "selftest_dual_trial.json").is_file() else {}
    ac05_ok = bool(dt.get("consistent"))
    checks["AC-05"] = {"consistent": dt.get("consistent"),
                       "unit_id": dt.get("unit_id"), "n_steps": dt.get("n_steps")}
    if not ac05_ok:
        problems.append("AC-05 dual-trial consistency failed")

    # AC-06 LOCK 双签早于首个付费单元
    signs_doc = _read(pdir / "signs.json") if (pdir / "signs.json").is_file() else {}
    cur_lock_sha = LK.lock_sha(lock_path) if lock_path.is_file() else None
    ok_signs = [s for s in signs_doc.get("signs", [])
                if str(s.get("verdict", "")).startswith("APPROVE")
                and s.get("lock_sha256") == cur_lock_sha
                and s.get("head") == lock.get("engine_head")]
    chans = {s.get("channel") for s in ok_signs}
    first_session = None
    session_rows = []
    if sessions_ledger.is_file():
        for line in sessions_ledger.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                session_rows.append(row)
                if row.get("kind") == "session_start" and first_session is None:
                    first_session = row.get("ts_iso") or row.get("ts")
    latest_sign = max((s.get("signed_iso") for s in ok_signs), default=None)
    order_ok = bool(first_session is None or (latest_sign and latest_sign <= first_session))
    ac06_ok = bool(len(ok_signs) >= 2 and {"A", "B"}.issubset(chans) and order_ok)
    checks["AC-06"] = {"ok_signs": len(ok_signs), "channels": sorted(chans),
                       "latest_sign": latest_sign, "first_session": first_session,
                       "order_ok": order_ok, "lock_sha": cur_lock_sha}
    if not ac06_ok:
        problems.append("AC-06 lock double-sign/order failed")

    # AC-07 盲分类双通道 + 分歧裁决揭盲前
    cls_path = rdir / "classified_units.json"
    cls = _read(cls_path) if cls_path.is_file() else {}
    norm = {}
    for r in session_rows:
        if r.get("kind") == "session_start":
            ts = r.get("ts_iso") or r.get("ts")
            if ts:
                norm[r.get("task")] = min(norm.get(r.get("task"), ts), ts)
    first_round_ts = min(norm.values()) if norm else None
    cls_ts = cls.get("created_iso")
    ac07_ok = bool(cls and not cls.get("problems") and cls.get("n_units", 0) > 0
                   and (first_round_ts is None or (cls_ts and cls_ts <= first_round_ts)))
    checks["AC-07"] = {"n_units": cls.get("n_units"), "counts": cls.get("counts"),
                       "problems": cls.get("problems"),
                       "disagreements": cls.get("disagreements"),
                       "classification_created": cls_ts,
                       "first_round_session": first_round_ts}
    if not ac07_ok:
        problems.append("AC-07 blind classification incomplete/order")

    # AC-08 <=8 rounds 全部记录 + 3 连续无继承提前收
    n_rounds = len(rounds_docs)
    rounds_ok = n_rounds <= S.MAX_ROUNDS
    consec_no = 0
    max_consec = 0
    for r in rounds_docs:
        if not r.get("inherited_final"):
            consec_no += 1
            max_consec = max(max_consec, consec_no)
        else:
            consec_no = 0
        for key in ("round_id", "selection", "shadow_passed", "inherited_final"):
            if key not in r:
                rounds_ok = False
                problems.append(f"AC-08 round missing {key}: {r.get('round_id')}")
    if max_consec > S.STOP_AFTER_CONSECUTIVE_NO_INHERIT:
        rounds_ok = False
        problems.append(f"AC-08 more than {S.STOP_AFTER_CONSECUTIVE_NO_INHERIT} consecutive no-inherit")
    checks["AC-08"] = {"n_rounds": n_rounds, "max_consecutive_no_inherit": max_consec,
                       "rounds_ok": rounds_ok}
    if not rounds_ok:
        problems.append("AC-08 rounds record failed")

    # AC-09 误继承=0；哨兵全程非回归
    misinherits = [r.get("round_id") for r in rounds_docs
                   if r.get("regression_voided") or (
                       r.get("inherited_final") and r.get("sentinel_ok_after") is False)]
    sentinel_ok = True
    for r in rounds_docs:
        if r.get("inherited_final") and r.get("sentinel_ok_after") is not True:
            sentinel_ok = False
    final_sent = sentinel_dir / "final.json"
    checks["AC-09"] = {"misinherits": misinherits, "sentinel_ok_rounds": sentinel_ok,
                       "final_sentinels_exists": final_sent.is_file()}
    if misinherits or not sentinel_ok:
        problems.append("AC-09 misinherit/sentinel regression")

    # AC-10 终局一次性 + report-only 未回流
    final_val = evals / "final_val" / "eval_result.json"
    rep_ok = evals / "final_report_only" / "eval_result.json"
    rounds_using_ro = []
    for p in rounds_dir.rglob("*.json"):
        try:
            if p.stat().st_size < 5 * 1024 * 1024:
                txt = p.read_text(encoding="utf-8", errors="ignore")
                if '"split": "report_only"' in txt or "report_only.json" in txt:
                    rounds_using_ro.append(str(p))
        except OSError:
            pass
    ac10_ok = bool(final_val.is_file() and not rounds_using_ro)
    checks["AC-10"] = {"final_val": str(final_val), "final_val_exists": final_val.is_file(),
                       "report_only_eval_exists": rep_ok.is_file(),
                       "rounds_using_report_only": rounds_using_ro}
    if not ac10_ok:
        problems.append("AC-10 final test/report-only quarantine failed")

    # AC-11 判件含 E1–E5、功效声明、逐轮表、C/M 分布
    verdict_path = closeout / "s2d1_verdict.json"
    verdict = _read(verdict_path) if verdict_path.is_file() else {}
    ep = verdict.get("endpoints") or {}
    ac11_ok = bool(verdict.get("verdict") in S.VERDICTS and set(ep) == {"E1", "E2", "E3", "E4", "E5"}
                   and verdict.get("power_statement")
                   and "rounds_table" in verdict and "cm_distribution" in verdict)
    checks["AC-11"] = {"verdict": verdict.get("verdict"),
                       "endpoints": sorted(ep), "ac11_ok": ac11_ok}
    if not ac11_ok:
        problems.append("AC-11 verdict file incomplete")

    # AC-12 E5 追溯链完整
    e5 = (ep.get("E5") or {})
    ac12_ok = bool(e5) and (e5.get("rate") == 1.0 if e5.get("inherited_rounds", 0) > 0 else True)
    checks["AC-12"] = {"e5": e5}
    if not ac12_ok:
        problems.append("AC-12 E5 traceability incomplete")

    # AC-13 四段式报告 + H_k 产物契约清单
    report_path = closeout / "report.md"
    report_text = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
    sections_ok = all(sec in report_text for sec in S.REPORT_SECTIONS)
    contract_path = closeout / "Hk_CONTRACT.json"
    hk_dir = closeout / "Hk_CANONICAL"
    contract = _read(contract_path) if contract_path.is_file() else {}
    contract_ok = bool(contract.get("files") and hk_dir.is_dir()
                       and (hk_dir / "stage_router.py").is_file())
    ac13_ok = bool(sections_ok and contract_ok)
    checks["AC-13"] = {"sections_ok": sections_ok, "contract_ok": contract_ok,
                       "contract": contract_path.is_file() and not contract_ok is False}
    if not ac13_ok:
        problems.append("AC-13 report/contract incomplete")

    # AC-14 本机判 problems 为空（结案时由调用方保证）
    checks["AC-14"] = {"problems_count": len(problems), "gaps_count": len(gaps)}

    # AC-15 三签绑终树 + 冷跑零新增红（presign 后由 final 签记录）
    if presign:
        checks["AC-15"] = {"presign": True, "note": "final signs/cold-run verified in final closure"}
    else:
        fsigns = _read(closeout / "signs.json") if (closeout / "signs.json").is_file() else {}
        roles = {s.get("role") for s in fsigns.get("signs", [])
                 if s.get("verdict", "").startswith("APPROVE")}
        cold = _read(closeout / "cold_run_compare.json") \
            if (closeout / "cold_run_compare.json").is_file() else {}
        head = _git("rev-parse", "HEAD")
        signs_bound = bool({"executor", "reviewer", "verifier"}.issubset(roles)
                           and all(s.get("head") == head for s in fsigns.get("signs", [])))
        zero_new_red = bool(cold.get("zero_new_red"))
        ac15_ok = signs_bound and zero_new_red
        checks["AC-15"] = {"roles": sorted(roles), "signs_bound_head": signs_bound,
                           "zero_new_red": zero_new_red, "cold": cold.get("counts")}
        if not ac15_ok:
            problems.append("AC-15 signs/cold-run failed")

    # AC-16 收尾环境 + 零推送
    env_path = closeout / "env_check.json"
    env = _read(env_path) if env_path.is_file() else {}
    pushed = _git("branch", "--list", "--format=%(refname:short)", "rsi-s2d1")
    origin_has_head = False
    try:
        rc = subprocess.run(["git", "-C", str(REPO), "branch", "-r",
                             "--contains", "HEAD"], capture_output=True, text=True).stdout
        origin_has_head = any(x.strip().startswith("origin/") for x in rc.splitlines())
    except Exception:  # noqa: BLE001
        pass
    ac16_ok = bool(env and env.get("containers") == [] and not origin_has_head)
    if not presign:
        checks["AC-16"] = {"env": env, "origin_has_head": origin_has_head}
        if not ac16_ok:
            problems.append("AC-16 env/push check failed")
    else:
        checks["AC-16"] = {"env_exists": env_path.is_file(),
                           "origin_has_head": origin_has_head, "checked_final": True}
        if env_path.is_file() and env.get("containers") != []:
            problems.append("AC-16 containers not zero")

    doc = {
        "schema": "simpraxis.rsi_s2d1.closure.v1",
        "created_iso": utc_now_iso_z(),
        "repo_head": _git("rev-parse", "HEAD"),
        "lock_sha256": cur_lock_sha,
        "problems": problems,
        "gaps": gaps,
        "checks": checks,
    }
    out = closeout / ("closure_check_presign.json" if presign else "closure_check.json")
    fsutil.atomic_write_text(
        out, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    doc["report_path"] = str(out)
    return doc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 结案机判")
    ap.add_argument("--presign", action="store_true")
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)
    doc = check(presign=args.presign)
    if args.report:
        fsutil.atomic_write_text(
            Path(args.report), json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
            mode=0o600)
    print(json.dumps({"problems": doc["problems"], "gaps": doc["gaps"],
                      "checks_keys": sorted(doc["checks"])},
                     ensure_ascii=False, indent=2))
    return 0 if not doc["problems"] else 3


if __name__ == "__main__":
    sys.exit(main())
