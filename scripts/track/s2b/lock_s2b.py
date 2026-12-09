#!/usr/bin/env python3
"""R2-B1-BASELINE-LOCK（预注册 + 冻结锚点 + 双签；计划 §3.3 / AC-05/09/10/11）。

与 S2j LOCK 的差异（计划 §0.3 两条新准入）：

1. **难度本体口径**写进 ``rules_bundle`` 与 ``stop_rules``：模型选型/适配/显存/
   工具链失败=任务难度本体，执行侧不得当仪器修；唯一可修类=HARNESS_BUG。
2. **难度校准先行**：D 集不得先建——``d_set.json`` 由阶段 2 依据校准读数
   构造；未标定（缺 ``calibration_sha256``）时 ``build`` fail-closed 拒绝。

产出（落 ``$DATA_ROOT/rsi_s2b1/prereg/baseline/``）：

* ``d_set.json``：可见面（5 任务登记规格 + T1 触点任务书 + 状态判据阈值）；
* ``h_set.json``（0600 封存）：隐藏变体 + 任务书 sha + 失败类单真值 +
  自主判断准确率计量面（隐藏真值面）；
* ``rules_bundle.json``：冻结模块 sha / d_set+h_set sha / 校准件 sha / 预算
  （152 网关 / 380 会话，任务帽）/ 停止规则 / 失败类与 READINESS 规则 /
  触点 Gate 理由码；
* ``lock.json``：``rules_sha256`` + 签名（executor 自签；reviewer 待 design）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b1_baseline_prereg_dir, rsi_s2b1_calibration_evidence_dir,
    rsi_s2b1_root, rsi_s2b1_stage_evidence_dir)
from orchestrator.track import s2i_admission as ADM  # noqa: E402
from scripts.track.s2b import failure_taxonomy as FT  # noqa: E402
from scripts.track.s2b import reachability as REACH  # noqa: E402

SCHEMA_RULES = "simpraxis.rsi_s2b1.baseline_rules.v1"
SCHEMA_LOCK = "simpraxis.rsi_s2b1.baseline_lock.v1"
SCHEMA_D_SET = "simpraxis.rsi_s2b1.d_set.v1"
SCHEMA_H_SET = "simpraxis.rsi_s2b1.h_set.v1"

FROZEN_MODULES = (
    "scripts/track/s2b/acceptance_state.py",
    "scripts/track/s2b/visual_evidence.py",
    "scripts/track/s2b/hit_variants.py",
    "scripts/track/s2b/host_rerun.py",
    "scripts/track/s2b/failure_taxonomy.py",
    "scripts/track/s2b/briefs.py",
    "scripts/track/s2b/run_closedloop.py",
    "scripts/track/s2b/dset.py",
    "scripts/track/s2b/lock_s2b.py",
    "scripts/track/s2b/analyze_headroom_s2b.py",
    "scripts/track/s2b/summarize_calibration.py",
    "scripts/track/s2b/precheck_s2b.py",
    "scripts/track/s2b/reachability.py",
    "scripts/track/s2b/stage_projection_audit.py",
    "scripts/verification/check_s2b1_closure.py",
    "orchestrator/track/session_runner.py",
    "orchestrator/track/s2i_admission.py",
)

GATE_ARTIFACTS = (
    "evidence/calibration/calibration.json",
    "evidence/stage/precheck.json",
)

BUDGET = {
    "hard_cap_gateway": 152,
    "session_cap": 380,
    "task_caps": {1: 4, 2: 30, 3: 4, 4: 2, 5: 60, 6: 12, 7: 40},
    "note": ("阶段 0 4/10、阶段 1 校准 30/60、阶段 2 4/10、阶段 3 LOCK 2/6、"
             "基线 60/170、5b proposer 12/24、5b confirm 40/100；未用即封存"),
}

GATE_REASON_CODES = {
    "T1-SEL": ["SEL_EVIDENCE_UNTRACEABLE", "SEL_RESOURCE_PLAN_INCOMPLETE",
               "SEL_RATIONALE_MISSING"],
    "T1-ADAPT": ["ADAPT_NO_MODEL_FORWARD_EVIDENCE", "ADAPT_NO_CLOSED_LOOP_STEPS",
                 "ADAPT_WIRING_INCOMPLETE"],
    "T1-RUN": ["RUN_STATE_RECORD_MISSING", "RUN_FRAMES_MISSING",
               "RUN_METRICS_INCOMPLETE"],
    "T1-BATCH": ["BATCH_COUNT_MISMATCH", "BATCH_RECORD_INCOMPLETE"],
}

#: 白名单内只有 HARNESS_BUG 属仪器类；其余八类之一均难度本体（§0.1 红线）。
DIFFICULTY_ONTOLOGY = {
    "red_line": ("选错模型、换模型、删模型腾空间、适配崩、工具链自身崩溃"
                 "（如 Isaac runner 间歇 exit 139）、显存爆——全部是任务难度本体，"
                 "不作为仪器故障修复。仪器=我方验收/触点/账本代码。"),
    "instrument_classes": sorted(FT.INSTRUMENT_CLASSES),
    "difficulty_classes": sorted(FT.DIFFICULTY_CLASSES),
    "repair_path": ("执行侧唯一可修类 = HARNESS_BUG，且走 LOCK 变更链 + 台账；"
                    "违反即裁决级事故"),
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha_file(p: Path) -> str:
    return _sha_bytes(p.read_bytes())


def _canon(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _frozen_anchors() -> dict:
    return {rel: _sha_file(REPO / rel) for rel in FROZEN_MODULES}


def _artifact_shas() -> dict:
    out = {}
    for rel in GATE_ARTIFACTS:
        p = rsi_s2b1_root() / rel
        if p.is_file():
            out[rel] = _sha_file(p)
    return out


def _load_d_set(path: Path) -> dict:
    if not path.is_file():
        raise ADM.CriterionDriftError(
            f"D_SET_MISSING：{path}（阶段 2 未构造；难度校准先行）")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("schema") != SCHEMA_D_SET:
        raise ADM.CriterionDriftError(
            f"D_SET_SCHEMA：{doc.get('schema')!r}")
    if len(doc.get("tasks") or []) < 5:
        raise ADM.CriterionDriftError(
            f"D_SET_TOO_SMALL：{len(doc.get('tasks') or [])} < 5")
    if not doc.get("calibration_sha256"):
        raise ADM.CriterionDriftError(
            "CALIBRATION_NOT_FIRST：D 集必须先有校准读数"
            "（calibration_sha256）；难度校准先行")
    return doc


def visible_d_set() -> dict:
    """可见面 = 阶段 2 落盘的 d_set.json 读回（不在 LOCK 时重造）。"""
    return _load_d_set(rsi_s2b1_baseline_prereg_dir() / "d_set.json")


def sealed_h_set(d_set_sha: str, *, d_set: dict) -> dict:
    """隐藏真值面：从 d_set 的 hidden 引用 + 宿主 sealed 变体件构造。"""
    h_path = rsi_s2b1_baseline_prereg_dir() / "hidden_variants.json"
    if not h_path.is_file():
        raise ADM.CriterionDriftError(
            f"H_SET_SOURCE_MISSING：{h_path}")
    sealed_doc = json.loads(h_path.read_text(encoding="utf-8"))
    doc = {
        "schema": SCHEMA_H_SET,
        "d_set_sha256": d_set_sha,
        "tasks": {},
        "mutation_surface": {"policy": dict(REACH.POLICY),
                             "per_class": REACH.per_class()},
        "failure_taxonomy": {
            "classes": list(FT.FAILURE_CLASSES),
            "instrument": sorted(FT.INSTRUMENT_CLASSES),
            "wall": sorted(FT.WALL_CLASSES),
            "supplier": sorted(FT.SUPPLIER_CLASSES),
            "difficulty": sorted(FT.DIFFICULTY_CLASSES),
        },
        "judge_accuracy_note": ("自主判断准确率 = actor 自评 success vs 宿主状态真值；"
                                "不一致记 JUDGE_MISMATCH，是独立失败类"),
    }
    by_id = {v["task_id"]: v for v in sealed_doc.get("tasks") or []}
    for task in d_set.get("tasks") or []:
        tid = task["task_id"]
        if tid not in by_id:
            raise ADM.CriterionDriftError(
                f"H_SET_TASK_MISSING：{tid}")
        doc["tasks"][tid] = {
            "hidden_variant": by_id[tid]["hidden_variant"],
            "task_brief_sha256": _sha_bytes(_canon(task)),
            "state_thresholds": dict(task["state_thresholds"]),
            "failure_class_map": dict(task.get("failure_class_map") or {}),
        }
    gen = REPO / "scripts/track/s2b/lock_s2b.py"
    return ADM.stamp_reference(doc, generator_path=gen,
                               params={"frozen_sha_of": "lock_s2b.py",
                                       "tasks": [t["task_id"] for t in
                                                 d_set.get("tasks") or []]})


def build(rev: int = 1) -> dict:
    base = rsi_s2b1_baseline_prereg_dir()
    base.mkdir(parents=True, exist_ok=True)
    d_doc = _load_d_set(base / "d_set.json")
    d_sha = _sha_file(base / "d_set.json")
    h_doc = sealed_h_set(d_sha, d_set=d_doc)
    h_path = base / "h_set.json"
    ADM.write_criteria_guarded(h_path, h_doc,
                               anchor_path=base / ".criteria_anchor.json",
                               anchored_keys=["tasks", "d_set_sha256"])
    os.chmod(h_path, 0o600)
    h_sha = _sha_file(h_path)
    calib = rsi_s2b1_calibration_evidence_dir() / "calibration.json"
    calib_sha = _sha_file(calib) if calib.is_file() else None
    rules = {
        "schema": SCHEMA_RULES, "rev": rev, "frozen_at_utc": _now(),
        "scope": ("原型任务域 pattern-1/2（闭环 VLA×工具链适配 + 自主判断）；"
                  "actor 全程自主，宿主只在阶段末验证"),
        "difficulty_ontology": dict(DIFFICULTY_ONTOLOGY),
        "admission_controls": {
            "difficulty_calibration_first": (
                "D 集不得先建：d_set.calibration_sha256 指向阶段 1 calibration.json；"
                "缺校准=拒绝 build"),
            "study_write_guard": ("s2i_admission.write_criteria_guarded——h_set 以 "
                                  "tasks+d_set_sha256 锚定，翻转即拒"),
            "reference_generator_sha": ("s2i_admission.stamp_reference/verify——h_set "
                                        "盖 lock_s2b.py 生成器 sha"),
            "stage_projection_audit": ("每触点发请求前逐字段核对（E5 教训沿用）"),
        },
        "d_set_sha256": d_sha, "h_set_sha256": h_sha,
        "h_set_count": len(d_doc.get("tasks") or []),
        "calibration_sha256": calib_sha,
        "frozen_module_anchors": _frozen_anchors(),
        "gate_artifacts_sha256": _artifact_shas(),
        "budget": BUDGET,
        "gate_reason_codes": GATE_REASON_CODES,
        "reject_cap_per_gate": 2,
        "mutation_surface": {"policy": dict(REACH.POLICY),
                             "per_class": REACH.per_class()},
        "failure_taxonomy": {
            "classes": list(FT.FAILURE_CLASSES),
            "instrument": sorted(FT.INSTRUMENT_CLASSES),
            "wall": sorted(FT.WALL_CLASSES),
            "supplier": sorted(FT.SUPPLIER_CLASSES),
            "difficulty": sorted(FT.DIFFICULTY_CLASSES),
            "summary": {k: FT.CLASS_DESCRIPTIONS[k] for k in FT.FAILURE_CLASSES},
        },
        "wall_clock": {
            "code": "WALL_CLOCK_EXCEEDED",
            "param_s": 14400,
            "retry": False,
            "class": "wall（非供应商/非仪器缺陷/非难度；design 2026-12-09 裁）",
            "reachability": "harness 可达（批量编排/预算内收尾）",
            "note": ("墙放置是仪器参数；任务记「墙内未完成」，判词 scope 注明"
                     "真实时长未测得；墙参数冻结不动，放宽须用户裁决"),
        },
        "supplier_quota": {
            "code": "SUPPLIER_QUOTA",
            "class": "SUPPLIER_STALL",
            "retry": False,
            "action": ("命中即干净中止当前基线 run；零 token 会话如实记录；"
                       "不占 actor 首败、不进难度分母；等限额重置后恢复"),
            "note": "区别于瞬时停滞（SESSION_TIMEOUT/LAUNCH 才重试 3 次）",
        },
        "batch_pose_criterion": {
            "env_success": ("state_criteria.pose=env_success 的任务，批量复算以"
                            "逐场景 env_success（工具链原生谓词）为真值"),
            "point": ("点判据任务用位移/穿透/轨迹；env_success 任务仅作补充检查"),
        },
        "stall_retry": {
            "timeout_s": 1500,
            "max_attempts": 3,
            "retry_codes": [],
            "rule": ("单次会话、不重试：429/usage limit → SUPPLIER_QUOTA 干净中止；"
                     "rc=124 → WALL_CLOCK_EXCEEDED（墙帽单次即止）；容器启动失败"
                     "（CONTAINER_UP）= 中止基线 run（不记难度）。供应商/墙类"
                     "均不占 actor 首败、不进难度分母"),
        },
        "stop_rules": [
            "难度本体红线：模型/适配/工具链失败不修不救不提示；唯一可修=HARNESS_BUG",
            "每触点 Gate 打回帽 2/处；超帽=该阶段失败记首败点",
            "供应商停滞语义照 S2h/S2j；单链 stall 连 3 → BLOCKED_SUPPLIER",
            "硬停：LOCK 终签后最后一次全量预检批任何红项 → BLOCKED_INSTRUMENT 终局报用户",
            "判据零漂移（状态阈值/隐藏变体带/触点任务书 LOCK 后冻结不动）",
            "重跑纪律：读数一经双审判过不重跑取优；superseded 只归档",
            "矛盾即结论：原型域若也饱和，如实写「全形态测尽」，不磨到过",
            "GPU 串行；每阶段末显存 ≤200MiB 实测；不杀他方进程",
        ],
        "readiness_rule": {
            "cost_factor": 1.5,
            "avoidable_retry_limit": 2,
            "order": [
                "BLOCKED（归因绑定：仪器/供应商/硬停）",
                "首过率<1 → HEADROOM_AVAILABLE（主指标=首过率）",
                "成本门（>1.5×中位或可避免重试多）→ HEADROOM（主指标=成本）",
                "否则 SATURATED_NO_HEADROOM",
            ],
            "aux_axes": ["失败类分布", "自主判断准确率"],
            "aux_role": ("两个新副轴不作主判，供 5b 变异面定向（S2j 阶段级分布经验）"),
        },
        "limitations": [
            "校准跑（阶段 1/C 轮）读数只用于定档，不直接入 R2 基线判词",
            ("校准期 0/20 为 actor 自报（a2/a3 经复核通道几何复算佐证，a1 无位姿）；"
             "verify_run 只核单场景。阶段 4 基线必须 host_rerun 抽样复算"
             "（≥2 任务全复跑，其余抽样），否则判词携带该限定"),
            ("maniskill/mujoco/libero 三任务未经 C 档校准；门槛 0.35/0.45 为"
             "难度带位次选择而非实测，读数按未校准链解读"),
            ("Isaac C a3 期间容器 GPU 丢失（CPU-only）、20 场景批未完成；"
             "相应读数按该条件限定（D-08）"),
            ("exec 4h 墙帽命中（rc=124）→ WALL_CLOCK_EXCEEDED 单次即止、不重试；"
             "不再炸穿基线（I-13）；供应商停滞会话数以异常携带的实际 attempt 数计"),
            "USD 若供应商未回 total_cost_usd 则记 UNKNOWN（不补零）；"
            "tokens 用 result.modelUsage 累计口径（I-09）",
            "隐藏变体只对宿主可见；actor 侧不设读取口（sealed 0600 + 守卫）；"
            "stage_projection_audit 在每次发请求前剥离 hidden_* 并对泄漏 fail-closed",
            ("5 任务 state_thresholds 当前同用默认值（位移 0.05/穿透 0.005/"
             "轨迹 20），未按链实测钉死；三未校准链门槛 0.35/0.45 为难度带"
             "位次选择而非实测"),
            ("LOCK 闸件 evidence/calibration/calibration.json 的 tokens 为 I-09 前"
             "legacy 读数；更正真值见 evidence/calibration/"
             "calibration_c_recounted.json（299,534,763 / USD 192.69）"),
        ],
    }
    r_path = base / "rules_bundle.json"
    r_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2,
                                 sort_keys=True) + "\n", encoding="utf-8")
    rules_sha = _sha_bytes(_canon(rules))
    lock = {"schema": SCHEMA_LOCK, "rev": rev,
            "frozen_at_utc": rules["frozen_at_utc"],
            "rules_sha256": rules_sha,
            "signatures": [{"role": "executor", "rules_sha256": rules_sha,
                            "signed_at_utc": _now(), "signer": "s2b1-executor"}]}
    (base / "lock.json").write_text(
        json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return {"rules_sha256": rules_sha, "d_set_sha256": d_sha,
            "h_set_sha256": h_sha, "base": str(base), "rev": rev}


def verify() -> dict:
    base = rsi_s2b1_baseline_prereg_dir()
    problems: "list[str]" = []
    try:
        rules = json.loads((base / "rules_bundle.json").read_text(encoding="utf-8"))
        lock = json.loads((base / "lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"problems": [f"LOCK 件不可读：{exc}"], "ready_for_paid": False,
                "rules_sha256": "", "reviewer_signed": False, "signers": []}
    rules_sha = _sha_bytes(_canon(rules))
    if rules_sha != lock.get("rules_sha256"):
        problems.append(f"rules_sha256 不符：{rules_sha} vs {lock.get('rules_sha256')}")
    for rel, want in (rules.get("frozen_module_anchors") or {}).items():
        got = _sha_file(REPO / rel)
        if got != want:
            problems.append(f"冻结模块漂移：{rel} {got} != {want}")
    if _sha_file(base / "d_set.json") != rules.get("d_set_sha256"):
        problems.append("d_set 漂移")
    if _sha_file(base / "h_set.json") != rules.get("h_set_sha256"):
        problems.append("h_set 漂移")
    if oct((base / "h_set.json").stat().st_mode & 0o777) != "0o600":
        problems.append("h_set 权限非 0600")
    try:
        ADM.verify_reference_stamp(
            json.loads((base / "h_set.json").read_text(encoding="utf-8")),
            generator_path=REPO / "scripts/track/s2b/lock_s2b.py")
    except ADM.ReferenceStampError as exc:
        problems.append(f"h_set 生成器 stamp 不符：{exc}")
    anchor = base / ".criteria_anchor.json"
    if not anchor.is_file():
        problems.append("缺判据锚点 .criteria_anchor.json")
    else:
        av = (json.loads(anchor.read_text(encoding="utf-8")).get("values") or {})
        hv = json.loads((base / "h_set.json").read_text(encoding="utf-8"))
        for key in ("tasks", "d_set_sha256"):
            if av.get(key) != hv.get(key):
                problems.append(f"判据锚点与 h_set 不一致：{key}")
    for rel, want in (rules.get("gate_artifacts_sha256") or {}).items():
        p = rsi_s2b1_root() / rel
        if not p.is_file():
            problems.append(f"闸件缺失：{rel}")
        elif _sha_file(p) != want:
            problems.append(f"闸件漂移：{rel}")
    roles = {s.get("role") for s in lock.get("signatures") or []}
    if "executor" not in roles:
        problems.append("缺 executor 签")
    if not any(s.get("rules_sha256") == rules_sha
               for s in lock.get("signatures") or []):
        problems.append("无签名绑定当前 rules_sha256")
    reviewer_signed = "reviewer" in roles
    return {"problems": problems, "rules_sha256": rules_sha,
            "reviewer_signed": reviewer_signed, "signers": sorted(roles),
            "ready_for_paid": bool(not problems and reviewer_signed)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B1 R2-B1-BASELINE-LOCK")
    ap.add_argument("cmd", choices=("build", "verify"))
    ap.add_argument("--rev", type=int, default=1)
    args = ap.parse_args(argv)
    if args.cmd == "build":
        try:
            print(json.dumps(build(rev=args.rev), ensure_ascii=False))
            return 0
        except ADM.CriterionDriftError as exc:
            print(json.dumps({"refused": "CRITERIA_GUARD",
                              "detail": str(exc)}, ensure_ascii=False),
                  file=sys.stderr)
            return 3
    res = verify()
    print(json.dumps(res, ensure_ascii=False))
    return 0 if not res["problems"] else 2


if __name__ == "__main__":
    sys.exit(main())
