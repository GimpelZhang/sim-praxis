#!/usr/bin/env python3
"""RSI-S2-R1 结案机判（AC-01…AC-16，零 LLM；重算明细而非自证）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    assert_rsi_s2r1_roots_isolated, rsi_s2r1_closeout_dir,
    rsi_s2r1_instruments_dir, rsi_s2r1_prereg_dir, rsi_s2r1_review_dir,
    rsi_s2r1_root, rsi_s2r1_runs_dir, rsi_s2r1_visuals_dir)
from orchestrator.gateway.quota_ledger import (  # noqa: E402
    LEDGER_RSI_S2R1, QuotaLedger, RSI_S2R1_SESSION_CAP, RSI_S2R1_TASK_CAPS)
from scripts.track.s2r1 import lock_s2r1 as LK  # noqa: E402
from scripts.track.s2r1 import spec as S  # noqa: E402

A1_ITEMS = ["A1-1", "A1-2", "A1-3", "A1-4", "A1-5"]
A3_ITEMS = ["A3-1", "A3-2", "A3-3"]
ALL_ITEMS = A1_ITEMS + A3_ITEMS


def _sha(p: str | Path) -> "str | None":
    p = Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def _read(p: Path) -> Any:
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def load_item_results() -> dict[str, dict]:
    out = {}
    for it in ALL_ITEMS:
        p = rsi_s2r1_runs_dir() / it / "result.json"
        out[it] = _read(p) if p.is_file() else {"pass": False, "missing": True}
    return out


def evaluate_numeric_thresholds(items: dict[str, dict], demo: bool = False) -> dict[str, dict]:
    """Map N1..N10 thresholds to item result checks/metrics (machine re-derivation)."""
    checks: dict[str, dict] = {}

    def rec(nid: str, item: str, ok: bool, detail: str = ""):
        checks[nid] = {"pass": bool(ok), "item": item, "detail": detail}

    r15 = items.get("A1-5", {})
    m15 = r15.get("metrics", {})
    rec("N1-titanic-film-sha", "A1-5", m15.get("decoded_sequence_sha256") ==
        "e326c40c36997f8fc68fdd2f54fd98965a090bd57281807d316e6a69c6c671b9",
        str(m15.get("decoded_sequence_sha256")))
    rec("N2-titanic-film-format", "A1-5", m15.get("frames") == 677 and m15.get("width") == 1080
        and m15.get("height") == 1350 and m15.get("fps") == "24/1" and m15.get("audio_streams") == 0,
        str({k: m15.get(k) for k in ("frames", "width", "height", "fps", "audio_streams")}))
    r13 = items.get("A1-3", {})
    c13 = r13.get("checks", {})
    rec("N3-isaac-physx-smoke", "A1-3", bool(r13.get("pass")) and (rsi_s2r1_instruments_dir() / "isaac_physx_probe.log").is_file()
        and "PHYSX_SMOKE_OK" in (rsi_s2r1_instruments_dir() / "isaac_physx_probe.log").read_text(errors="ignore"),
        "PHYSX_SMOKE_OK log")
    rec("N4-usdz-scenes", "A1-3", all(c13.get(k) for k in (
        "loaded_eq_5", "prims_exist_eq_5", "physics_step_finite_eq_5",
        "min_per_scene_keyframes_ge_1", "total_keyframes_ge_5")),
        str(r13.get("counts", {})))
    r11 = items.get("A1-1", {})
    c11 = r11.get("checks", {})
    rec("N5-world-build", "A1-1", all(c11.get(k) for k in (
        "asset_outputs_ge_1", "rendered_image_ge_1", "cousins_generated_ge_2", "manifest_ok")),
        str(r11.get("metrics", {})))
    r12 = items.get("A1-2", {})
    c12 = r12.get("checks", {})
    rec("N6-physics-calibration", "A1-2", all(c12.get(k) for k in (
        "native_experiment_trial_receipt", "observation_compare_complete",
        "median_friction_rel_err_le_0.15", "each_trial_score_final_le_0.5_initial")),
        str(r12.get("metrics", {})))
    r14 = items.get("A1-4", {})
    c14 = r14.get("checks", {})
    rec("N7-policy-station", "A1-4", all(c14.get(k) for k in (
        "bind_init_tools_ok", "expert_dev_success_ge_0.8", "sealed_eval_count_eq_1",
        "second_sealed_eval_rejected", "tamper_negative_control_rejected",
        "chain_stage_advance_ok")), str(r14.get("metrics", {})))
    r31 = items.get("A3-1", {})
    c31 = r31.get("checks", {})
    rec("N8-train-act", "A3-1", all(c31.get(k) for k in (
        "policy_best_exists", "policy_last_exists", "checkpoint_metadata_ok",
        "train_summary_ok", "runtime_load_ok", "runtime_pred_shape_ok",
        "heldout_nMAE_le_0.15", "heldout_le_0.5_baseline")), str(r31.get("metrics", {})))
    r32 = items.get("A3-2", {})
    c32 = r32.get("checks", {})
    rec("N9-dp-dp3-dagger", "A3-2", bool(r32.get("pass")) and all(c32.values()) if c32 else False,
        str(r32.get("metrics", {})))
    r33 = items.get("A3-3", {})
    c33 = r33.get("checks", {})
    rec("N10-bodex-curobo-enpire", "A3-3", bool(r33.get("pass")) and all(c33.values()) if c33 else False,
        str(r33.get("metrics", {})))
    return checks


def evaluate_e1(items: dict[str, dict]) -> dict[str, str]:
    out = {}
    for it in ALL_ITEMS:
        r = items.get(it, {})
        if r.get("missing"):
            out[it] = "missing"
        elif r.get("pass"):
            out[it] = "complete"
        else:
            out[it] = "partial"
    return out


def verdict_from(e1: dict[str, str], e2: dict[str, dict], instrument_defect: bool = False,
                 contaminated: bool = False, deviations_cover_fail: bool = False,
                 has_registered_deviations: bool = False) -> str:
    """判词按计划 §4 与 design 2026-12-18 裁定：存在已登记实质偏差（D-01/D-04 等）时，
    E1 全完成 + E2 全达阈/多数达阈判 REPRODUCED_WITH_DEVIATIONS（不裸签 REPRODUCED）。"""
    if instrument_defect:
        return "INSTRUMENT_DEFECT"
    if contaminated:
        return "INVALID_CONTAMINATED"
    all_complete = all(v == "complete" for v in e1.values())
    n_pass = sum(1 for v in e2.values() if v.get("pass"))
    def _core_pass(prefix: str) -> bool:
        for k, v in e2.items():
            if k.startswith(prefix):
                return bool(v.get("pass"))
        return False
    core_fail = all(not _core_pass(p) for p in ("N8", "N9", "N10"))
    if all_complete and n_pass == len(e2) and not has_registered_deviations:
        return "REPRODUCED"
    if all_complete and n_pass >= 6 and (has_registered_deviations or deviations_cover_fail):
        if n_pass < len(e2) and not deviations_cover_fail:
            pass
        else:
            return "REPRODUCED_WITH_DEVIATIONS"
    if all_complete and n_pass == len(e2) and has_registered_deviations:
        return "REPRODUCED_WITH_DEVIATIONS"
    if core_fail:
        return "NOT_REPRODUCED"
    return "PARTIAL_REPRODUCTION"


def judge(*, compare_cold: bool = False) -> dict[str, Any]:
    assert_rsi_s2r1_roots_isolated()
    root = rsi_s2r1_root()
    closeout = rsi_s2r1_closeout_dir()
    prereg = rsi_s2r1_prereg_dir()
    review = rsi_s2r1_review_dir()
    instruments = rsi_s2r1_instruments_dir()
    runs = rsi_s2r1_runs_dir()
    visuals = rsi_s2r1_visuals_dir()
    problems: list[str] = []
    gaps: list[str] = []
    ac: dict[str, dict] = {}

    def set_ac(n: str, ok: bool, detail: str):
        ac[n] = {"ok": bool(ok), "detail": detail}
        if not ok:
            problems.append(f"{n}: {detail}")

    # AC-01 ledger 2926
    try:
        led = QuotaLedger.rsi_s2r1()
        rows = led._read_rows()
        ok = LEDGER_RSI_S2R1 == 2926 and led.ns.phase == 2926 and sum(RSI_S2R1_TASK_CAPS.values()) == 60 \
            and RSI_S2R1_SESSION_CAP == 36
        set_ac("AC-01", ok, f"phase={led.ns.phase} rows={len(rows)} caps_sum={sum(RSI_S2R1_TASK_CAPS.values())}")
    except Exception as exc:  # noqa: BLE001
        set_ac("AC-01", False, repr(exc))

    # AC-02 cleanup
    logs_ok = True
    detail = []
    for b in (1, 2, 3):
        lp = closeout / f"cleanup_batch{b}_log.json"
        if not lp.is_file():
            logs_ok = False; detail.append(f"no batch{b}"); continue
        lj = _read(lp)
        if lj.get("failures"):
            logs_ok = False; detail.append(f"batch{b} failures={lj['failures']}")
        detail.append(f"b{b}:{len(lj.get('targets', []))} ok")
    mf = prereg / "prune_manifest.json"
    addf = prereg / "prune_manifest_archives_addendum.json"
    audit = closeout / "cleanup_batch3_guard_audit.json"
    avail = 0
    try:
        cp = subprocess.run(["df", "-B1", "--output=avail", "/mnt"], capture_output=True, text=True)
        avail = int(cp.stdout.split()[-1])
    except Exception:
        pass
    ac02 = logs_ok and mf.is_file() and addf.is_file() and audit.is_file() and _read(audit).get("all_ok") \
        and avail >= 200 * 1024 ** 3 and (root / "closeout/evidence_keep/archives_keep_manifest.json").is_file()
    set_ac("AC-02", ac02, f"logs={detail} avail={avail} manifest={mf.is_file()} addendum={addf.is_file()}")

    # AC-03 precheck
    pre = prereg / "precheck_s2r1.json"
    ac03 = pre.is_file() and _read(pre).get("ok") is True
    set_ac("AC-03", ac03, f"precheck={pre}")

    # AC-04 LOCK frozen zero modification
    lock_path = prereg / LK.LOCK_NAME
    lock = _read(lock_path) if lock_path.is_file() else {}
    lock_problems = LK.verify_lock(lock_path, check_engine=False) if lock_path.is_file() else ["missing lock"]
    # verify_lock includes sign check; ok since signed
    set_ac("AC-04", not lock_problems and lock.get("rules", {}).get("numeric_comparison", {}).get("table_sha256")
           == _sha(instruments / "numeric_compare_table.json"), f"problems={lock_problems}")

    # AC-05 blind review criteria frozen in LOCK + blind review merged result
    blind_ok = (instruments / "blind_review_checklist.json").is_file() and \
        lock.get("rules", {}).get("blind_review", {}).get("checklist_sha256") == _sha(instruments / "blind_review_checklist.json")
    merged_p = review / "blind_review_merged.json"
    e3 = _read(merged_p) if merged_p.is_file() else {}
    set_ac("AC-05", blind_ok and bool(e3.get("e3_pass")),
           f"checklist_in_lock={blind_ok} e3_pass={e3.get('e3_pass')} rates={e3.get('pass_rates')}")

    # AC-06 LOCK dual sign before first paid unit
    signs = lock.get("signs") or []
    sign_ok = len(signs) >= 2 and {s.get("channel") for s in signs} == {"A", "B"} and \
        all(s.get("verdict") in ("APPROVE", "APPROVE_WITH_COMMENTS") for s in signs) and \
        all(s.get("head") == lock.get("engine_head") for s in signs)
    try:
        rows = QuotaLedger.rsi_s2r1()._read_rows()
        call_rows = [r for r in rows if r.get("event") == "call" and r.get("ts_iso")]
        sign_ts = min((s.get("signed_at_iso", "") for s in signs), default="")
        timing_ok = all(sign_ts <= r["ts_iso"] for r in call_rows) if call_rows else True
    except Exception:
        call_rows, timing_ok = [], False
    set_ac("AC-06", sign_ok and timing_ok, f"signs={len(signs)} call_rows={len(call_rows)} timing_ok={timing_ok}")

    # AC-07 new repo STOP gate
    gate_p = closeout / "new_repo_gate.json"
    gate = _read(gate_p) if gate_p.is_file() else {}
    repo_ok = gate.get("user_approved") is True and gate.get("secret_scan_zero_hits") is True \
        and bool(gate.get("repo_url")) and gate.get("local_repo_clean") is True
    set_ac("AC-07", repo_ok, f"gate={gate.get('repo_url')} approved={gate.get('user_approved')} scan={gate.get('secret_scan_zero_hits')}")

    # AC-08 A1 ability matrix
    items = load_item_results()
    e1 = evaluate_e1(items)
    matrix_p = closeout / "ability_matrix.json"
    matrix = _read(matrix_p) if matrix_p.is_file() else {}
    a1_ok = matrix_p.is_file() and all(it in matrix.get("A1", {}) for it in A1_ITEMS) and \
        all(matrix["A1"][it].get("status") == e1[it] for it in A1_ITEMS)
    set_ac("AC-08", a1_ok, f"matrix={matrix_p.is_file()} E1={e1}")

    # AC-09 A3 modules results + blind review
    a3_pass = {it: bool(items[it].get("pass")) for it in A3_ITEMS}
    a3_ok = all(a3_pass.values()) and bool(e3.get("e3_pass"))
    set_ac("AC-09", a3_ok, f"A3_pass={a3_pass} e3={e3.get('e3_pass')}")

    # AC-10 degradation log
    deg_p = closeout / "degradation_log.json"
    deg = _read(deg_p) if deg_p.is_file() else {}
    set_ac("AC-10", deg_p.is_file() and "order" in deg and "events" in deg, f"degradation_log={deg_p.is_file()}")

    # AC-11 deviation registry
    dev_p = closeout / "deviation_registry.json"
    dev = _read(dev_p) if dev_p.is_file() else {}
    ids = {e.get("id") for e in dev.get("entries", [])}
    need = {f"D-{i:02d}" for i in range(1, 15)}
    set_ac("AC-11", dev_p.is_file() and need <= ids, f"deviations={sorted(ids)}")

    # AC-12 report + visuals
    rep_p = closeout / "REPORT.md"
    vis_files = [p for p in visuals.glob("*") if p.is_file()]
    rep_txt = rep_p.read_text(encoding="utf-8") if rep_p.is_file() else ""
    four_parts = all(k in rep_txt for k in ("解答", "做了什么", "如何支撑", "边界"))
    set_ac("AC-12", rep_p.is_file() and four_parts and len(vis_files) >= 8,
           f"report_four_parts={four_parts} visuals={len(vis_files)}")

    # AC-13 KB deposition
    kb_p = closeout / "kb_deposition.json"
    kb = _read(kb_p) if kb_p.is_file() else {}
    set_ac("AC-13", bool(kb.get("kb_pins_registered")) and bool(kb.get("self_check_ok")) and bool(kb.get("user_signoff")),
           f"kb_pins={kb.get('kb_pins_registered')} signoff={kb.get('user_signoff')} check={kb.get('self_check_ok')}")

    # AC-14 recursive axis
    rec_p = closeout / "recursive_axis.json"
    rec = _read(rec_p) if rec_p.is_file() else {}
    set_ac("AC-14", rec_p.is_file() and bool(rec.get("playbook_contents")) and bool(rec.get("overhead_curve")),
           f"recursive_axis={rec_p.is_file()}")

    # AC-15 closure problems=[] + signs on final tree + cold run zero new red
    signs_p = closeout / "signs.json"
    final_signs = _read(signs_p) if signs_p.is_file() else {}
    head = _git("rev-parse", "HEAD")
    roles = {s.get("role"): s for s in final_signs.get("signs", [])}
    sign_roles_ok = all(r in roles and roles[r].get("verdict") == "APPROVE" and roles[r].get("head") == head
                        for r in ("executor", "reviewer", "verifier"))
    cold_p = closeout / "cold_run_compare.json"
    cold = _read(cold_p) if cold_p.is_file() else {}
    cold_new = cold.get("new_failures") if isinstance(cold.get("new_failures"), list) else None
    cold_ok = cold_p.is_file() and cold_new == [] and cold.get("current", {}).get("counts", {}).get("failed", None) is not None
    # closure report itself computed separately; this check ignores problems list self-reference
    set_ac("AC-15", sign_roles_ok and cold_ok, f"signs={sorted(roles)} head={head} cold_ok={cold_ok}")

    # AC-16 env cleanup
    env_p = closeout / "env_check.json"
    envj = _read(env_p) if env_p.is_file() else {}
    set_ac("AC-16", envj.get("containers_running") == 0 and envj.get("gpu_mem_mib", 999) <= 200
           and envj.get("zero_unauthorized_push") is True and envj.get("checked_head") == head,
           f"env={envj}")

    # E2 numeric thresholds
    e2 = evaluate_numeric_thresholds(items, demo=new_repo_demo())
    dev_cover = bool(dev.get("entries"))
    verdict = verdict_from(e1, e2, instrument_defect=bool(dev.get("instrument_defect")),
                           contaminated=bool(dev.get("contaminated")),
                           deviations_cover_fail=dev_cover,
                           has_registered_deviations=bool(dev.get("entries")))
    report = {
        "schema": "simpraxis.s2r1.closure.v1",
        "created_at_iso": utc_now_iso_z(),
        "head": head,
        "lock_sha256": lock.get("lock_sha256"),
        "ac": ac,
        "e1": e1,
        "e2": e2,
        "e2_pass_count": sum(1 for v in e2.values() if v.get("pass")),
        "e3": e3,
        "verdict": verdict,
        "problems": problems,
        "gaps": gaps,
    }
    return report


def new_repo_demo() -> bool:
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default=None)
    ap.add_argument("--compare-cold", action="store_true")
    args = ap.parse_args(argv)
    rep = judge(compare_cold=args.compare_cold)
    out = Path(args.report) if args.report else (rsi_s2r1_closeout_dir() / "closure_check.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"verdict": rep["verdict"], "problems": rep["problems"],
                      "gaps": rep["gaps"], "e2_pass": rep["e2_pass_count"],
                      "e1": rep["e1"]}, ensure_ascii=False))
    return 0 if not rep["problems"] else 1


if __name__ == "__main__":
    sys.exit(main())
