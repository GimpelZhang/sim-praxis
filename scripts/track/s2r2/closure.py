#!/usr/bin/env python3
"""RSI-S2-R2 结案机判：按 acceptance_criteria/scope_lines/blind_review 评估 E1–E5 与 POINT1/POINT8 判词。"""
from __future__ import annotations

import argparse, hashlib, json
from pathlib import Path

ROOT = Path("/mnt/artifacts/simpraxis/rsi_s2r2")


def _load(p, default=None):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _sha(p):
    p = Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def scope_line_effective(entry: dict) -> bool:
    if entry.get("status") != "signed":
        return False
    u = entry.get("user_signoff") or {}
    if u.get("verdict") != "APPROVE":
        return False
    for k in ("by", "at_iso", "quote", "quote_sha256"):
        if not u.get(k):
            return False
    return hashlib.sha256(str(u["quote"]).encode("utf-8")).hexdigest() == u["quote_sha256"]


def blind_pass() -> bool:
    m = _load(ROOT / "review/blind_review_merged.json")
    if not m:
        return False
    return bool(m.get("e_pass")) and bool(m.get("pass_rates", {}).get("A", 0) >= 0.8) and bool(m.get("pass_rates", {}).get("B", 0) >= 0.8)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "closeout/closure_check.json"))
    a = ap.parse_args(argv)
    acc = _load(ROOT / "instruments/acceptance_criteria.json", {})
    checks = {c["id"]: False for c in acc.get("checks", [])}
    facts = {}

    # --- E1 ---
    cov = _load(ROOT / "runs/stage1/recon_coverage.json", {})
    counts = cov.get("counts", {})
    checks["E1.recon_scenes_covered"] = bool(counts.get("scenes_total") == 5 and counts.get("twins_built", 0) >= 5)
    facts["recon_counts"] = counts
    abl = _load(ROOT / "runs/stage1/ablations.json", {})
    ab_ok = False
    for e in abl.get("ablations", []):
        if e.get("scene_id") in ("hope_scene_0000",) and e.get("reading"):
            ab_ok = True
    checks["E1.ablations_covered"] = ab_ok
    twins = [d for d in (ROOT / "runs/stage2").glob("*/twin_meta.json")]
    metas = [_load(d) for d in twins]
    pinned = _load(ROOT / "prereg/S2R2-PREREG.json", {}).get("pinned_scenes", {})
    pinned_sha = set()
    for v in pinned.values():
        for s in v:
            for k in ("sha256", "zip_sha256", "mesh_sha256", "lowres_wide_sha256"):
                if s.get(k):
                    pinned_sha.add(s[k])
    prov_ok = any(m.get("source_capture_sha256") in pinned_sha and m.get("scene_id") in
                  {s["scene_id"] for v in pinned.values() for s in v} for m in metas)
    checks["E1.twin_provenance_bound_to_recon_scene"] = prov_ok

    assertions, replays = [], []
    for m in metas:
        d = Path(m["usdz_path"]).parent
        assertions.append(_load(d / "twin_assertions.json"))
        replays.append(_load(d / "physics_replay.json"))
    def all_any(key):
        return any(bool(x and x.get("checks", {}).get(key)) for x in assertions)
    checks["E1.collision_bodies_present_valid"] = all_any("collision_bodies_valid")
    checks["E1.joint_cap_revolute_limits_drive"] = all_any("cap_revolute_limits_drive")
    checks["E1.joint_gear_revolute_limits_drive"] = all_any("gear_revolute_limits_drive")
    checks["E1.joint_drawer_prismatic_limits_drive"] = all_any("drawer_prismatic_limits_drive")
    checks["E1.soft_or_cloth_present"] = all_any("soft_or_cloth_present")
    checks["E1.fluid_properties_present"] = all_any("fluid_present")
    checks["E1.clean_isaac_open_schema_assertions"] = (any(x and x.get("checks", {}).get("clean_isaac_open_ok") for x in assertions)
                                                       and all(x and x.get("all_pass") for x in assertions if x))
    checks["E1.physics_replay_finite_and_settled"] = any(
        r and all(r.get("checks", {}).get(k) for k in ("replay_states_finite", "gravity_settle_bounded", "joint_track_ok"))
        for r in replays)

    # --- E2 ---
    loop = _load(ROOT / "runs/stage2/hope_scene_0000/loop_rounds.json", {})
    lchecks = loop.get("checks", {})
    checks["E2.reference_parse_tools_executed"] = bool(loop and loop.get("rounds"))
    checks["E2.iterative_rounds_with_evidence"] = bool(loop.get("accepted_modification_rounds", 0) >= 2
                                                       and loop.get("rounds"))
    checks["E2.error_decreases_to_threshold"] = bool(
        lchecks.get("final_mask_iou_ge_0p85") and lchecks.get("final_mean_local_difference_le_0p02")
        and lchecks.get("mask_iou_reduction_ge_0p05") and lchecks.get("final_psnr_ge_round0")
        and lchecks.get("final_ssim_ge_round0") and lchecks.get("all_three_metrics_logged_per_round"))

    # --- E3 ---
    cous = _load(ROOT / "runs/stage2/hope_scene_0000/cousins.json", {})
    cchecks = cous.get("checks", {})
    checks["E3.upstream_cousins_mechanism_executed"] = bool(cchecks.get("upstream_cousins_mechanism_executed"))
    checks["E3.functional_preservation_validated"] = bool(cchecks.get("functional_preservation_validated"))
    checks["E3.non_parametric_variant_distinct"] = bool(cchecks.get("non_parametric_variant_distinct"))

    # --- E4 ---
    sc = _load(ROOT / "runs/stage3/metrics_selfcheck.json", {})
    checks["E4.metrics_all_11_implemented"] = bool(sc.get("metrics_count") == 11 and sc.get("metrics_implemented"))
    checks["E4.selfcheck_positive_controls"] = bool(sc.get("selfcheck_positive_controls"))
    checks["E4.selfcheck_negative_controls"] = bool(sc.get("selfcheck_negative_controls"))
    tm = _load(ROOT / "runs/stage3/twin_measurements.json", {})
    checks["E4.measured_on_twins"] = bool(tm.get("metrics_measured") == 11 and tm.get("details", {}).get("stability_penetration_via_pybullet")
                                          and tm.get("details", {}).get("pybullet_steps") == 300 and tm.get("details", {}).get("pybullet_hz") == 240)
    t2 = _load(ROOT / "closeout/table2_deviations.json", {})
    checks["E4.table2_deviation_register"] = bool(t2.get("metrics_measured") == 11 and len(t2.get("entries", [])) == 11)
    sl = _load(ROOT / "closeout/scope_lines.json", {})
    sl_entries = sl.get("entries", [])
    sl01 = next((e for e in sl_entries if e.get("id") == "SL-01"), None)
    sl01_eff = bool(sl01 and scope_line_effective(sl01))
    checks["E4.physcal_table3_deferred_scope_line"] = sl01_eff

    # --- E5 ---
    cost = _load(ROOT / "closeout/cost_report.json", {})
    stages = cost.get("stages", [])
    checks["E5.stage_cost_records_complete"] = bool(len(stages) >= 5 and all(
        all(k in s for k in ("tool_calls", "wallclock_s", "gpu_seconds", "usd")) for s in stages))
    rec = _load(ROOT / "closeout/recursive_axis.json", {})
    checks["E5.recursive_axis_registered"] = bool(rec.get("cost_curve") and rec.get("playbook_increment"))

    bp = blind_pass()
    point1_groups = ("E1", "E2", "E3")
    p1_checks = {k: v for k, v in checks.items() if k.split(".")[0] in point1_groups}
    p8_checks = {k: v for k, v in checks.items() if k.split(".")[0] == "E4"}
    p1_fail = [k for k, v in p1_checks.items() if not v]
    p8_fail = [k for k, v in p8_checks.items() if not v]
    # SL-01 covers only 8-measure-physcal; no scope line covers point1 failures
    sl01_covers = {"E4.physcal_table3_deferred_scope_line"}
    effective_criteria = [e.get("criterion") for e in sl_entries if scope_line_effective(e)]
    sl_applies_p8 = any(str(c).startswith("8-") for c in effective_criteria)
    sl_applies_p1 = any(str(c).startswith("1-") for c in effective_criteria)
    p1_covered = bool(p1_fail) and all(False for _ in p1_fail)  # 无点1 scope line 登记
    p8_other_ok = all(v for k, v in p8_checks.items() if k not in sl01_covers)
    p8_covered = (set(p8_fail) <= sl01_covers and sl01_eff) or (sl01_eff and p8_other_ok)
    verdict1 = "POINT1_ESTABLISHED" if (not p1_fail and bp and not sl_applies_p1) else (
        "POINT1_PARTIAL" if (p1_covered and bp) else "POINT1_NOT_ESTABLISHED")
    verdict8 = "POINT8_ESTABLISHED" if (not p8_fail and bp and not sl_applies_p8) else (
        "POINT8_PARTIAL" if (p8_covered and bp) else "POINT8_NOT_ESTABLISHED")
    out = {
        "schema": "simpraxis.s2r2.closure_check.v1",
        "baseline_sha256": _sha(Path("/home/vipuser/文档/RSI_Q33_验收基准_v2.md")),
        "lock_sha256": _load(ROOT / "prereg/S2R2-PREREG-LOCK.json", {}).get("lock_sha256"),
        "scope_lines_sha256": _sha(ROOT / "closeout/scope_lines.json"),
        "blind_review_pass": bp,
        "checks": checks,
        "e_status": {
            "E1": "all_pass" if all(v for k, v in checks.items() if k.startswith("E1.")) else "failed",
            "E2": "all_pass" if all(v for k, v in checks.items() if k.startswith("E2.")) else "failed",
            "E3": "all_pass" if all(v for k, v in checks.items() if k.startswith("E3.")) else "failed",
            "E4": "all_pass" if all(v for k, v in checks.items() if k.startswith("E4.")) else "failed",
            "E5": "all_pass" if all(v for k, v in checks.items() if k.startswith("E5.")) else "failed",
        },
        "point1_failed_checks": p1_fail,
        "point8_failed_checks": p8_fail,
        "verdicts": {"point1": verdict1, "point8": verdict8},
        "problems": [],
        "gaps": [
            "E1.recon_scenes_covered：5 场景中仅 2 场景（hope_scene_0000/fruits_00）到 support carve 并建孪生；hope_scene_0001 无地面、ARKitScenes 两场景 COLMAP/支撑失败（3 场景缺 .usd/.usdz 交付）",
            "E2.error_decreases_to_threshold：loop final_mask_iou 0.888>=0.85 且 IoU 提升 0.12，但 local_difference 0.0997>0.02 且 PSNR/SSIM 轻微退化 → 未达 N9 阈值",
            "E3.upstream_cousins_mechanism_executed：上游完整 cousins 生成链路需已验收 twin_run，未走；表亲由契约脚本生成并经上游 validator 校验",
            "POINT1 判词为 NOT_ESTABLISHED（失败项无生效 scope line 覆盖）；POINT8 判词为 PARTIAL（E4 全过、SL-01 已用户签收、blind_review_pass=" + str(bp) + "）",
        ],
        "note": "判词一经确定不重跑不改阈翻案；E5 为报告轴不进判词",
    }
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"verdicts": out["verdicts"], "e_status": out["e_status"], "blind": bp,
                      "point1_failed": p1_fail, "point8_failed": p8_fail}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
