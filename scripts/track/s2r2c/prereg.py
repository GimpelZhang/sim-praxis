#!/usr/bin/env python3
"""RSI-S2-R2c 阶段 0 仪器与预注册（平台期诊断+改进路径决策；25 checks 与阈值继承 Q34b）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track.s2r2c import spec as S  # noqa: E402

Q34B_INSTRUMENTS = Path(S.Q34B_ROOT) / "instruments"
STATIC_COPY = ["numeric_compare_table.json", "blind_review_checklist.json",
               "citation_coverage_review.json", "visual_spec.json"]


def _sha(p) -> str:
    p = Path(p)
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _load(p, default=None):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _write(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def verdict_rules_q34c() -> dict:
    b = _load(Q34B_INSTRUMENTS / "acceptance_criteria.json", {}).get("verdict_rules", {})
    out = {k: b.get(k) for k in ("POINT1_ESTABLISHED", "POINT1_PARTIAL", "POINT1_NOT_ESTABLISHED",
                                 "POINT8_ESTABLISHED", "POINT8_PARTIAL", "POINT8_NOT_ESTABLISHED",
                                 "POINT1_INSTRUMENT_DEFECT", "POINT1_INVALID_CONTAMINATED",
                                 "POINT8_INSTRUMENT_DEFECT", "POINT8_INVALID_CONTAMINATED",
                                 "E5_reporting_axis") if b.get(k)}
    out.update({
        "Q34C_ESTABLISHED": (
            "点 1 判词 POINT1_ESTABLISHED（E1/E2/E3 全过且无生效 scope line 适用于点 1）且 E4 全过且 "
            "SL-01 延续生效（点 8 PARTIAL）且 blind_review_pass（由 raw A/B 与 merged 逐项重算）且 "
            "stop_record.stop_reason='met'（须同时无 point1/point8 失败检查）；判词文本必须带限定语"
            "「在 SL-01 范围内」（closure 机判 verdict_text 包含该子串并写入 qualifier_present=true；"
            "缺失则拒绝 ESTABLISHED）。FC-03 不是判词门槛（design 2026-12-18 裁决 5）：point1 全过而 FC-03 "
            "未 resolved 仍 ESTABLISHED，FC-03 记入失败类计数作为已知限制。非用户冻结的生效 scope line 被拒绝"
            "（不得自签降格）；instrument_status.json 置 instrument_defect/invalid_contaminated 时最高优先"
            "输出 INSTRUMENT_DEFECT/INVALID_CONTAMINATED。"),
        "Q34C_PARTIAL": (
            "点 1 判词 POINT1_PARTIAL：点 1 checks 全部通过但存在适用于点 1 的用户冻结生效 scope line，"
            "或存在失败 check 且每个均由 CHECK_TO_CRITERION 映射子判据的生效用户冻结 scope line 逐一覆盖；"
            "且 blind_review_pass；SL-01 不影响点 1 判词；非冻结 scope line 不计入覆盖且记 problem。"),
        "Q34C_NOT_ESTABLISHED": "其余情形（未达标诚实负结果：含点 1 完全 NOT_ESTABLISHED、预算耗尽未达标、盲评未过且非仪器缺陷）。",
        "Q34C_DIAGNOSED_FUNDAMENTAL": (
            "阶段 0 诊断报告结论 conclusion=='fundamental'（剩余失败为根本能力边界）且 stop_record.stop_reason="
            "'diagnosed_fundamental' → 诚实收兵（本战役诊断结论=repairable，未触发）。"),
        "qualifier_machine_check": "verdict_text 子串检查「在 SL-01 范围内」；ESTABLISHED 必须含限定语",
        "instrument_status_mechanism": {
            "path": S.INSTRUMENT_STATUS_REL, "schema": S.INSTRUMENT_STATUS_SCHEMA,
            "effect": "instrument_defect=true -> INSTRUMENT_DEFECT; invalid_contaminated=true -> INVALID_CONTAMINATED; flagged true requires non-empty verified evidence_files",
        },
        "scope_line_policy": {
            "user_frozen": S.USER_FROZEN_SCOPE_LINES,
            "rule": "仅用户冻结清单（当前 SL-01）可生效；非冻结/自签生效 scope line 拒绝并记 problem；新增须新 LOCK rev + 用户签收",
        },
        "INSTRUMENT_DEFECT": b.get("INSTRUMENT_DEFECT", "仪器缺陷（LOCK 链修复后重测；独立判词）"),
        "INVALID_CONTAMINATED": b.get("INVALID_CONTAMINATED", "数据/证据污染作废重跑（独立判词）"),
        "check_to_criterion": S.CHECK_TO_CRITERION,
        "precedence": [
            "1) INSTRUMENT_DEFECT：仪器缺陷（重测）",
            "2) INVALID_CONTAMINATED：污染作废",
            "3) Q34C_ESTABLISHED：点1 ESTABLISHED + E4 全过 + SL-01 生效 + blind pass + stop_reason='met'（带「在 SL-01 范围内」限定语，机判子串）",
            "4) Q34C_DIAGNOSED_FUNDAMENTAL：诊断结论 fundamental + stop_reason='diagnosed_fundamental'",
            "5) Q34C_PARTIAL：点1 PARTIAL（逐 check 子判据覆盖）+ blind pass",
            "6) Q34C_NOT_ESTABLISHED：其余（含预算耗尽/硬停未达标；平台期不作停止条件，仅记录）",
        ],
    })
    return out


def build_acceptance_criteria() -> dict:
    b = _load(Q34B_INSTRUMENTS / "acceptance_criteria.json", {})
    if not b:
        raise SystemExit("Q34b acceptance_criteria.json missing")
    out = dict(b)
    out["schema"] = "simpraxis.s2r2c.acceptance_criteria.v1"
    out["inherited_checks_from_q34b"] = True
    out["inherited_checks_from_q34"] = True
    out["note"] = ("与 Q34b/Q34 同一 25 checks：阈值/断言/证据路径不改（Q34c 只加平台期诊断、"
                   "改进路径决策、逐帧诊断证据与 Q34C 总判词规则；停止条件=达标或预算耗尽，平台期仅记录）")
    out["verdict_rules"] = verdict_rules_q34c()
    out["per_round_evaluation"] = {
        "same_checks": True, "checks_total": S.CHECKS_TOTAL, "e1_e4_total_checks": 23,
        "round0": S.Q34B_BASELINE_READING,
        "per_round_curve_fields": S.ITERATION_PROTOCOL["improvement_curve_fields"],
        "stopping": S.ITERATION_PROTOCOL["stop_conditions"],
        "plateau_role": "record_only_not_a_stop_condition",
    }
    out["closure_ac_map"] = {
        "AC-01": "账套 2929 查重登记（LOCK ledger_phase/root/branch + precheck）",
        "AC-02": "诊断报告回答 §0.2 三问（instruments/diagnosis_report.json + diagnosis/ 证据 sha）",
        "AC-03": "改进路径决策入 LOCK（诊断结论 repairable → 改进轮；停止=达标或预算耗尽）",
        "AC-04": "LOCK 双通道 A/B + design 终签早于首个付费单元（账 2929 0 行；verify_lock 校验每签绑定）",
        "AC-05": "每轮改进曲线记录（runs/improvement_curve.json，含 passed/failed/e1_e4/失败类计数/newly_passed/cost）",
        "AC-06": "终测对照验收基准 v2 全判据（25 checks；closure.py 机判）",
        "AC-07": "判件含 E1–E4、诊断结论、改进曲线（closure_check.json + REPORT.md）",
        "AC-08": "结案机判 problems=[]（closure.py rc=0）",
        "AC-09": "三签绑终树、冷跑零新增红（signs.json + cold_run_compare.json）",
        "AC-10": "容器 0 / 显存收尾 / 零推送（env_check.json）",
        "AC-11": "递归性副轴登记（改进曲线+诊断结论；recursive_axis.json）",
    }
    return out


def build_instruments(instruments_root: Path) -> dict:
    instruments_root = Path(instruments_root)
    instruments_root.mkdir(parents=True, exist_ok=True)
    # 1) 上游静态仪器拷贝（Q34b 原样）
    for name in STATIC_COPY:
        src = Q34B_INSTRUMENTS / name
        if not src.is_file():
            raise SystemExit(f"Q34b instrument missing: {src}")
        dst = instruments_root / name
        if (not dst.is_file()) or _sha(dst) != _sha(src):
            shutil.copyfile(src, dst)
    paper_dst = instruments_root / "paper"
    paper_dst.mkdir(parents=True, exist_ok=True)
    for f in sorted((Q34B_INSTRUMENTS / "paper").glob("*")):
        if f.is_file():
            d = paper_dst / f.name
            if (not d.is_file()) or _sha(d) != _sha(f):
                shutil.copyfile(f, d)

    # 2) Q34c 专属仪器
    _write(instruments_root / "acceptance_criteria.json", build_acceptance_criteria())

    diag = dict(S.DIAGNOSIS_REPORT)
    diag["created_at_iso"] = _now()
    ev = {}
    for rel in S.DIAGNOSIS_EVIDENCE_FILES:
        p = Path(S.ROOT) / rel
        ev[rel] = {"path": str(p), "exists": p.is_file(), "sha256": _sha(p) if p.is_file() else None}
    diag["evidence_files"] = ev
    _write(instruments_root / "diagnosis_report.json", diag)
    _write(instruments_root / "improvement_path_decision.json", {
        "schema": "simpraxis.s2r2c.improvement_path_decision.v1",
        "created_at_iso": _now(),
        "diagnosis_conclusion": S.DIAGNOSIS_REPORT["conclusion"],
        "decision": S.DIAGNOSIS_REPORT["improvement_path_decision"],
        "design_ruling_ref": "台账 §1.0（design 2026-12-18 六项裁决）",
    })
    _write(instruments_root / "failure_analysis.json", S.FAILURE_ANALYSIS_Q34C)
    _write(instruments_root / "repair_proposals.json", S.REPAIR_PROPOSALS_Q34C)
    itp = dict(S.ITERATION_PROTOCOL)
    itp["round0_baseline_reading"] = S.Q34B_BASELINE_READING
    itp["cold_run_baseline"] = S.COLD_RUN_BASELINE
    _write(instruments_root / "iteration_protocol.json", itp)
    pre = _load(Path(S.ROOT) / "prereg/precheck_q34c.json", {}) or {}
    measured_probe = (pre.get("checks") or {}).get("network_probe")
    _write(instruments_root / "asset_policy.json", {
        "schema": "simpraxis.s2r2c.asset_policy.v1",
        **S.REPAIR_PROPOSALS_Q34C["asset_policy"],
        "asset_roots": {"assets_lib_root": S.ASSETS_LIB_ROOT, "polyhaven": S.POLYHAVEN_DIR,
                        "ycb": S.YCB_ROOT, "abo": S.ABO_DIR},
        "measured_probe": measured_probe,
        "measured_probe_source": ("prereg/precheck_q34c.json checks.network_probe (precheck_s2r2c.py 实测，"
                                  "带 at_iso/url/status/body_sha256)" if measured_probe else
                                  "not yet measured (run precheck_s2r2c.py before LOCK build)"),
        "dynamic_verification": "stage-1 round1：官方资产下载 / Isaac 6.2 转换 / scene.cousins.variants 实跑（阶段 0 未实施）",
    })
    closure_q34b = _load(S.Q34B_CLOSURE_PATH, {})
    chk_map = closure_q34b.get("checks") or {}
    failed_ids = sorted(k for k, v in chk_map.items() if not v)
    observed = {
        "checks_total": closure_q34b.get("checks_total"),
        "e1_e4_total_checks": closure_q34b.get("e1_e4_total_checks"),
        "passed_checks": closure_q34b.get("passed_checks"),
        "e1_e4_passed_checks": closure_q34b.get("e1_e4_passed_checks"),
        "failed_checks": len(failed_ids),
        "failed_check_ids": failed_ids,
        "e_status": closure_q34b.get("e_status"),
        "verdicts": closure_q34b.get("verdicts"),
        "failure_class_counts": closure_q34b.get("failure_class_counts_final"),
        "failure_class_instances": closure_q34b.get("failure_class_instances_final"),
        "problems": closure_q34b.get("problems"),
    }
    exp = S.Q34B_BASELINE_READING
    consistent = bool(
        observed["passed_checks"] == exp["passed_checks"]
        and observed["e1_e4_passed_checks"] == exp["e1_e4_passed_checks"]
        and observed["failed_check_ids"] == exp["failed_check_ids"]
        and observed.get("failure_class_counts") == exp["failure_class_counts_round0"]
        and observed.get("failure_class_instances") == exp["failure_class_instances_round0"]
    )
    _write(instruments_root / "q34b_baseline_reading.json", {
        "schema": "simpraxis.s2r2c.q34b_baseline_reading.v1",
        "source": S.Q34B_CLOSURE_PATH,
        "source_sha256": _sha(S.Q34B_CLOSURE_PATH) if Path(S.Q34B_CLOSURE_PATH).is_file() else None,
        "expected": exp,
        "observed_from_q34b_closure": observed,
        "consistent_with_expected": consistent,
    })
    _write(instruments_root / "smoke_criteria.json", {
        "schema": "simpraxis.s2r2c.smoke_criteria.v1",
        "note": "Q34c 阶段判据（数字阈值唯一真值继承 Q34b numeric_compare_table.in_scope_thresholds；不改）",
        "criteria": {
            "stage0": "诊断报告回答 §0.2 三问 + 改进路径决策 + instruments/LOCK（双签）+ 基线绑定",
            "stage1": "每轮 1–2 失败类修复（资产/glue/观测策略/模型实现+测试+同 5 场景对照 25 checks）→ 改进曲线如实记录；停止=达标或预算耗尽",
            "stage2": "终测 5 场景完整读数 + 25 checks 终判 + 判件 + 新盲评 12 项 + 三签 + 冷跑零新增红 + 容器/显存/零推送收尾",
            "cross_cutting": "证据根/日志/哈希可核验；HANDOFF 维护；命名中性；成本照报；Q34/Q34b 判词只读不翻案",
        },
        "closing_checks": {
            "AC-10": ["containers 0", "gpu_used_mib<=200", "zero_unauthorized_push"],
            "AC-11": ["recursive_axis.json cost_curve+playbook_increment", "diagnosis conclusion in closure"],
        },
    })
    # 3) manifest（files + sources）
    files = {}
    for p in sorted(instruments_root.glob("*.json")):
        if p.name == "instruments_manifest.json":
            continue
        files[p.name] = {"sha256": _sha(p), "bytes": p.stat().st_size}
    sources = {}
    for p in sorted((instruments_root / "paper").glob("*")):
        if p.is_file():
            sources[str(p.relative_to(instruments_root))] = {"sha256": _sha(p), "bytes": p.stat().st_size}
    manifest = {"schema": S.SCHEMA_INSTRUMENTS, "files": files, "sources": sources}
    _write(instruments_root / "instruments_manifest.json", manifest)
    return manifest


def build_prereg(instruments_root: Path) -> dict:
    instruments_root = Path(instruments_root)
    manifest = _load(instruments_root / "instruments_manifest.json", {})
    if not manifest:
        manifest = build_instruments(instruments_root)
    diag = _load(instruments_root / "diagnosis_report.json", {})
    itp = _load(instruments_root / "iteration_protocol.json", {})
    q34b = _load(instruments_root / "q34b_baseline_reading.json", {})
    fa = _load(instruments_root / "failure_analysis.json", {})
    rp = _load(instruments_root / "repair_proposals.json", {})
    table = _load(instruments_root / "numeric_compare_table.json", {})
    q34b_sl = _load(S.Q34B_SCOPE_LINES_PATH, {})
    sl01 = next((e for e in q34b_sl.get("entries", []) if e.get("id") == "SL-01"), {})
    return {
        "schema": S.SCHEMA_PREREG,
        "plan_path": S.PLAN_PATH,
        "plan_sha256": _sha(S.PLAN_PATH) if Path(S.PLAN_PATH).is_file() else None,
        "baseline_path": S.BASELINE_PATH,
        "baseline_sha256": _sha(S.BASELINE_PATH) if Path(S.BASELINE_PATH).is_file() else None,
        "task_source_path": S.TASK_SOURCE_PATH,
        "task_source_sha256": _sha(S.TASK_SOURCE_PATH) if Path(S.TASK_SOURCE_PATH).is_file() else None,
        "q34c_basis": {
            "q34b_closeout_root": S.Q34B_ROOT,
            "q34b_closure_path": S.Q34B_CLOSURE_PATH,
            "q34b_closure_sha256": _sha(S.Q34B_CLOSURE_PATH) if Path(S.Q34B_CLOSURE_PATH).is_file() else None,
            "q34b_closure_sha256_expect": S.Q34B_CLOSURE_SHA_EXPECT,
            "q34b_scope_lines_path": S.Q34B_SCOPE_LINES_PATH,
            "q34b_scope_lines_sha256": _sha(S.Q34B_SCOPE_LINES_PATH) if Path(S.Q34B_SCOPE_LINES_PATH).is_file() else None,
            "q34b_verdicts_preserved": "POINT1_NOT_ESTABLISHED / POINT8_PARTIAL / Q34B_PLATEAU（只读不翻案）",
            "q34_closure_path": S.Q34_CLOSURE_PATH,
            "q34_closure_sha256": _sha(S.Q34_CLOSURE_PATH) if Path(S.Q34_CLOSURE_PATH).is_file() else None,
            "q34_closure_sha256_expect": S.Q34_CLOSURE_SHA_EXPECT,
        },
        "order": {
            "task": "track_2 Q34c：Q34b 平台期诊断 + 改进战役（诊断根因→改进路径决策→若可修则改进直到达标或预算耗尽）",
            "archive_class": "diagnose-improve（平台期诊断→改进路径→改进轮→对照同一验收基准，不设平台期停止）",
            "verdicts": {"point1": S.POINT1_VERDICTS, "point8": S.POINT8_VERDICTS, "q34c": S.Q34C_VERDICTS,
                         "q34c_established_qualifier": S.Q34C_ESTABLISHED_QUALIFIER},
        },
        "scope": {
            "e_items": S.E_ITEMS,
            "baseline_point1": S.BASELINE_POINT1_CRITERIA,
            "baseline_point8": S.BASELINE_POINT8_CRITERIA,
            "excluded": ["R2 物理校准（Q35）", "R3 VLA 闭环（Q36）", "R4 策略学习（Q37）",
                         "R5 技能库（Q38）", "真机（proposal 结论 1）"],
        },
        "diagnosis_report": {
            "file": "instruments/diagnosis_report.json",
            "sha256": manifest["files"]["diagnosis_report.json"]["sha256"],
            "conclusion": diag.get("conclusion"),
            "verification_status": (diag.get("questions", {}).get("q1_repairable_or_fundamental", {}) or {}).get("verification_status"),
            "questions_answered": {q: (diag.get("questions", {}).get(q, {}) or {}).get("answer")
                                   for q in S.DIAGNOSIS_QUESTIONS},
            "evidence_files_count": len(diag.get("evidence_files") or {}),
        },
        "improvement_path_decision": diag.get("improvement_path_decision"),
        "failure_classes": fa.get("failure_classes"),
        "repair_proposals": rp,
        "iteration_protocol": itp,
        "check_to_criterion": S.CHECK_TO_CRITERION,
        "stop_reasons_allowed": S.STOP_REASONS,
        "cold_run_baseline": S.COLD_RUN_BASELINE,
        "fc03_resolution_contract": S.FC03_CONTRACT,
        "q34b_baseline_reading": q34b,
        "instruments": manifest,
        "numeric_table": {
            "file": "instruments/numeric_compare_table.json",
            "sha256": manifest["files"]["numeric_compare_table.json"]["sha256"],
            "paper_table_rows_count": table.get("paper_table_rows_count"),
            "in_scope_thresholds": table.get("in_scope_thresholds"),
            "eval_protocols": table.get("eval_protocols"),
            "scope_note": table.get("scope_note"),
        },
        "pinned_scenes": S.PINNED_SCENES,
        "sl01_inherited": {
            "source_path": S.Q34B_SCOPE_LINES_PATH,
            "source_sha256": S.Q34B_SCOPE_LINES_SHA_EXPECT,
            "inherited_from_q34_sha256": S.Q34_SCOPE_LINES_SHA_EXPECT,
            "entry": sl01,
            "note": "SL-01 由 Q34 用户签收，Q34b/Q34c 逐字沿用（closure 校验与 Q34b 原件逐字段一致 + quote_sha256 重算）",
        },
        "d01": S.D_01,
        "initial_deviations": S.INITIAL_DEVIATIONS,
        "deviation_policy": "append-only；LOCK 冻结后规则不改；新偏差须带证据与裁决记录；scope line 须用户签收",
        "scope_line_policy": {
            "user_frozen": S.USER_FROZEN_SCOPE_LINES,
            "rule": "scope line 未经用户签收不得自行降格；仅用户冻结清单（SL-01）可生效，非冻结/自签生效 scope line 被 closure 拒绝；ESTABLISHED 判词带「在 SL-01 范围内」限定语",
        },
        "budget": S.BUDGET,
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "evidence_root": S.ROOT,
        "assets_root": S.ASSETS_ROOT,
        "q34_assets_root_readonly": S.Q34_ASSETS_ROOT,
        "q34b_assets_root_readonly": S.Q34B_ASSETS_ROOT,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instruments-root", default=None)
    ap.add_argument("--prereg-out", default=None)
    a = ap.parse_args(argv)
    from orchestrator.common.runtime_paths import rsi_s2r2c_instruments_dir, rsi_s2r2c_prereg_dir
    inst = Path(a.instruments_root) if a.instruments_root else rsi_s2r2c_instruments_dir()
    manifest = build_instruments(inst)
    prereg = build_prereg(inst)
    out = Path(a.prereg_out) if a.prereg_out else rsi_s2r2c_prereg_dir() / "S2R2C-PREREG.json"
    _write(out, prereg)
    print(json.dumps({"instruments": len(manifest["files"]), "prereg": str(out),
                      "diagnosis_conclusion": prereg["diagnosis_report"]["conclusion"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
