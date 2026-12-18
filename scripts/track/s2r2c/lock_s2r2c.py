#!/usr/bin/env python3
"""RSI-S2-R2c 预注册 LOCK（冻结面；双通道评审签名后生效）。

verify_lock 重算 rules_sha/prereg_sha/instruments tree sha/judge_code sha/lock sha，核对
engine_head 与盘上文件一致；append_sign 落 signs.json 并回写 lock["signs"]（D 通道写 design_final_sign）。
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

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2r2c_instruments_dir, rsi_s2r2c_prereg_dir)
from scripts.track.s2r2c import prereg as PR  # noqa: E402
from scripts.track.s2r2c import spec as S  # noqa: E402

SCHEMA = S.SCHEMA_LOCK
VERSION = "rev2"
LOCK_NAME = "S2R2C-PREREG-LOCK.json"
# 判件/仪器代码（入 LOCK 冻结；verify_lock 重算 sha；改动须升 rev 重建 LOCK）
JUDGE_CODE_FILES = [
    "scripts/track/s2r2c/spec.py",
    "scripts/track/s2r2c/prereg.py",
    "scripts/track/s2r2c/eval_round.py",
    "scripts/track/s2r2c/closure.py",
    "scripts/track/s2r2c/lock_s2r2c.py",
    "scripts/track/s2r2c/precheck_s2r2c.py",
    "scripts/track/s2r2c/record_lock_sign.py",
    "scripts/track/s2r2b/spec.py",  # s2r2c.spec 继承其 25 checks/阈值/失败类定义
]


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha_file(p: str | Path) -> str:
    p = Path(p)
    if not p.is_file():
        return None
    return _sha_bytes(p.read_bytes())


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _git_head() -> str:
    return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


def _precheck_disk():
    p = rsi_s2r2c_prereg_dir() / "precheck_q34c.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))["checks"]["disk_avail_bytes"]
    except Exception:
        return None


def build_rules(instruments_root: Path) -> dict[str, Any]:
    instruments_root = Path(instruments_root)
    table = json.loads((instruments_root / "numeric_compare_table.json").read_text(encoding="utf-8"))
    acc = json.loads((instruments_root / "acceptance_criteria.json").read_text(encoding="utf-8"))
    cov = json.loads((instruments_root / "citation_coverage_review.json").read_text(encoding="utf-8"))
    blind = json.loads((instruments_root / "blind_review_checklist.json").read_text(encoding="utf-8"))
    manifest = json.loads((instruments_root / "instruments_manifest.json").read_text(encoding="utf-8"))
    fa = json.loads((instruments_root / "failure_analysis.json").read_text(encoding="utf-8"))
    rp = json.loads((instruments_root / "repair_proposals.json").read_text(encoding="utf-8"))
    itp = json.loads((instruments_root / "iteration_protocol.json").read_text(encoding="utf-8"))
    diag = json.loads((instruments_root / "diagnosis_report.json").read_text(encoding="utf-8"))
    pdec = json.loads((instruments_root / "improvement_path_decision.json").read_text(encoding="utf-8"))
    q34b = json.loads((instruments_root / "q34b_baseline_reading.json").read_text(encoding="utf-8"))
    asset = json.loads((instruments_root / "asset_policy.json").read_text(encoding="utf-8"))
    baseline_sha = _sha_file(S.BASELINE_PATH)
    return {
        "scope": {
            "task": "track_2 Q34c：Q34b 平台期诊断+改进战役（诊断根因→改进路径→若可修则改进直到达标或预算耗尽）",
            "e_items": S.E_ITEMS,
            "baseline_point1": S.BASELINE_POINT1_CRITERIA,
            "baseline_point8": S.BASELINE_POINT8_CRITERIA,
            "excluded": ["R2 物理校准（Q35）", "R3 VLA 闭环（Q36）", "R4 策略学习（Q37）",
                         "R5 技能库（Q38）", "真机（proposal 结论 1）"],
        },
        "acceptance_baseline": {
            "path": S.BASELINE_PATH,
            "sha256": baseline_sha,
            "point1_and_point8_bound": True,
        },
        "q34b_basis": {
            "q34b_closeout_root": S.Q34B_ROOT,
            "q34b_closure_path": S.Q34B_CLOSURE_PATH,
            "q34b_closure_sha256": _sha_file(S.Q34B_CLOSURE_PATH),
            "q34b_closure_sha256_expect": S.Q34B_CLOSURE_SHA_EXPECT,
            "q34b_scope_lines_path": S.Q34B_SCOPE_LINES_PATH,
            "q34b_scope_lines_sha256": _sha_file(S.Q34B_SCOPE_LINES_PATH),
            "q34b_scope_lines_sha256_expect": S.Q34B_SCOPE_LINES_SHA_EXPECT,
            "q34_closure_path": S.Q34_CLOSURE_PATH,
            "q34_closure_sha256": _sha_file(S.Q34_CLOSURE_PATH),
            "q34_closure_sha256_expect": S.Q34_CLOSURE_SHA_EXPECT,
            "q34b_verdicts_preserved": "POINT1_NOT_ESTABLISHED / POINT8_PARTIAL / Q34B_PLATEAU（只读不翻案）",
        },
        "diagnosis": {
            "report_file": "instruments/diagnosis_report.json",
            "report_sha256": manifest["files"]["diagnosis_report.json"]["sha256"],
            "conclusion": diag.get("conclusion"),
            "questions": {q: {"answer": (diag.get("questions", {}).get(q, {}) or {}).get("answer"),
                              "summary": (diag.get("questions", {}).get(q, {}) or {}).get("summary")}
                          for q in S.DIAGNOSIS_QUESTIONS},
            "questions_required": S.DIAGNOSIS_QUESTIONS,
            "conclusions_allowed": S.DIAGNOSIS_CONCLUSIONS,
            "improvement_path_decision": pdec.get("decision"),
            "decision_file": "instruments/improvement_path_decision.json",
            "decision_sha256": manifest["files"]["improvement_path_decision.json"]["sha256"],
            "boundaries": diag.get("limitations"),
            "freeze_rule": "诊断结论与改进路径决策 LOCK 冻结；每轮如实记录，不挑好的报；根本判定才触发 DIAGNOSED_FUNDAMENTAL",
        },
        "failure_analysis": {
            "file": "instruments/failure_analysis.json",
            "sha256": manifest["files"]["failure_analysis.json"]["sha256"],
            "failure_classes": fa["failure_classes"],
            "round0_failure_class_counts": fa["round0_failure_class_counts"],
            "round0_failure_class_instances": fa["round0_failure_class_instances"],
            "root_cause_deepening": fa.get("root_cause_deepening"),
            "freeze_rule": "失败分类与检查映射继承 Q34b 冻结不改；每轮新失败类/根因 append 至 runs/round_<NN>/new_failures.json",
        },
        "repair_proposals": {
            "file": "instruments/repair_proposals.json",
            "sha256": manifest["files"]["repair_proposals.json"]["sha256"],
            "proposals": rp["proposals"],
            "coverage_check": rp["coverage_check"],
            "fallback_policy": rp["fallback_policy"],
            "locked_measurement_protocol": rp.get("locked_measurement_protocol"),
            "fc03_resolution_contract": rp.get("fc03_resolution_contract"),
            "asset_policy": asset,
            "freeze_rule": "每未解决失败类 >=1 修复提案（含预期效果/测试方法）LOCK 冻结；测量协议与反绕过条款冻结",
        },
        "iteration_structure": {
            "file": "instruments/iteration_protocol.json",
            "sha256": manifest["files"]["iteration_protocol.json"]["sha256"],
            "max_rounds": itp["max_rounds"],
            "per_round_failure_classes_max": itp["per_round_failure_classes_max"],
            "per_round_procedure": itp["per_round_procedure"],
            "rounds_planned": itp["rounds_planned"],
            "improvement_curve_fields": itp["improvement_curve_fields"],
            "cost_record_fields": itp["cost_record_fields"],
            "newly_passed_checks_definition": itp["newly_passed_checks_definition"],
            "plateau_definition": itp["plateau_definition"],
            "evidence_tree_rule": itp["evidence_tree_rule"],
            "repair_surface": itp["repair_surface"],
            "data_sources_allowed": itp["data_sources_allowed"],
            "q34c_verdicts": itp["q34c_verdicts"],
            "q34c_established_qualifier": itp["q34c_established_qualifier"],
            "diagnosis_conclusions": itp["diagnosis_conclusions"],
            "stop_reasons_allowed": itp["stop_reasons_allowed"],
            "check_to_criterion": itp["check_to_criterion"],
            "cold_run_baseline": itp["cold_run_baseline"],
            "fc03_resolution_contract": itp["fc03_resolution_contract"],
            "implementation_modules": itp["implementation_modules"],
        },
        "stop_conditions": itp["stop_conditions"],
        "cold_run_baseline": S.COLD_RUN_BASELINE,
        "q34b_baseline_reading": {
            "file": "instruments/q34b_baseline_reading.json",
            "sha256": manifest["files"]["q34b_baseline_reading.json"]["sha256"],
            "expected": q34b["expected"],
            "consistent_with_expected": q34b["consistent_with_expected"],
        },
        "pinned_scenes": S.PINNED_SCENES,
        "numeric_comparison": {
            "table_file": "instruments/numeric_compare_table.json",
            "table_sha256": manifest["files"]["numeric_compare_table.json"]["sha256"],
            "paper_table_rows_count": table["paper_table_rows_count"],
            "in_scope_thresholds": table["in_scope_thresholds"],
            "eval_protocols": table["eval_protocols"],
            "scope_note": table["scope_note"],
            "d01_note": S.D_01,
            "freeze_rule": "阈值、协议、指标名单与数据来源一经 LOCK 不得因读数改动（与 Q34/Q34b 同一阈值）；数值偏差如实登记；矛盾即结论不翻案",
        },
        "acceptance_criteria": {
            "file": "instruments/acceptance_criteria.json",
            "sha256": manifest["files"]["acceptance_criteria.json"]["sha256"],
            "checks": acc["checks"],
            "verdict_rules": acc["verdict_rules"],
            "per_round_evaluation": acc["per_round_evaluation"],
        },
        "citation_coverage": {
            "file": "instruments/citation_coverage_review.json",
            "sha256": manifest["files"]["citation_coverage_review.json"]["sha256"],
            "rule": cov["rule"],
            "mapping": cov["mapping"],
            "scope_line_candidates": cov["scope_line_candidates"],
            "required_channel_confirmation": "两通道均须确认 confirmed_no_undeclared_downgrade==true；任何缺口须有用户签收的 scope line；SL-01 由 Q34 沿用（quote_sha256 绑定）",
        },
        "blind_review": {
            "checklist_file": "instruments/blind_review_checklist.json",
            "checklist_sha256": manifest["files"]["blind_review_checklist.json"]["sha256"],
            "dimensions": list(blind["dimensions"]),
            "items_count": len(blind["items"]),
            "protocol": blind["protocol"],
        },
        "smoke_criteria": {
            "file": "instruments/smoke_criteria.json",
            "sha256": manifest["files"]["smoke_criteria.json"]["sha256"],
        },
        "visual_evidence": {
            "spec_file": "instruments/visual_spec.json",
            "spec_sha256": manifest["files"]["visual_spec.json"]["sha256"],
        },
        "verdict_rules": {
            "point1": {"endpoints": ["E1", "E2", "E3"], "definitions": acc["verdict_rules"], "labels": S.POINT1_VERDICTS},
            "point8": {"endpoints": ["E4"], "definitions": acc["verdict_rules"], "labels": S.POINT8_VERDICTS},
            "q34c": {"labels": S.Q34C_VERDICTS, "established_definition": acc["verdict_rules"]["Q34C_ESTABLISHED"],
                     "established_qualifier": S.Q34C_ESTABLISHED_QUALIFIER,
                     "qualifier_machine_check": acc["verdict_rules"]["qualifier_machine_check"],
                     "partial_definition": acc["verdict_rules"]["Q34C_PARTIAL"],
                     "diagnosed_fundamental_definition": acc["verdict_rules"]["Q34C_DIAGNOSED_FUNDAMENTAL"],
                     "not_established_definition": acc["verdict_rules"]["Q34C_NOT_ESTABLISHED"],
                     "stop_reasons_allowed": S.STOP_REASONS,
                     "fc03_not_verdict_threshold": "FC-03 只进失败类计数，不是判词门槛（design 裁决 5）",
                     "instrument_status_mechanism": {
                         "path": S.INSTRUMENT_STATUS_REL, "schema": S.INSTRUMENT_STATUS_SCHEMA,
                         "effect": "instrument_defect=true -> INSTRUMENT_DEFECT; invalid_contaminated=true -> INVALID_CONTAMINATED; flagged true requires non-empty verified evidence_files"},
                     "scope_line_policy": {
                         "user_frozen": S.USER_FROZEN_SCOPE_LINES,
                         "rule": "仅用户冻结清单（当前 SL-01）可生效；非冻结/自签生效 scope line 拒绝并记 problem；新增须新 LOCK rev + 用户签收"},
                     "check_to_criterion": S.CHECK_TO_CRITERION},
            "precedence": acc["verdict_rules"]["precedence"],
            "note": "判词一经确定不重跑不改阈翻案；改进曲线如实记录不挑好的报；scope line 未经用户签收不得自行降格；Q34C_ESTABLISHED 文本必须含「在 SL-01 范围内」；平台期仅记录不作停止",
        },
        "sign_requirements": {
            "lock_sign_channels": ["A", "B", "D"],
            "lock_sign_note": "LOCK 需双通道 A/B（APPROVE 或 APPROVE_WITH_COMMENTS）且 design 终签（channel D，APPROVE 或 APPROVE_WITH_COMMENTS）；每签必须绑定当前 lock_sha256、rules_sha256、engine_head（verify_lock 校验）",
            "final_signs": ["executor", "reviewer", "verifier(design)"],
        },
        "judge_code": {rel: {"sha256": _sha_file(REPO / rel)} for rel in JUDGE_CODE_FILES},
        "deviation_registry": {
            "path": "closeout/deviation_registry.json",
            "scope_lines_path": "closeout/scope_lines.json",
            "policy": "append-only；LOCK 冻结后规则不改；新偏差须带证据与裁决记录；scope line 须用户签收",
            "initial": S.INITIAL_DEVIATIONS,
        },
        "budget": {
            "session_cap": S.BUDGET["session_cap"],
            "sessions_plan": S.BUDGET["sessions_plan"],
            "usd_estimate": S.BUDGET["usd_estimate"],
            "usd_reckoning_line": S.BUDGET["usd_reckoning_line"],
            "gateway_hard_cap": S.BUDGET["gateway_hard_cap"],
            "gateway_task_caps": S.BUDGET["gateway_task_caps"],
            "disk_hard_stop_bytes": S.BUDGET["disk_hard_stop_bytes"],
            "disk_free_bytes_at_lock": _precheck_disk(),
            "disk_free_gib_at_lock": round((_precheck_disk() or 0) / 1024 ** 3, 2),
            "gpu": S.BUDGET["gpu"],
            "closing_checks": {
                "containers": "docker ps -aq | wc -l == 0",
                "gpu_used_mib": "<= 200",
                "zero_unauthorized_push": True,
                "cleanup_order": "保留 evidence_keep → 删大件前复制引用件 → 删后 df 复验；不碰他方目录/在用 venv",
            },
        },
        "scope_line_policy": {
            "user_frozen": S.USER_FROZEN_SCOPE_LINES,
            "rule": "仅用户冻结清单（SL-01）可生效；非冻结/自签 scope line 被 closure 拒绝并记 problem；新增须新 LOCK rev + 用户签收",
        },
        "instrument_status": {
            "path": S.INSTRUMENT_STATUS_REL, "schema": S.INSTRUMENT_STATUS_SCHEMA,
            "effect": "instrument_defect=true -> INSTRUMENT_DEFECT; invalid_contaminated=true -> INVALID_CONTAMINATED",
        },
        "closeout_artifacts": {
            "cost_report": {"path": S.COST_REPORT_REL, "schema": S.COST_REPORT_SCHEMA, "campaign": S.CAMPAIGN_ID},
            "recursive_axis": {"path": S.RECURSIVE_AXIS_REL, "schema": S.RECURSIVE_AXIS_SCHEMA, "campaign": S.CAMPAIGN_ID},
            "rule": "阶段 2 收尾须产 Q34c schema+campaign 的 cost_report/recursive_axis；Q34b 继承件仅作 round0/中间轮基线，closure 拒绝旧 schema",
        },
        "instruments_freeze": "instruments/ 目录为冻结仪器集（instruments_tree_sha256 覆盖整树含 paper）；新增产物写 runs/ 或 prereg/，不得写入 instruments/，否则须升 rev 重建 LOCK",
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "evidence_root": S.ROOT,
        "assets_root": S.ASSETS_ROOT,
        "q34_assets_root_readonly": S.Q34_ASSETS_ROOT,
        "q34b_assets_root_readonly": S.Q34B_ASSETS_ROOT,
        "repo_hygiene": "每次提交 author Junchuan Zhang <zjunchuan@gmail.com> + Co-Authored-By trailer；提交后 check_git_author.sh",
        "new_repo": {"manual_stop_gate": "新仓创建/推送与任何对外发布须用户显式批准 + 密钥扫描零命中 + diff 清单"},
    }


def instruments_tree_sha(instruments_root: Path) -> str:
    items = []
    for p in sorted(Path(instruments_root).rglob("*")):
        if p.is_file() and p.name != "instruments_manifest.json":
            items.append((str(p.relative_to(instruments_root)), _sha_file(p)))
    return _sha_bytes(_canon(items))


def build_lock(*, instruments_root: Path | None = None, prereg_path: Path | None = None,
               engine_head: str | None = None) -> dict[str, Any]:
    instruments_root = Path(instruments_root or rsi_s2r2c_instruments_dir())
    PR.build_instruments(instruments_root)
    prereg = PR.build_prereg(instruments_root)
    prereg_path = Path(prereg_path or (rsi_s2r2c_prereg_dir() / "S2R2C-PREREG.json"))
    prereg_path.parent.mkdir(parents=True, exist_ok=True)
    prereg_path.write_text(json.dumps(prereg, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    rules = build_rules(instruments_root)
    precheck_p = rsi_s2r2c_prereg_dir() / "precheck_q34c.json"
    lock = {
        "schema": SCHEMA,
        "version": VERSION,
        "created_at_iso": utc_now_iso_z(),
        "engine_head": engine_head or _git_head(),
        "plan_sha256": _sha_file(S.PLAN_PATH),
        "baseline_sha256": _sha_file(S.BASELINE_PATH),
        "precheck_sha256": _sha_file(precheck_p),
        "prereg_path": str(prereg_path),
        "prereg_sha256": _sha_file(prereg_path),
        "instruments": json.loads((instruments_root / "instruments_manifest.json").read_text(encoding="utf-8")),
        "instruments_tree_sha256": instruments_tree_sha(instruments_root),
        "rules": rules,
        "rules_sha256": _sha_bytes(_canon(rules)),
        "signs": [],
    }
    lock["lock_sha256"] = lock_digest(lock)
    return lock


def lock_digest(lock: dict[str, Any]) -> str:
    body = {k: v for k, v in lock.items() if k not in ("signs", "sign_history", "lock_sha256", "design_final_sign")}
    return _sha_bytes(_canon(body))


def verify_lock(lock_path: Path, *, check_engine: bool = True) -> list[str]:
    problems: list[str] = []
    lock_path = Path(lock_path)
    if not lock_path.is_file():
        return [f"LOCK 不存在：{lock_path}"]
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if lock.get("schema") != SCHEMA:
        problems.append("schema mismatch")
    if lock.get("version") != VERSION:
        problems.append(f"version mismatch: lock={lock.get('version')} expected={VERSION}")
    if lock_digest(lock) != lock.get("lock_sha256"):
        problems.append("lock_sha256 不匹配（LOCK 被改动或损坏）")
    if not lock.get("plan_sha256") or _sha_file(S.PLAN_PATH) != lock.get("plan_sha256"):
        problems.append("plan_sha256 不匹配或缺失（计划文档缺失/已变化）")
    if not lock.get("baseline_sha256") or _sha_file(S.BASELINE_PATH) != lock.get("baseline_sha256"):
        problems.append("baseline_sha256 不匹配或缺失（验收基准 v2 缺失/已变化）")
    if _sha_file(S.Q34B_CLOSURE_PATH) != S.Q34B_CLOSURE_SHA_EXPECT:
        problems.append("Q34b closure_check.json sha mismatch or missing（Q34b 结案材料缺失/被改动）")
    if _sha_file(S.Q34B_SCOPE_LINES_PATH) != S.Q34B_SCOPE_LINES_SHA_EXPECT:
        problems.append("Q34b scope_lines.json sha mismatch or missing（Q34b 结案材料缺失/被改动）")
    if _sha_file(S.Q34_CLOSURE_PATH) != S.Q34_CLOSURE_SHA_EXPECT:
        problems.append("Q34 closure_check.json sha mismatch or missing（Q34 结案材料缺失/被改动）")
    if _sha_file(S.Q34_SCOPE_LINES_PATH) != S.Q34_SCOPE_LINES_SHA_EXPECT:
        problems.append("Q34 scope_lines.json sha mismatch or missing（Q34 结案材料缺失/被改动）")
    prereg_path = Path(lock.get("prereg_path", ""))
    if not lock.get("prereg_sha256") or not prereg_path.is_file() or _sha_file(prereg_path) != lock.get("prereg_sha256"):
        problems.append("prereg_sha256 不匹配或缺失")
    instruments_root = rsi_s2r2c_instruments_dir()
    manifest = lock.get("instruments", {})
    disk_manifest_p = instruments_root / "instruments_manifest.json"
    if not disk_manifest_p.is_file():
        problems.append("instruments_manifest.json missing")
    else:
        try:
            disk_manifest = json.loads(disk_manifest_p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            disk_manifest = None
        if disk_manifest != manifest:
            problems.append("disk instruments_manifest.json != LOCK instruments manifest")
    for name, meta in manifest.get("files", {}).items():
        p = instruments_root / name
        if not p.is_file():
            problems.append(f"instrument missing: {name}")
        elif _sha_file(p) != meta.get("sha256"):
            problems.append(f"instrument sha mismatch: {name}")
    for rel, meta in manifest.get("sources", {}).items():
        sp = instruments_root / rel
        if not sp.is_file():
            problems.append(f"instrument source missing: {rel}")
        elif _sha_file(sp) != meta.get("sha256"):
            problems.append(f"instrument source sha mismatch: {rel}")
    if instruments_tree_sha(instruments_root) != lock.get("instruments_tree_sha256"):
        problems.append("instruments_tree_sha256 不匹配")
    try:
        cur_rules_sha = _sha_bytes(_canon(build_rules(instruments_root)))
    except Exception as exc:  # noqa: BLE001
        cur_rules_sha = None
        problems.append(f"build_rules failed: {exc}")
    precheck_p = rsi_s2r2c_prereg_dir() / "precheck_q34c.json"
    if not lock.get("precheck_sha256") or not precheck_p.is_file() or _sha_file(precheck_p) != lock.get("precheck_sha256"):
        problems.append("precheck_sha256 不匹配或缺失")
    if cur_rules_sha != lock.get("rules_sha256"):
        problems.append("rules_sha256 不匹配（规则被改动或依赖仪器变化）")
    if check_engine:
        head = _git_head()
        if head != lock.get("engine_head"):
            problems.append(f"engine_head mismatch: lock={lock.get('engine_head')} repo={head}")
    for rel, meta in (lock.get("rules", {}).get("judge_code") or {}).items():
        fp = REPO / rel
        if not fp.is_file():
            problems.append(f"judge code missing: {rel}")
        elif _sha_file(fp) != meta.get("sha256"):
            problems.append(f"judge code sha mismatch: {rel}")
    signs = lock.get("signs") or []
    chans = {s.get("channel") for s in signs}
    if not {"A", "B"} <= chans:
        problems.append("LOCK 双通道签名不足（需 A/B 各一）")
    d_entries = [s for s in signs if s.get("channel") == "D"]
    dfs = lock.get("design_final_sign")
    if not d_entries or not dfs:
        problems.append("LOCK 缺 design 终签（channel D / design_final_sign）")
    elif d_entries[-1] != dfs:
        problems.append("design_final_sign != signs 中 channel D 条目")
    for s in signs:
        ch = s.get("channel")
        if s.get("verdict") not in ("APPROVE", "APPROVE_WITH_COMMENTS"):
            problems.append(f"channel {ch} verdict={s.get('verdict')}")
        if s.get("lock_sha256") != lock.get("lock_sha256"):
            problems.append(f"channel {ch} sign lock_sha256 mismatch")
        if s.get("rules_sha256") != lock.get("rules_sha256"):
            problems.append(f"channel {ch} sign rules_sha256 mismatch")
        if s.get("head") != lock.get("engine_head"):
            problems.append(f"channel {ch} sign head mismatch")
    if dfs:
        if dfs.get("lock_sha256") != lock.get("lock_sha256") or dfs.get("rules_sha256") != lock.get("rules_sha256") \
                or dfs.get("head") != lock.get("engine_head"):
            problems.append("design_final_sign binding mismatch")
        if dfs.get("verdict") not in ("APPROVE", "APPROVE_WITH_COMMENTS"):
            problems.append(f"design_final_sign verdict={dfs.get('verdict')}")
    signs_path = rsi_s2r2c_prereg_dir() / "signs.json"
    if signs_path.is_file():
        sj = json.loads(signs_path.read_text(encoding="utf-8"))
        if sj.get("lock_sha256") != lock.get("lock_sha256") or sj.get("signs") != signs \
                or sj.get("design_final_sign") != dfs:
            problems.append("signs.json 与 LOCK signs/design_final_sign 不一致")
    else:
        problems.append("signs.json missing")
    return problems


def append_sign(lock_path: Path, *, channel: str, signer: str, verdict: str,
                head: str, summary: str = "", findings: list | None = None) -> dict[str, Any]:
    lock = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    if head != lock.get("engine_head"):
        raise SystemExit(f"SIGN_HEAD_MISMATCH sign={head} lock={lock.get('engine_head')}")
    if verdict not in ("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"):
        raise SystemExit(f"BAD_VERDICT {verdict}")
    if channel not in ("A", "B", "D"):
        raise SystemExit("BAD_CHANNEL")
    old_same = [s for s in (lock.get("signs") or []) if s.get("channel") == channel]
    if old_same:
        lock["sign_history"] = list(lock.get("sign_history") or []) + old_same
    signs = [s for s in (lock.get("signs") or []) if s.get("channel") != channel]
    entry = {"channel": channel, "signer": signer, "verdict": verdict, "head": head,
             "rules_sha256": lock["rules_sha256"], "lock_sha256": lock["lock_sha256"],
             "signed_at_iso": utc_now_iso_z(), "summary": summary, "findings": findings or []}
    signs.append(entry)
    signs.sort(key=lambda s: s.get("channel", ""))
    lock["signs"] = signs
    if channel == "D":
        lock["design_final_sign"] = entry
    Path(lock_path).write_text(json.dumps(lock, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    signs_path = rsi_s2r2c_prereg_dir() / "signs.json"
    signs_path.write_text(json.dumps({"lock_sha256": lock["lock_sha256"], "signs": signs,
                                      "design_final_sign": lock.get("design_final_sign")},
                                     ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return entry


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", default=str(rsi_s2r2c_prereg_dir() / LOCK_NAME))
    b.add_argument("--engine-head", default=None)
    v = sub.add_parser("verify")
    v.add_argument("--lock", default=str(rsi_s2r2c_prereg_dir() / LOCK_NAME))
    v.add_argument("--allow-engine-drift", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "build":
        lock = build_lock(engine_head=args.engine_head)
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(lock, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(json.dumps({"lock": str(out), "rules_sha256": lock["rules_sha256"],
                          "lock_sha256": lock["lock_sha256"], "engine_head": lock["engine_head"]},
                         ensure_ascii=False))
        return 0
    problems = verify_lock(Path(args.lock), check_engine=not args.allow_engine_drift)
    print(json.dumps({"ok": not problems, "problems": problems}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
