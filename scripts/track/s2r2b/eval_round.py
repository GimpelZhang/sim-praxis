#!/usr/bin/env python3
"""RSI-S2-R2b 每轮评估与改进曲线（同一 25 checks，阈值不改）。

- evaluate(evidence_root, instruments_root): 按 acceptance_criteria.json 的 25 个 check id 评估证据树；
  检查口径与 Q34 closure.py 同构（E1 11 / E2 3 / E3 3 / E4 6 / E5 2），其中：
  * E1.recon_scenes_covered：5 个钉死场景各有 runs/stage2/<scene>/twin_meta.json + twin.usdz +
    twin_assertions.json(all_pass=true) 才算建成；
  * 其余 E1 / E2 / E3 / E4 / E5 与 Q34 同口径（任何孪生的 schema/回放证据、闭环逐轮读数、表亲检查、
    Appendix D 自检/测量/偏差、scope line、成本字段）。
- failure_class_counts（每轮失败类实例计数，去重）：按 spec.FAILURE_CLASSES 的 affected_scenes 逐实例判未解决：
  * FC-01/FC-02：affect 场景未建成孪生（无 twin_meta+usdz+all_pass assertions）→ 未解决；
  * FC-03：affect 场景未完成上游 agent_blender 契约交付（runs/stage1/<scene>/agent_contract.json
    resolved=true 或 sessions/<scene>/export 交付证据）→ 未解决；
  * FC-04：E2.error_decreases_to_threshold 未过 → 1；
  * FC-05：E3.upstream_cousins_mechanism_executed 未过 → 1。
  round0（Q34 证据树）应得 22/25 通过、失败 3 项、失败类计数 {FC-01:2, FC-02:1, FC-03:2, FC-04:1, FC-05:1}。
- --record：写 runs/round_<NN>/evaluation.json 并更新 runs/improvement_curve.json（append/update 同号轮）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track.s2r2b import spec as S  # noqa: E402


def _load(p, default=None):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _sha(p):
    p = Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def _scope_line_effective(entry: dict) -> bool:
    if entry.get("status") != "signed":
        return False
    u = entry.get("user_signoff") or {}
    if u.get("verdict") != "APPROVE":
        return False
    for k in ("by", "at_iso", "quote", "quote_sha256"):
        if not u.get(k):
            return False
    return hashlib.sha256(str(u["quote"]).encode("utf-8")).hexdigest() == u["quote_sha256"]


def _pinned_sha_set():
    s = set()
    for v in S.PINNED_SCENES.values():
        for x in v:
            for k in ("sha256", "zip_sha256", "mesh_sha256", "lowres_wide_sha256"):
                if x.get(k):
                    s.add(x[k])
    return s


def _twin_dirs(root: Path):
    out = {}
    d = Path(root) / "runs/stage2"
    if d.is_dir():
        for sd in sorted(d.glob("*")):
            if (sd / "twin_meta.json").is_file():
                out[sd.name] = sd
    return out


def _scene_complete(root: Path, scene_id: str) -> bool:
    sd = Path(root) / "runs/stage2" / scene_id
    meta = _load(sd / "twin_meta.json")
    asrt = _load(sd / "twin_assertions.json")
    if not (meta and asrt and asrt.get("all_pass")):
        return False
    cand = []
    for k in ("usdz_path", "usd_path"):
        if meta.get(k):
            cand.append(Path(meta[k]))
    cand += [sd / "twin.usdz", sd / "twin.usda"]
    return any(p.is_file() for p in cand)


def _recompute_e2(loop: dict) -> dict:
    """由 rounds 的 round0/final 数值独立重算 E2 checks（review B-01：不信任 summary 布尔）。"""
    rounds = loop.get("rounds") or []
    if not rounds:
        return {"accepted_modification_rounds_ge_2": False, "all_three_metrics_logged_per_round": False,
                "final_mask_iou_ge_0p85": False, "final_mean_local_difference_le_0p02": False,
                "mask_iou_reduction_ge_0p05": False, "final_psnr_ge_round0": False, "final_ssim_ge_round0": False,
                "_final": None, "_round0": None}
    acc = [r for r in rounds if r.get("accepted")]
    final = acc[-1] if acc else rounds[-1]
    r0 = rounds[0]
    accepted = sum(1 for r in rounds if r.get("round", 0) > 0 and r.get("accepted"))
    logged = all(all(k in r and isinstance(r[k], (int, float)) for k in ("mask_iou", "psnr_db", "ssim"))
                 for r in rounds)
    out = {
        "accepted_modification_rounds_ge_2": accepted >= 2,
        "all_three_metrics_logged_per_round": logged,
        "final_mask_iou_ge_0p85": float(final.get("mask_iou", 0.0)) >= 0.85,
        "final_mean_local_difference_le_0p02": float(final.get("local_difference", 1e9)) <= 0.02,
        "mask_iou_reduction_ge_0p05": (float(final.get("mask_iou", 0.0)) - float(r0.get("mask_iou", 0.0))) >= 0.05,
        "final_psnr_ge_round0": float(final.get("psnr_db", -1e9)) >= float(r0.get("psnr_db", 0.0)) - 1e-9,
        "final_ssim_ge_round0": float(final.get("ssim", -1e9)) >= float(r0.get("ssim", 0.0)) - 1e-9,
        "_final": final, "_round0": r0, "_accepted": accepted,
    }
    return out


def _e2_reference_parse_ok(loop: dict) -> bool:
    """新格式（Q34b optimizer）必须带 reference_parse 且参考 sha/分辨率符合 LOCK 协议；legacy Q34 格式沿旧口径。"""
    if not loop or loop.get("scene_id") not in S.PINNED_SCENE_IDS or not loop.get("rounds"):
        return False
    if loop.get("optimizer") is not None:
        rp = loop.get("reference_parse") or {}
        proto = next(rp_.get("locked_measurement_protocol") for rp_ in S.REPAIR_PROPOSALS if rp_.get("locked_measurement_protocol"))
        return bool(rp.get("ref_mask_sha256") == proto["ref_mask_sha256"]
                    and rp.get("ref_rgb_sha256") == proto["ref_rgb_sha256"]
                    and list(rp.get("render_resolution", [])) == proto["render_resolution"]
                    and rp.get("local_difference_impl") == "pieces(...,0.003)")
    return True  # legacy Q34 loop_rounds.json（round0 基线）


def _recompute_e3(cous: dict) -> dict:
    """由逐表亲条目重算 E3 checks；upstream 机制须有 upstream_mechanism 证据（日志/产物 sha）。"""
    cousins = cous.get("cousins") or []
    um = cous.get("upstream_mechanism") or {}
    log_p = Path(um.get("log_path", "")) if um.get("log_path") else None
    log_ok = bool(log_p and log_p.is_file() and _sha(log_p) == um.get("log_sha256"))
    gen = um.get("generated_files") or []
    gen_ok = bool(gen) and all(Path(g.get("path", "")).is_file() and _sha(g.get("path")) == g.get("sha256") for g in gen)
    executed = bool(um.get("executed") is True and log_ok and gen_ok)
    # legacy Q34 由布尔直读（Q34 cousins.json 为 false）
    if not um and cous.get("upstream_generation_mechanism_executed") is False:
        executed = False
    func = bool(len(cousins) >= 2) and all(bool(c.get("functional_preservation_pass")) for c in cousins)
    semin = bool(len(cousins) >= 2) and all(
        bool((c.get("structural_semantic_change") or {}).get("geometry_hash_changed"))
        and bool((c.get("structural_semantic_change") or {}).get("non_uniform_or_topology_or_material_class_change"))
        for c in cousins)
    return {
        "upstream_cousins_mechanism_executed": executed,
        "functional_preservation_validated": func,
        "non_parametric_variant_distinct": semin,
    }


def _fc03_resolved(ac: dict) -> bool:
    """按 S.FC03_CONTRACT 校验 agent_contract.json（review B-10）：字段齐全、文件存在且 sha 一致。"""
    if not ac or ac.get("schema") != S.FC03_CONTRACT["schema"]:
        return False
    if not (ac.get("resolved") is True and ac.get("all_objects_reviewed_pass") is True):
        return False
    if not ac.get("model_requests_sha256"):
        return False
    objs = ac.get("objects") or []
    if not isinstance(objs, list) or not objs:
        return False
    for o in objs:
        if not o.get("ready"):
            return False
        for f in (o.get("obj_review_files") or []):
            p = Path(f.get("path", "")) if isinstance(f, dict) else Path(str(f))
            if not p.is_file():
                return False
            if isinstance(f, dict) and f.get("sha256") and _sha(p) != f.get("sha256"):
                return False
    ud = ac.get("upstream_deliver") or {}
    up = Path(ud.get("usdz_path", "")) if ud.get("usdz_path") else None
    if not (up and up.is_file() and _sha(up) == ud.get("usdz_sha256")):
        return False
    for f in (ac.get("evidence_files") or []):
        if isinstance(f, dict):
            p = Path(f.get("path", ""))
            if not (p.is_file() and (not f.get("sha256") or _sha(p) == f.get("sha256"))):
                return False
        elif not Path(str(f)).is_file():
            return False
    return True


def plateau_status(curve: dict) -> dict:
    """按 LOCK plateau_definition 机算平台期（review A-07/B-05）。"""
    rounds = sorted(curve.get("rounds", []), key=lambda r: r.get("round", 0))
    min_r = S.ITERATION_PROTOCOL["plateau_definition"]["min_rounds"]

    def key(r):
        return (r.get("e1_e4_passed_checks", r.get("passed_checks", 0)),
                r.get("failed_checks", 99), r.get("failure_class_instances", 99))

    def non_improving(a, b):
        ka, kb = key(a), key(b)
        return kb[0] <= ka[0] and kb[1] >= ka[1] and kb[2] >= ka[2]

    if len(rounds) < min_r:
        return {"plateau": False, "rounds": len(rounds), "min_rounds": min_r, "reason": "too_few_rounds"}
    two = non_improving(rounds[-3], rounds[-2]) and non_improving(rounds[-2], rounds[-1])
    return {"plateau": bool(two), "rounds": len(rounds), "min_rounds": min_r,
            "pairs_checked": [rounds[-3].get("round"), rounds[-2].get("round"), rounds[-1].get("round")]}


def evaluate(evidence_root, instruments_root=None) -> dict:
    root = Path(evidence_root)
    acc = _load(Path(instruments_root or root / "instruments") / "acceptance_criteria.json", {})
    check_ids = [c["id"] for c in acc.get("checks", [])] or list(S.ALL_CHECK_IDS)
    checks = {cid: False for cid in check_ids}
    ev_files = set()

    def mark(cid):
        ev_files.add(cid)

    # --- E1 ---
    twin_dirs = _twin_dirs(root)
    complete_scenes = [sid for sid in S.PINNED_SCENE_IDS if _scene_complete(root, sid)]
    cov = _load(root / "runs/stage1/recon_coverage.json", {})
    counts = cov.get("counts", {})
    checks["E1.recon_scenes_covered"] = (len(S.PINNED_SCENE_IDS) == 5 and len(complete_scenes) == 5)
    abl = _load(root / "runs/stage1/ablations.json", {})
    ab_names = {e.get("name") for e in abl.get("ablations", [])
                if e.get("scene_id") in S.PINNED_SCENE_IDS and e.get("reading")}
    ab_ok = {"wo_agent", "wo_adaptive_refinement"} <= ab_names
    checks["E1.ablations_covered"] = bool(ab_ok)
    metas = {name: _load(sd / "twin_meta.json") for name, sd in twin_dirs.items()}
    pinned_sha = _pinned_sha_set()
    prov_ok = bool(metas) and all(
        m and m.get("source_capture_sha256") in pinned_sha and m.get("scene_id") in S.PINNED_SCENE_IDS
        for m in metas.values())
    checks["E1.twin_provenance_bound_to_recon_scene"] = prov_ok
    assertions, replays = {}, {}
    for name, sd in twin_dirs.items():
        assertions[name] = _load(sd / "twin_assertions.json")
        replays[name] = _load(sd / "physics_replay.json")

    def any_assert(key):
        return any(bool(x and x.get("checks", {}).get(key)) for x in assertions.values())

    checks["E1.collision_bodies_present_valid"] = any_assert("collision_bodies_valid")
    checks["E1.joint_cap_revolute_limits_drive"] = any_assert("cap_revolute_limits_drive")
    checks["E1.joint_gear_revolute_limits_drive"] = any_assert("gear_revolute_limits_drive")
    checks["E1.joint_drawer_prismatic_limits_drive"] = any_assert("drawer_prismatic_limits_drive")
    checks["E1.soft_or_cloth_present"] = any_assert("soft_or_cloth_present")
    checks["E1.fluid_properties_present"] = any_assert("fluid_present")
    checklist = [x for x in assertions.values() if x]
    checks["E1.clean_isaac_open_schema_assertions"] = bool(
        checklist and any(x.get("checks", {}).get("clean_isaac_open_ok") for x in checklist)
        and all(x.get("all_pass") for x in checklist))
    checks["E1.physics_replay_finite_and_settled"] = any(
        r and all(r.get("checks", {}).get(k) for k in
                  ("replay_states_finite", "gravity_settle_bounded", "joint_track_ok"))
        for r in replays.values())

    # --- E2 ---
    loop_path = root / "runs/stage2/hope_scene_0000/loop_rounds.json"
    if not loop_path.is_file():
        cands = sorted((root / "runs/stage2").glob("*/loop_rounds.json"))
        loop_path = cands[0] if cands else loop_path
    loop = _load(loop_path, {})
    e2 = _recompute_e2(loop)
    checks["E2.reference_parse_tools_executed"] = _e2_reference_parse_ok(loop)
    checks["E2.iterative_rounds_with_evidence"] = bool(
        e2["accepted_modification_rounds_ge_2"] and loop.get("rounds"))
    checks["E2.error_decreases_to_threshold"] = bool(
        e2["final_mask_iou_ge_0p85"] and e2["final_mean_local_difference_le_0p02"]
        and e2["mask_iou_reduction_ge_0p05"] and e2["final_psnr_ge_round0"]
        and e2["final_ssim_ge_round0"] and e2["all_three_metrics_logged_per_round"])

    # --- E3 ---
    cousins_path = root / "runs/stage2/hope_scene_0000/cousins.json"
    if not cousins_path.is_file():
        cands = sorted((root / "runs/stage2").glob("*/cousins.json"))
        cousins_path = cands[0] if cands else cousins_path
    cous = _load(cousins_path, {})
    e3 = _recompute_e3(cous)
    checks["E3.upstream_cousins_mechanism_executed"] = bool(e3["upstream_cousins_mechanism_executed"])
    checks["E3.functional_preservation_validated"] = bool(e3["functional_preservation_validated"])
    checks["E3.non_parametric_variant_distinct"] = bool(e3["non_parametric_variant_distinct"])

    # --- E4 ---
    sc = _load(root / "runs/stage3/metrics_selfcheck.json", {})
    checks["E4.metrics_all_11_implemented"] = bool(sc.get("metrics_count") == 11 and sc.get("metrics_implemented"))
    checks["E4.selfcheck_positive_controls"] = bool(sc.get("selfcheck_positive_controls"))
    checks["E4.selfcheck_negative_controls"] = bool(sc.get("selfcheck_negative_controls"))
    tm = _load(root / "runs/stage3/twin_measurements.json", {})
    checks["E4.measured_on_twins"] = bool(
        tm.get("metrics_measured") == 11 and tm.get("details", {}).get("stability_penetration_via_pybullet")
        and tm.get("details", {}).get("pybullet_steps") == 300 and tm.get("details", {}).get("pybullet_hz") == 240)
    t2 = _load(root / "closeout/table2_deviations.json", {})
    checks["E4.table2_deviation_register"] = bool(t2.get("metrics_measured") == 11 and len(t2.get("entries", [])) == 11)
    sl = _load(root / "closeout/scope_lines.json", {})
    sl_entries = sl.get("entries", [])
    sl01 = next((e for e in sl_entries if e.get("id") == "SL-01"), None)
    checks["E4.physcal_table3_deferred_scope_line"] = bool(sl01 and _scope_line_effective(sl01))

    # --- E5 ---
    cost = _load(root / "closeout/cost_report.json", {})
    stages = cost.get("stages", [])
    checks["E5.stage_cost_records_complete"] = bool(len(stages) >= 5 and all(
        all(k in s for k in ("tool_calls", "wallclock_s", "gpu_seconds", "usd")) for s in stages))
    rec = _load(root / "closeout/recursive_axis.json", {})
    checks["E5.recursive_axis_registered"] = bool(rec.get("cost_curve") and rec.get("playbook_increment"))

    # --- failure class instance counts（去重，按未解决实例计） ---
    fc_counts = {}
    for fc in S.FAILURE_CLASSES:
        fid = fc["id"]
        if fid in ("FC-01", "FC-02"):
            fc_counts[fid] = sum(1 for sid in fc["affected_scenes"] if sid not in complete_scenes)
        elif fid == "FC-03":
            n = 0
            for sid in fc["affected_scenes"]:
                ac = _load(root / f"runs/stage1/{sid}/agent_contract.json", {})
                if not _fc03_resolved(ac):
                    n += 1
            fc_counts[fid] = n
        elif fid == "FC-04":
            fc_counts[fid] = 0 if checks["E2.error_decreases_to_threshold"] else 1
        elif fid == "FC-05":
            fc_counts[fid] = 0 if checks["E3.upstream_cousins_mechanism_executed"] else 1
        else:
            fc_counts[fid] = 0

    failed = sorted(k for k, v in checks.items() if not v)
    passed = len(checks) - len(failed)
    e1e4 = {k: v for k, v in checks.items() if k.split(".")[0] in ("E1", "E2", "E3", "E4")}
    e1e4_passed = sum(1 for v in e1e4.values() if v)
    e_status = {g: ("all_pass" if all(checks[k] for k in checks if k.startswith(g + ".")) else "failed")
                for g in ("E1", "E2", "E3", "E4", "E5")}
    return {
        "schema": "simpraxis.s2r2b.round_evaluation.v1",
        "evidence_root": str(root),
        "checks_total": len(checks),
        "e1_e4_total_checks": len(e1e4),
        "e1_e4_passed_checks": e1e4_passed,
        "checks": checks,
        "passed_checks": passed,
        "failed_checks": len(failed),
        "failed_check_ids": failed,
        "e_status": e_status,
        "failure_class_counts": fc_counts,
        "failure_class_instances": int(sum(fc_counts.values())),
        "details": {
            "complete_scenes": complete_scenes,
            "twin_dirs": sorted(twin_dirs),
            "recon_counts_in_file": counts,
            "loop_path": str(loop_path),
            "cousins_path": str(cousins_path),
            "e2_recomputed": {k: v for k, v in e2.items() if not k.startswith("_")},
            "e3_recomputed": e3,
        },
    }


def _curve(root: Path):
    p = root / "runs/improvement_curve.json"
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"schema": "simpraxis.s2r2b.improvement_curve.v1", "rounds": []}


def _cost_for(root: Path, rnd: int) -> dict:
    """逐轮成本：读 runs/round_<NN>/cost.json（缺失字段记 null，不伪造）。"""
    fields = S.ITERATION_PROTOCOL["cost_record_fields"]
    p = root / f"runs/round_{rnd:02d}/cost.json"
    d = _load(p, {}) or {}
    return {k: d.get(k) for k in fields}


def record_round(root: Path, rnd: int, evaluation: dict, *, changes: str = "",
                 failure_classes: list[str] | None = None) -> dict:
    root = Path(root)
    rd = root / f"runs/round_{rnd:02d}"
    rd.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cost = _cost_for(root, rnd)
    doc = {
        **evaluation,
        "round": rnd,
        "recorded_at_iso": now,
        "changes": changes,
        "failure_classes_targeted": failure_classes or [],
        "cost": cost,
    }
    (rd / "evaluation.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    curve = _curve(root)
    prev = [r for r in curve.get("rounds", []) if r.get("round", -1) < rnd]
    prev = sorted(prev, key=lambda r: r["round"])
    prev_checks = {}
    if prev:
        pd = _load(prev[-1].get("evidence_file", ""), {}) or {}
        prev_checks = pd.get("checks", {})
    newly_passed = sorted(k for k, v in doc["checks"].items()
                          if v and prev_checks and not prev_checks.get(k, False))
    if not prev and rnd > 0:
        base = _load(root / "runs/round_00/evaluation.json", {}) or {}
        newly_passed = sorted(k for k, v in doc["checks"].items() if v and not base.get("checks", {}).get(k, False))
    entry = {
        "round": rnd,
        "recorded_at_iso": now,
        "passed_checks": doc["passed_checks"],
        "failed_checks": doc["failed_checks"],
        "failed_check_ids": doc["failed_check_ids"],
        "e1_e4_passed_checks": doc["e1_e4_passed_checks"],
        "e1_e4_total_checks": doc["e1_e4_total_checks"],
        "failure_class_instances": doc["failure_class_instances"],
        "failure_class_counts": doc["failure_class_counts"],
        "newly_passed_checks": newly_passed,
        "changes": changes,
        "failure_classes_targeted": failure_classes or [],
        "cost": cost,
        "evidence_file": str(rd / "evaluation.json"),
        "evidence_file_sha256": _sha(rd / "evaluation.json"),
    }
    curve["rounds"] = [r for r in curve.get("rounds", []) if r.get("round") != rnd] + [entry]
    curve["rounds"].sort(key=lambda r: r["round"])
    curve["plateau_check"] = plateau_status(curve)
    curve["updated_at_iso"] = now
    (root / "runs/improvement_curve.json").write_text(
        json.dumps(curve, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", type=int, default=None)
    ap.add_argument("--evidence-root", default=None, help="默认本战役证据根；round0 可指 Q34 根复核基线")
    ap.add_argument("--instruments-root", default=None)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--changes", default="")
    ap.add_argument("--failure-classes", default="", help="逗号分隔，如 FC-04,FC-01")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    root = Path(a.evidence_root or S.ROOT)
    inst = a.instruments_root or (S.ROOT + "/instruments" if root == Path(S.ROOT) else str(root / "instruments"))
    ev = evaluate(root, inst)
    if a.round is not None:
        ev["round"] = a.round
    if a.record:
        if a.round is None:
            raise SystemExit("--record 需要 --round N")
        fcs = [x.strip() for x in a.failure_classes.split(",") if x.strip()]
        ev = record_round(Path(S.ROOT), a.round, ev, changes=a.changes, failure_classes=fcs)
        out = Path(S.ROOT) / f"runs/round_{a.round:02d}/evaluation.json"
    elif a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(ev, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    else:
        out = None
    print(json.dumps({"passed": ev["passed_checks"], "failed": ev["failed_checks"],
                      "failed_ids": ev["failed_check_ids"], "fc_counts": ev["failure_class_counts"],
                      "fc_instances": ev["failure_class_instances"],
                      "out": str(out) if out else None}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
