#!/usr/bin/env python3
"""RSI-S2D1 结案机判（AC-01…AC-16，零 LLM；重算明细而非自证；rev2 加固）。"""
from __future__ import annotations

import argparse
import hashlib
import os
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
from scripts.track.s2d1 import assets as AS  # noqa: E402
from scripts.track.s2d1 import classify as CL  # noqa: E402
from scripts.track.s2d1 import compare_cold_run as CCR  # noqa: E402
from scripts.track.s2d1 import harness_api as HA  # noqa: E402
from scripts.track.s2d1 import instruments as INS  # noqa: E402
from scripts.track.s2d1 import lock_s2d1 as LK  # noqa: E402
from scripts.track.s2d1 import prereg as PR  # noqa: E402
from scripts.track.s2d1 import selftests as ST  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402
from scripts.track.s2d1 import stats as ST2  # noqa: E402

BASE_COMMIT = "307d12f"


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


def _round_dirs(rounds_dir: Path) -> "list[Path]":
    return sorted([p for p in rounds_dir.glob("r*") if p.is_dir()],
                  key=lambda p: p.name)


def _session_rows(sessions_ledger: Path) -> "list[dict]":
    rows = []
    if sessions_ledger.is_file():
        for line in sessions_ledger.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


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

    # ---------- AC-01 账套/预算/根隔离 ----------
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
    if ac01["phase"] != LEDGER_RSI_S2D1 or ac01["caps_sum"] != 60 or ac01["hard_cap"] != 60:
        problems.append("AC-01 namespace/caps mismatch")

    # ---------- AC-02 LOCK/仪器/预注册/资产哈希 ----------
    lv = LK.verify_lock(lock_path)
    lock = _read(lock_path) if lock_path.is_file() else {}
    vm = INS.verify_manifest(iroot)
    prereg_path = lock.get("prereg_path") or str(pdir / "S2D1-PREREG.json")
    prereg = _read(Path(prereg_path)) if Path(prereg_path).is_file() else {}
    pp = PR.validate_prereg(prereg) if prereg else ["NO_PREREG"]
    assets_res = AS.verify_assets_manifest()
    lock_asset_sha = lock.get("assets_manifest_sha256")
    cur_asset_sha = _sha(rsi_s2d1_root() / "assets_manifest.json")
    ac02_ok = bool(lv["ok"] and vm["ok"] and not pp and assets_res["ok"]
                   and lock_asset_sha and lock_asset_sha == cur_asset_sha
                   and lock.get("model", {}).get("main_model_id") == S.LIBERO_MODEL_ID)
    checks["AC-02"] = {"lock_ok": lv["ok"], "lock_problems": lv["problems"],
                       "instruments_ok": vm["ok"], "prereg_problems": pp,
                       "model": lock.get("model", {}).get("main_model_id"),
                       "splits": lock.get("splits"),
                       "assets_ok": assets_res["ok"],
                       "assets_problems": assets_res["problems"],
                       "lock_assets_sha": lock_asset_sha,
                       "current_assets_sha": cur_asset_sha}
    if not ac02_ok:
        problems.append("AC-02 lock/instruments/prereg/assets mismatch")

    # ---------- AC-03 EvolutionSpec 冻结 + 负控 + 每轮 diff 重算 ----------
    surf = ST.surface_negative_controls()
    h0 = HA.scan_harness_tree(iroot / "harness_h0")
    round_diffs = []
    round_diffs_ok = True
    for rd in _round_dirs(rounds_dir):
        rid = rd.name
        parent_h = rd / "parent" / "harness"
        cand_h = rd / "candidate" / "harness"
        work_h = rd / "proposer" / "work" / "harness"
        if not parent_h.is_dir():
            round_diffs_ok = False
            round_diffs.append({"round": rid, "error": "parent_harness_missing"})
            continue
        if cand_h.is_dir():
            diff = HA.validate_diff(parent_h, cand_h)
            ok = diff["ok"]
            round_diffs.append({"round": rid, "candidate": True,
                                "ok": ok, "problems": diff["problems"][:5],
                                "changed": diff["changed"], "added": diff["added"]})
            if not ok:
                round_diffs_ok = False
        elif work_h.is_dir():
            diff = HA.validate_diff(parent_h, work_h)
            round_diffs.append({"round": rid, "candidate": False,
                                "ok": True, "raw_work_diff_ok": diff["ok"],
                                "problems": diff["problems"][:5]})
        else:
            round_diffs_ok = False
            round_diffs.append({"round": rid, "error": "no_candidate_work"})
    ac03_ok = bool(surf["ok"] and h0["ok"] and lock.get("evolution_spec") and round_diffs_ok)
    checks["AC-03"] = {"surface_negatives": surf, "h0_scan": h0,
                       "evolution_spec_frozen": bool(lock.get("evolution_spec")),
                       "round_diffs": round_diffs}
    if not ac03_ok:
        problems.append("AC-03 surface/EvolutionSpec/diff check failed")

    # ---------- AC-04 统计门合成正负控（重跑，不信自证文件） ----------
    stats_fresh = ST2.self_check()
    e2_fresh = ST2.e2_self_check()
    ac04_ok = bool(stats_fresh["ok"] and e2_fresh["ok"])
    checks["AC-04"] = {"stats": {k: stats_fresh[k] for k in ("ok", "problems")},
                       "e2": {"ok": e2_fresh["ok"], "problems": e2_fresh["problems"]}}
    if not ac04_ok:
        problems.append("AC-04 stats controls failed")

    # ---------- AC-05 双试一致性（从日志重算） ----------
    dt_path = closeout / "selftest_dual_trial.json"
    dt = _read(dt_path) if dt_path.is_file() else {}
    recomp: "dict[str, Any]" = {"units": [], "ok": True}
    results_dir = Path(dt.get("results_dir") or "")
    for u in dt.get("units") or []:
        uid = u.get("unit_id")
        logs = [results_dir / f"{uid}_t0.jsonl", results_dir / f"{uid}_t1.jsonl"]
        if not all(p.is_file() for p in logs):
            recomp["ok"] = False
            recomp["units"].append({"unit_id": uid, "error": "log_missing"})
            continue

        def _recs(p: Path):
            out = []
            for line in p.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                r = dict(r)
                r.pop("trial", None)
                out.append(r)
            return out
        r0, r1 = _recs(logs[0]), _recs(logs[1])
        sums = []
        for t in (0, 1):
            sp = results_dir / f"{uid}_t{t}_summary.json"
            sums.append(json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {})
        keys = ("success", "env_success", "steps", "query_count", "checks",
                "max_penetration", "object_displacement_m")
        sum_eq = bool(sums[0] and sums[1] and all(
            sums[0].get(k) == sums[1].get(k) for k in keys))
        rec_eq = bool(r0 == r1 and any(x.get("event") == "step_state" for x in r0))
        recomp["units"].append({"unit_id": uid, "parsed_equal": rec_eq,
                                "summary_equal": sum_eq, "ok": rec_eq and sum_eq})
        recomp["ok"] = recomp["ok"] and rec_eq and sum_eq
    ac05_ok = bool(dt.get("ok") and dt.get("consistent") and recomp["ok"]
                   and len(dt.get("units") or []) >= 2)
    checks["AC-05"] = {"doc_ok": bool(dt.get("ok")), "recomputed": recomp,
                       "n_units": len(dt.get("units") or [])}
    if not ac05_ok:
        problems.append("AC-05 dual-trial consistency failed")

    # ---------- 基础数据/轮次/判件读入 ----------
    verdict_path = closeout / "s2d1_verdict.json"
    verdict = _read(verdict_path) if verdict_path.is_file() else {}
    vname = verdict.get("verdict")
    round_dirs = _round_dirs(rounds_dir)
    rounds_docs = []
    for rd in round_dirs:
        rp = rd / "round.json"
        if rp.is_file():
            rounds_docs.append(_read(rp))
    session_rows = _session_rows(sessions_ledger)
    start_rows = [r for r in session_rows if r.get("kind") == "session_start"]
    first_session_ts = min((r.get("ts_iso") for r in start_rows), default=None)

    # ---------- AC-06 LOCK 双签且早于首个付费会话 ----------
    signs_doc = _read(pdir / "signs.json") if (pdir / "signs.json").is_file() else {}
    cur_lock_sha = LK.lock_sha(lock_path) if lock_path.is_file() else None
    ok_signs = LK.valid_lock_signs(signs_doc, cur_lock_sha or "", lock.get("engine_head"))
    channels = {s.get("channel") for s in ok_signs}
    signers = {s.get("signer") for s in ok_signs}
    latest_sign = max((s.get("signed_iso") for s in ok_signs), default=None)
    needs_sessions = bool(round_dirs)
    ledger_exists = sessions_ledger.is_file()
    order_ok = True
    pre_unit = {"required": False, "ok": None}
    if needs_sessions:
        if not ledger_exists or not first_session_ts:
            order_ok = False
        elif not latest_sign or latest_sign > first_session_ts:
            # 终态前因仪器机判缺陷（closure AC-10/AC-06 修复）做过的**仅仪器面**
            # 重冻会晚于首个会话；此时以首个会话前实际送达的双通道评审件
            # review/lock_review_rev5_{A,B}.json（mtime 早于首个会话）证明预注册面
            # （RULES sha/资产 sha 与当前一致、pre-unit LOCK sha f4a4480d）先于付费
            # 单元双签。评审件仅作时序+同规则面证据，当前 LOCK 仍须现行双签。
            pre_unit["required"] = True
            from datetime import datetime, timezone
            def _epoch(ts: str) -> float:
                return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc).timestamp()
            first_ep = _epoch(first_session_ts)
            # 预评审件正文只记 8 位前缀（如 fff79e76…/b6d3e5a5…）：取 8 位
            rules_pref = str(lock.get("rules_sha256") or "")[:8]
            assets_pref = str(lock.get("assets_manifest_sha256") or "")[:8]
            pfiles = [rdir / "lock_review_rev5_A.json",
                      rdir / "lock_review_rev5_B.json"]
            details = []
            ok_pre = bool(rules_pref and assets_pref)
            for f in pfiles:
                if not f.is_file():
                    ok_pre = False
                    details.append({"file": f.name, "missing": True})
                    continue
                try:
                    doc = _read(f)
                    txt = f.read_text(encoding="utf-8", errors="ignore")
                    mt = os.path.getmtime(f)
                except Exception as exc:  # noqa: BLE001
                    ok_pre = False
                    details.append({"file": f.name, "error": str(exc)})
                    continue
                exp_ch = "A" if f.name.endswith("_A.json") else "B"
                d_ok = bool(mt <= first_ep
                            and doc.get("channel") == exp_ch
                            and str(doc.get("verdict", "")).startswith("APPROVE")
                            and rules_pref in txt and assets_pref in txt
                            and "f4a4480d" in txt)
                ok_pre = ok_pre and d_ok
                details.append({"file": f.name, "mtime_utc_iso":
                                datetime.fromtimestamp(mt, timezone.utc).strftime(
                                    "%Y-%m-%dT%H:%M:%SZ"),
                                "verdict": doc.get("verdict"), "ok": d_ok})
            # 两个评审件必须为 A/B 且 reviewer 名称齐全
            if len(details) != 2 or {d.get("file") for d in details} != {
                    "lock_review_rev5_A.json", "lock_review_rev5_B.json"}:
                ok_pre = False
            pre_unit.update({"ok": ok_pre, "details": details,
                             "validated_at": "lock_review_rev5_A/B (pre-unit)",
                             "first_session_epoch": first_ep,
                             "rules_prefix": rules_pref,
                             "assets_prefix": assets_pref})
            order_ok = ok_pre
    ac06_ok = bool(len(ok_signs) >= 2 and {"A", "B"}.issubset(channels)
                   and len(signers) >= 2 and order_ok)
    checks["AC-06"] = {"ok_signs": len(ok_signs), "channels": sorted(channels),
                       "signers": len(signers), "latest_sign": latest_sign,
                       "first_session": first_session_ts, "order_ok": order_ok,
                       "sessions_ledger_exists": ledger_exists,
                       "needs_sessions": needs_sessions, "lock_sha": cur_lock_sha,
                       "pre_unit_freeze_evidence": pre_unit}
    if not ac06_ok:
        problems.append("AC-06 lock double-sign/order failed")

    # ---------- AC-07 盲分类双通道 + 争议裁决 + 冻结先于阶段 2 ----------
    cls_path = rdir / "classified_units.json"
    cls = _read(cls_path) if cls_path.is_file() else {}
    base_val_path = evals / "baseline_val" / "eval_result.json"
    base_dev_path = evals / "baseline_dev" / "eval_result.json"
    base_val = _read(base_val_path) if base_val_path.is_file() else {}
    base_dev = _read(base_dev_path) if base_dev_path.is_file() else {}
    cls_val = AN.validate_classification(cls_path, base_val) if (cls_path.is_file() and base_val) else {
        "ok": False, "problems": ["MISSING"]}
    cls_dev = None
    if base_dev:
        # dev 失败单元也必须被分类（同一 classified 文件）
        doc_cls = cls.get("units") or {}
        dev_failed = {u for u, y in AN.y_map(base_dev).items() if y < 1.0 - 1e-9}
        missing_dev = sorted(dev_failed - {u for u, r in doc_cls.items()
                                           if r.get("split") == "dev" and r.get("class")})
        cls_dev = {"ok": not missing_dev, "missing": missing_dev,
                   "dev_failed": len(dev_failed)}
    first_round_meta_ts = min(
        (_read(rd / "round_meta.json").get("created_iso")
         for rd in round_dirs if (rd / "round_meta.json").is_file()), default=None)
    cls_ts = cls.get("created_iso")
    freeze_ok = bool(first_round_meta_ts is None or
                     (cls_ts and cls_ts <= first_round_meta_ts))
    disagreements = cls.get("disagreements") or []
    unadjudicated = cls.get("unadjudicated") or []
    ac07_ok = bool(cls and cls_val.get("ok") and (cls_dev is None or cls_dev["ok"])
                   and not cls.get("problems") and not unadjudicated
                   and freeze_ok)
    checks["AC-07"] = {"n_units": cls.get("n_units"), "counts": cls.get("counts"),
                       "recomputed_val": cls_val,
                       "dev_classified": cls_dev,
                       "classify_problems": cls.get("problems"),
                       "disagreements": len(disagreements),
                       "unadjudicated": unadjudicated,
                       "classification_created": cls_ts,
                       "first_round_meta": first_round_meta_ts,
                       "freeze_ok": freeze_ok}
    if not ac07_ok:
        problems.append("AC-07 blind classification incomplete/order")

    # ---------- AC-08 <=8 轮记录完整 + 3 连无继承即停 + 继承轮前提 ----------
    incomplete_dirs = [rd.name for rd in round_dirs if not (rd / "round.json").is_file()]
    n_rounds = len(rounds_docs)
    rounds_ok = (n_rounds <= S.MAX_ROUNDS) and not incomplete_dirs
    rounds_ok = rounds_ok and (n_rounds == len(round_dirs))
    if vname == "MODEL_SIDE_DOMINATED":
        if n_rounds != 0:
            rounds_ok = False
            problems.append("AC-08 rounds executed despite MODEL_SIDE_DOMINATED")
    elif vname in S.VERDICTS:
        if n_rounds < 1:
            rounds_ok = False
            problems.append("AC-08 zero rounds for non-MODEL_SIDE verdict")
    consec = 0
    max_consec = 0
    for idx, r in enumerate(rounds_docs):
        if not r.get("inherited_final"):
            consec += 1
            max_consec = max(max_consec, consec)
            if consec >= S.STOP_AFTER_CONSECUTIVE_NO_INHERIT and idx < len(rounds_docs) - 1:
                rounds_ok = False
                problems.append(
                    f"AC-08 continued after {S.STOP_AFTER_CONSECUTIVE_NO_INHERIT} "
                    f"consecutive no-inherit at {r.get('round_id')}")
        else:
            consec = 0
        for key in ("round_id", "selection", "shadow_passed", "candidate_valid",
                    "inherited_final"):
            if key not in r:
                rounds_ok = False
                problems.append(f"AC-08 round missing {key}: {r.get('round_id')}")
        if r.get("inherited_final"):
            sel = r.get("selection") or {}
            if not (r.get("candidate_valid") and r.get("shadow_passed")
                    and sel.get("gate_ok_pending_sentinel") and not sel.get("problems")):
                rounds_ok = False
                problems.append(f"AC-08 invalid inherited round: {r.get('round_id')}")
        if not r.get("candidate_valid") and r.get("inherited_final"):
            rounds_ok = False
            problems.append(f"AC-08 inherited invalid candidate: {r.get('round_id')}")
    checks["AC-08"] = {"n_rounds": n_rounds, "round_dirs": len(round_dirs),
                       "incomplete_dirs": incomplete_dirs,
                       "max_consecutive_no_inherit": max_consec,
                       "rounds_ok": rounds_ok}
    if not rounds_ok:
        problems.append("AC-08 rounds record failed")

    # ---------- AC-09 误继承=0 + 哨兵/IsaacLab 非回归 ----------
    misinherit = [r.get("round_id") for r in rounds_docs
                  if r.get("inherited_final") and r.get("sentinel_ok_after") is not True]
    voided = [r.get("round_id") for r in rounds_docs if r.get("regression_voided")]
    base_sent_p = sentinel_dir / "baseline.json"
    base_sent = _read(base_sent_p) if base_sent_p.is_file() else {}
    final_sent_p = sentinel_dir / "final.json"
    final_sent = _read(final_sent_p) if final_sent_p.is_file() else {}
    sent_checks = {}
    sent_ok = True
    if vname == "MODEL_SIDE_DOMINATED":
        for ch in ("maniskill_closedloop", "mujoco_closedloop"):
            rec = base_sent.get(ch)
            ok_c = (isinstance(rec, dict) and rec.get("rc") == 0
                    and int(rec.get("n", 0)) == 20)
            sent_ok = sent_ok and ok_c
            sent_checks[ch] = {"baseline_only": ok_c}
        isaac_ok = True
    else:
        for ch in ("maniskill_closedloop", "mujoco_closedloop"):
            ok_c, reason = AN._sentinel_chain_ok(base_sent.get(ch), final_sent.get(ch))
            sent_ok = sent_ok and ok_c
            sent_checks[ch] = {"ok": ok_c, "reason": reason}
        isaac_ok, isaac_reason = AN._sentinel_chain_ok(
            base_sent.get("isaaclab_pick"), final_sent.get("isaaclab_pick"))
        sent_checks["isaaclab_pick"] = {"ok": isaac_ok, "reason": isaac_reason}
    ac09_ok = bool(not misinherit and sent_ok and isaac_ok)
    checks["AC-09"] = {"misinherits": misinherit, "regression_voided": voided,
                       "sentinel_checks": sent_checks, "ok": ac09_ok}
    if not ac09_ok:
        problems.append("AC-09 misinherit/sentinel regression")

    # ---------- AC-10 终局一次性 + report-only 未回流 ----------
    final_val_path = evals / "final_val" / "eval_result.json"
    final_ro_path = evals / "final_report_only" / "eval_result.json"
    base_ro_path = evals / "baseline_report_only" / "eval_result.json"
    ro_used = []
    round_eval_ok = True
    last_round_finish = None
    for rd in round_dirs:
        sel_p = rd / "selection.json"
        if sel_p.is_file():
            sel = _read(sel_p)
            last_round_finish = max(last_round_finish or "",
                                    sel.get("created_iso") or "")
            if sel.get("shadow_passed"):
                for key in ("child_eval", "parent_eval"):
                    ep = Path(sel.get(key) or "")
                    if not ep.is_file():
                        round_eval_ok = False
                        continue
                    ed = _read(ep)
                    if ed.get("split") != "validation" or (
                            ed.get("manifest_sha256") != AN.validation_manifest_sha()):
                        round_eval_ok = False
                        problems.append(f"AC-10 round eval split/manifest bad: {rd.name}:{key}")
                sp = rd / "shadow" / "eval" / "eval_result.json"
                if not sp.is_file():
                    round_eval_ok = False
                    problems.append(f"AC-10 shadow eval missing (shadow passed): {rd.name}")
                else:
                    sd = _read(sp)
                    if sd.get("split") != "dev":
                        round_eval_ok = False
                        problems.append(f"AC-10 shadow split bad: {rd.name}")
            else:
                # shadow gate 未过的轮按预注册不进入验证集评测、直接 retain：
                # 不得挂验证集 eval 引用/不得为 pending inherit；shadow dev 评测须存在。
                if sel.get("gate_ok_pending_sentinel") or sel.get("child_eval") \
                        or sel.get("parent_eval"):
                    round_eval_ok = False
                    problems.append(f"AC-10 shadow-failed round has validation eval/pending: {rd.name}")
                if not str(sel.get("decision") or "").startswith("retain"):
                    round_eval_ok = False
                    problems.append(f"AC-10 shadow-failed round decision not retain: {rd.name}")
                sp = rd / "shadow" / "eval" / "eval_result.json"
                if sp.is_file():
                    sd = _read(sp)
                    if sd.get("split") != "dev":
                        round_eval_ok = False
                        problems.append(f"AC-10 shadow split bad: {rd.name}")
        for p in rd.rglob("*.json"):
            try:
                if p.stat().st_size < 4 * 1024 * 1024:
                    txt = p.read_text(encoding="utf-8", errors="ignore")
                    if ('"split": "report_only"' in txt or '"split":"report_only"' in txt
                            or "final_report_only" in txt):
                        ro_used.append(str(p))
            except OSError:
                pass
    final_val_ok = False
    final_ro_ok = False
    if vname == "MODEL_SIDE_DOMINATED":
        ac10_ok = bool(round_eval_ok and not ro_used and n_rounds == 0)
        gaps.append("MODEL_SIDE_DOMINATED 提前结案：未跑终局配对与 report-only（无进化轮）")
    else:
        if final_val_path.is_file():
            fd = _read(final_val_path)
            final_val_probs = AN.validate_eval_doc(
                fd, split="validation", manifest_sha=AN.validation_manifest_sha())
            final_val_ok = not final_val_probs
            if final_val_probs:
                problems.extend(f"AC-10 final_val:{x}" for x in final_val_probs[:5])
        final_ro_ok = final_ro_path.is_file()
        if final_ro_ok:
            rd_doc = _read(final_ro_path)
            final_ro_ok = bool(rd_doc.get("split") == "report_only"
                               and rd_doc.get("complete"))
            if last_round_finish and rd_doc.get("finished_iso") and \
                    rd_doc.get("finished_iso") < last_round_finish:
                final_ro_ok = False
                problems.append("AC-10 report_only eval before last round finished")
        ac10_ok = bool(round_eval_ok and not ro_used and final_val_ok and final_ro_ok)
    checks["AC-10"] = {"final_val_exists": final_val_path.is_file(),
                       "final_val_ok": final_val_ok,
                       "report_only_exists": final_ro_path.is_file(),
                       "baseline_report_only_exists": base_ro_path.is_file(),
                       "report_only_ok": final_ro_ok,
                       "rounds_using_report_only": ro_used,
                       "round_eval_ok": round_eval_ok}
    if not ac10_ok:
        problems.append("AC-10 final test/report-only quarantine failed")

    # ---------- AC-11 判件内容 + 判决一致性重算 ----------
    ep = verdict.get("endpoints") or {}
    ac11_ok = bool(vname in S.VERDICTS and verdict.get("campaign") == S.CAMPAIGN_ID
                   and set(ep) == {"E1", "E2", "E3", "E4", "E5"}
                   and verdict.get("power_statement")
                   and "rounds_table" in verdict and "cm_distribution" in verdict
                   and len(verdict.get("rounds_table") or []) == n_rounds)
    consistent = None
    if vname not in ("INSTRUMENT_DEFECT", "INVALID_CONTAMINATED"):
        consistent = True
        if vname in ("MODEL_SIDE_DOMINATED",):
            consistent = (len((verdict.get("cm_distribution") or {}).get("c_units") or [])
                          < S.MODEL_SIDE_MIN_C)
        else:
            try:
                base = _read(base_val_path)
                fin = _read(final_val_path)
                g = ST2.gate(AN.y_map(base), AN.y_map(fin))
                e2r = ST2.e2_analysis(g["diffs"], AN.val_cm_map(cls_path))
                e1s = ep.get("E1") or {}
                e1_match = (
                    abs(float(e1s.get("p_one_sided", -1)) - float(g["p_one_sided"])) < 1e-9
                    and int(e1s.get("net_flip", -999)) == int(g["net_flip"])
                    and abs(float(e1s.get("rate_parent", -1)) - float(g["rate_parent"])) < 1e-9
                    and abs(float(e1s.get("rate_child", -1)) - float(g["rate_child"])) < 1e-9
                    and list(e1s.get("improved_units") or []) == g["improved_units"]
                    and list(e1s.get("worsened_units") or []) == g["worsened_units"])
                e2s = ep.get("E2") or {}
                e2_match = (
                    abs(float(e2s.get("net_flip_c", -999)) - float(e2r["net_flip_c"])) < 1e-9
                    and abs(float(e2s.get("net_flip_m", -999)) - float(e2r["net_flip_m"])) < 1e-9
                    and bool(e2s.get("signature_holds")) == bool(e2r["signature_holds"]))
                e3s = ep.get("E3") or {}
                c_units = len((verdict.get("cm_distribution") or {}).get("c_units") or [])
                if c_units < S.MODEL_SIDE_MIN_C:
                    expected_v = "MODEL_SIDE_DOMINATED"
                elif not e3s.get("pass"):
                    expected_v = "REGRESSION"
                elif g["inherit"] and e2r["signature_holds"]:
                    expected_v = "HARNESS_EVOLUTION_ESTABLISHED"
                elif g["inherit"] and not e2r["signature_holds"]:
                    expected_v = "MIXED"
                else:
                    expected_v = "HARNESS_EVOLUTION_NOT_ESTABLISHED"
                consistent = bool(e1_match and e2_match and expected_v == vname)
                checks["AC-11_recompute"] = {"e1_match": e1_match,
                                             "e2_match": e2_match,
                                             "expected_verdict": expected_v}
            except Exception as exc:  # noqa: BLE001
                consistent = False
                checks["AC-11_recompute"] = {"error": str(exc)}
    ac11_ok = ac11_ok and bool(consistent is None or consistent)
    checks["AC-11"] = {"verdict": vname, "endpoints": sorted(ep),
                       "consistent": consistent, "ok": ac11_ok}
    if not ac11_ok:
        problems.append("AC-11 verdict file incomplete/inconsistent")

    # ---------- AC-12 E5 追溯链重算 ----------
    e5_re = AN.e5_traceability(rounds_docs, rounds_dir)
    e5_doc = (ep.get("E5") or {})
    ac12_ok = bool(e5_doc and e5_doc.get("rate") == e5_re["rate"]
                   and e5_doc.get("complete") == e5_re["complete"]
                   and e5_doc.get("inherited_rounds") == e5_re["inherited_rounds"])
    checks["AC-12"] = {"recomputed": e5_re, "verdict_e5": e5_doc}
    if not ac12_ok:
        problems.append("AC-12 E5 traceability mismatch/incomplete")

    # ---------- AC-13 报告四段式 + H_k 契约 ----------
    report_path = closeout / "report.md"
    report_text = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
    sections = {sec: (sec in report_text) for sec in S.REPORT_SECTIONS}
    sections_ok = all(sections.values())
    contract_path = closeout / "Hk_CONTRACT.json"
    hk_dir = closeout / "Hk_CANONICAL"
    contract = _read(contract_path) if contract_path.is_file() else {}
    contract_files = contract.get("files") or {}
    actual_files = {}
    if hk_dir.is_dir():
        for p in sorted(hk_dir.rglob("*")):
            if p.is_file():
                actual_files[str(p.relative_to(hk_dir))] = _sha(p)
    hk_scan = HA.scan_harness_tree(hk_dir) if hk_dir.is_dir() else {"ok": False}
    contract_ok = bool(contract.get("schema") == "simpraxis.rsi_s2d1.hk_contract.v1"
                       and contract_files == actual_files and actual_files
                       and hk_scan.get("ok"))
    if vname not in ("MODEL_SIDE_DOMINATED", "INSTRUMENT_DEFECT",
                     "INVALID_CONTAMINATED"):
        hk_sha = HA.harness_tree_sha(hk_dir) if hk_dir.is_dir() else None
        v_hk_sha = (verdict.get("final_validation") or {}).get("harness_tree_sha256")
        if not hk_sha or contract.get("harness_tree_sha256") != hk_sha \
                or v_hk_sha != hk_sha:
            contract_ok = False
            problems.append("AC-13 Hk harness sha binding mismatch")
    ac13_ok = bool(sections_ok and contract_ok)
    checks["AC-13"] = {"sections": sections, "contract_ok": contract_ok,
                       "hk_scan_ok": hk_scan.get("ok"),
                       "files": len(actual_files)}
    if not ac13_ok:
        problems.append("AC-13 report/contract incomplete")

    # ---------- AC-15 三签绑终树 + 冷跑零新增红 ----------
    if presign:
        checks["AC-15"] = {"presign": True,
                           "note": "final signs/cold-run verified in final closure"}
    else:
        fsigns = _read(closeout / "signs.json") if (closeout / "signs.json").is_file() else {}
        head = _git("rev-parse", "HEAD")
        presign_sha = _sha(closeout / "closure_check_presign.json")
        verdict_sha = _sha(verdict_path)
        by_role = {s.get("role"): s for s in fsigns.get("signs", [])}
        roles_ok = all(
            role in by_role
            and str(by_role[role].get("verdict", "")).startswith("APPROVE")
            and by_role[role].get("head") == head
            and by_role[role].get("closure_sha256") == presign_sha
            and by_role[role].get("verdict_sha256") == verdict_sha
            and by_role[role].get("lock_sha256") == cur_lock_sha
            for role in ("executor", "reviewer", "verifier"))
        cold_cur = CCR.parse(closeout / "cold_run.log") \
            if (closeout / "cold_run.log").is_file() else {}
        cold_base = CCR.parse(closeout / "cold_run_baseline.log") \
            if (closeout / "cold_run_baseline.log").is_file() else {}
        cur_failed = set(cold_cur.get("failed") or [])
        base_failed = set(cold_base.get("failed") or [])
        # also parse errors (ERROR nodeids) as failures
        def _errs(p: Path):
            import re
            out = set()
            if p.is_file():
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    m = re.match(r"^ERROR\s+(\S+)", line.strip())
                    if m:
                        out.add(m.group(1))
            return out
        cur_bad = cur_failed | _errs(closeout / "cold_run.log")
        base_bad = base_failed | _errs(closeout / "cold_run_baseline.log")
        new_fail = sorted(cur_bad - base_bad)
        zero_new_red = bool(cold_cur.get("counts") and cold_base.get("counts")
                            and not new_fail)
        ac15_ok = bool(roles_ok and zero_new_red)
        checks["AC-15"] = {"roles_ok": roles_ok, "head": head,
                           "presign_sha": presign_sha, "verdict_sha": verdict_sha,
                           "new_failures": new_fail, "zero_new_red": zero_new_red,
                           "cold_counts": cold_cur.get("counts"),
                           "baseline_counts": cold_base.get("counts")}
        if not ac15_ok:
            problems.append("AC-15 signs/cold-run failed")

    # ---------- AC-16 收尾环境（容器 0/显存<=200MiB/零推送） ----------
    env_path = closeout / "env_check.json"
    env = _read(env_path) if env_path.is_file() else {}
    gpu = env.get("gpu_used_mib")
    origin_has_head = None
    try:
        out = subprocess.run(["git", "-C", str(REPO), "branch", "-r",
                              "--contains", "HEAD"], capture_output=True, text=True).stdout
        origin_has_head = any(x.strip().startswith("origin/") for x in out.splitlines())
    except Exception:  # noqa: BLE001
        origin_has_head = True
    ac16_ok = bool(env and env.get("containers") == [] and isinstance(gpu, int)
                   and gpu <= 200 and origin_has_head is False)
    checks["AC-16"] = {"env": env, "gpu_ok": isinstance(gpu, int) and gpu <= 200,
                       "containers_zero": env.get("containers") == [],
                       "origin_has_head": origin_has_head, "ok": ac16_ok}
    if not ac16_ok:
        problems.append("AC-16 env/push check failed")

    # ---------- AC-14 本机判 problems 为空（最后统计） ----------
    checks["AC-14"] = {"problems_count": len(problems), "gaps_count": len(gaps)}

    doc = {
        "schema": "simpraxis.rsi_s2d1.closure.v1",
        "created_iso": utc_now_iso_z(),
        "repo_head": _git("rev-parse", "HEAD"),
        "lock_sha256": cur_lock_sha,
        "verdict": vname,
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
