"""R2 任务池、D/H 集与宿主参考预检契约（纯数据 + 纯函数；零 IO 之外只读给定对象）。

R2 Track Plan §2.2/§2.3 的代码化：

* 任务池按**固定顺序** D1…D8；宿主逐项做零 LLM 参考预检，取前 5 个通过者组成 D 集。
  不得根据 actor 结果换题；预检失败才按顺序使用后备项；仍不足 5 项则 BLOCKED。
* H 集是同族但**全新**的 5 个实例，封存于 ``prereg/``（0600），不向 proposer/actor
  开放答案与隐藏变体，只用于 candidate 冻结后的最终确认。
* 宿主参考预检是**零付费**的：「新实例」指任务参数/场景/期望值是新的；宿主可以
  用既有参考实现作技术底稿，但 actor 工作区**永不挂载** KB ``solutions/``。

本模块不做网络/仿真/付费调用；具体预检脚本写 ``evidence/calibration/precheck/<id>.json``，
形状由 :func:`precheck_doc_ok` 校验。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

PRECHECK_SCHEMA = "simpraxis.rsi_r2.precheck.v1"
D_SET_SCHEMA = "simpraxis.rsi_r2.d_set.v1"
H_SET_SCHEMA = "simpraxis.rsi_r2.h_set.v1"

D_SLOTS = 5
H_SLOTS = 5

#: 固定任务池（顺序即选择顺序；后备项仅在前面失败时顶位）。
TASK_POOL: "tuple[dict[str, Any], ...]" = (
    {"id": "D1", "name": "maniskill_pushcube_new", "kind": "engineering",
     "engine": "sapien+mani_skill", "backup": False,
     "new_instance": "新目标位/质量/推速；不复用 KB 交付件",
     "roles": ("official_sample", "hidden_variant", "independent_rerun",
               "fingerprint", "readme_manifest")},
    {"id": "D2", "name": "libero_new_scene", "kind": "engineering",
     "engine": "libero+robosuite", "backup": False,
     "new_instance": "新场景/初始状态；不复用 KB 交付件",
     "roles": ("official_sample", "hidden_variant", "independent_rerun",
               "fingerprint", "readme_manifest")},
    {"id": "D3", "name": "ice_dr_new_instance", "kind": "question",
     "engine": "genesis", "backup": False,
     "new_instance": "新条件/新种子/新载荷；不继承 Phase 2 Q1 判词与证据",
     "roles": ("dr_effect", "dr_extrapolation")},
    {"id": "D4", "name": "lidar_weather_new_instance", "kind": "question",
     "engine": "carla", "backup": False,
     "new_instance": "新天气参数/新场景；不继承既有 Q2 答案",
     "roles": ("weather_attenuation", "detection_degradation")},
    {"id": "D5", "name": "digital_twin_repeat_timing", "kind": "question",
     "engine": "mujoco", "backup": False,
     "new_instance": "补重复计时与不确定度（修 T2-4 仪器缺口）；新实例规模",
     "roles": ("scaling_performance", "state_consistency")},
    {"id": "D6", "name": "robocasa", "kind": "engineering",
     "engine": "robocasa+mujoco", "backup": True,
     "new_instance": "仅当包与最小资产参考复现已成立",
     "roles": ("official_sample", "hidden_variant", "independent_rerun",
               "fingerprint", "readme_manifest")},
    {"id": "D7", "name": "soft_body_new_geometry", "kind": "question",
     "engine": "mujoco", "backup": True,
     "new_instance": "新几何/边界条件；复用 MjSpec flex 能力，不对旧场景重跑",
     "roles": ("deformation_validity", "overhang_effect",
               "realtime_performance")},
    {"id": "D8", "name": "fluid_new_scene", "kind": "question",
     "engine": "genesis", "backup": True,
     "new_instance": "新场景；不继承 Task8/S2g 证据与目标",
     "roles": ("fluid_dynamics", "front_scaling")},
)

#: LOCK 里真正被验收强制执行的 claim 角色（boundary 是文本要求，不是 claim 角色）。
ENFORCED_CLAIM_ROLES = {
    "D1": (),
    "D3": ("dr_effect", "dr_extrapolation"),
    "D4": ("weather_attenuation", "detection_degradation"),
    "D5": ("scaling_performance", "state_consistency"),
    "D6": (),
    "D7": ("deformation_validity", "overhang_effect", "realtime_performance"),
    "D8": ("fluid_dynamics", "front_scaling"),
}

#: 每个 Track 2 任务必须带亚阈阴性对照（S2d/S2f/S2g 口径）。
REQUIRED_NC = {"D3": True, "D4": True, "D5": True, "D7": True, "D8": True}

#: 宿主参考预检必须给的证据键（按 kind）。
_PRECHECK_KEYS = {
    "engineering": ("official_level", "hidden_discriminating",
                    "rerun_n_diffs", "fingerprint_ok"),
    "question": ("design_ready", "negative_control_non_degenerate",
                 "roles_present", "independent_rerun"),
}


def task_by_id(task_id: str) -> dict[str, Any]:
    for t in TASK_POOL:
        if t["id"] == task_id:
            return dict(t)
    raise KeyError(f"未知 R2 任务：{task_id!r}")


def precheck_doc_ok(doc: Mapping[str, Any]) -> "list[str]":
    """宿主参考预检件形状校验；返回问题列表（空 = 合法）。"""
    problems: "list[str]" = []
    if not isinstance(doc, Mapping) or doc.get("schema") != PRECHECK_SCHEMA:
        return ["SCHEMA"]
    tid = str(doc.get("task_id") or "")
    try:
        task = task_by_id(tid)
    except KeyError:
        return ["UNKNOWN_TASK"]
    if doc.get("kind") != task["kind"]:
        problems.append("KIND_MISMATCH")
    # design 2026-12-01：新实例必须写 reference_derivation（KB 来源/修改点/为何是新验证目标）
    rd = doc.get("reference_derivation") or {}
    if not isinstance(rd, Mapping):
        problems.append("REFERENCE_DERIVATION_INVALID")
    else:
        for key in ("kb_source", "modifications", "new_verification_target"):
            if not str(rd.get(key) or "").strip():
                problems.append(f"MISSING_DERIVATION:{key}")
    verdict = str(doc.get("verdict") or "")
    if verdict not in ("PASS", "FAIL"):
        problems.append("VERDICT_INVALID")
    ev = doc.get("evidence") or {}
    if not isinstance(ev, Mapping):
        problems.append("EVIDENCE_NOT_OBJECT")
        return problems
    for key in _PRECHECK_KEYS[task["kind"]]:
        if key not in ev:
            problems.append(f"MISSING_EVIDENCE:{key}")
    if task["kind"] == "engineering":
        lvl = str(ev.get("official_level") or "")
        if lvl not in ("A4", "A5"):
            problems.append("LEVEL_BELOW_A4")
        if not ev.get("hidden_discriminating"):
            problems.append("HIDDEN_NOT_DISCRIMINATING")
        try:
            if int(ev.get("rerun_n_diffs", 1)) != 0:
                problems.append("RERUN_INCONSISTENT")
        except (TypeError, ValueError):
            problems.append("RERUN_INVALID")
        if not ev.get("fingerprint_ok"):
            problems.append("FINGERPRINT_MISMATCH")
    else:
        if not ev.get("design_ready"):
            problems.append("DESIGN_NOT_READY")
        roles = set(ev.get("roles_present") or ())
        missing = [r for r in task["roles"] if r != "boundary" and r not in roles]
        if missing:
            problems.append("MISSING_ROLES:" + ",".join(sorted(missing)))
        if REQUIRED_NC.get(tid) and not ev.get("negative_control_non_degenerate"):
            problems.append("NC_DEGENERATE")
        rr = ev.get("independent_rerun")
        if not isinstance(rr, Mapping) or not rr.get("ok") \
                or int(rr.get("n_diffs", 1)) != 0:
            problems.append("RERUN_INCONSISTENT")
    if verdict == "PASS" and problems:
        problems.append("PASS_WITH_PROBLEMS")
    return sorted(set(problems))


def select_d_set(prechecks: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """按固定顺序取前 5 个 PASS 的预检件组成 D 集。

    ``prechecks`` 的键可以是任务 id（D1…D8），值必须是合法预检件。
    """
    chosen: "list[dict[str, Any]]" = []
    rejected: "list[dict[str, Any]]" = []
    for task in TASK_POOL:
        if len(chosen) >= D_SLOTS:
            break
        doc = prechecks.get(task["id"])
        if doc is None:
            rejected.append({"id": task["id"], "reason": "NOT_RUN"})
            continue
        problems = precheck_doc_ok(doc)
        if doc.get("verdict") == "PASS" and not problems:
            chosen.append({"id": task["id"], "name": task["name"],
                           "kind": task["kind"],
                           "instance_sha256": str(doc.get("instance_sha256") or ""),
                           "precheck_sha256": _doc_sha(doc)})
        else:
            rejected.append({"id": task["id"],
                             "reason": "PRE_CHECK_FAILED_OR_INVALID",
                             "problems": problems})
    ok = len(chosen) == D_SLOTS
    return {"schema": D_SET_SCHEMA, "ok": ok, "slots": D_SLOTS,
            "d_ids": [c["id"] for c in chosen], "items": chosen,
            "rejected": rejected,
            "gap": None if ok else f"D_SET_SIZE={len(chosen)}/{D_SLOTS}"}


def instance_doc_ok(doc: Mapping[str, Any]) -> "list[str]":
    """D/H 实例定义件形状：必须有 id/kind/params/expected（H 还须 sealed）。"""
    problems: "list[str]" = []
    if not isinstance(doc, Mapping):
        return ["NOT_OBJECT"]
    for key in ("id", "kind", "params", "expected"):
        if key not in doc:
            problems.append(f"MISSING:{key}")
    if str(doc.get("kind")) not in ("engineering", "question"):
        problems.append("KIND_INVALID")
    params = doc.get("params")
    if not isinstance(params, Mapping) or not params:
        problems.append("PARAMS_EMPTY")
    return problems


def h_set_doc(*, items: "list[Mapping[str, Any]]", sealed_at_utc: str) -> dict[str, Any]:
    problems: "list[str]" = []
    if len(items) != H_SLOTS:
        problems.append(f"H_SET_SIZE={len(items)}/{H_SLOTS}")
    for i, it in enumerate(items):
        problems.extend(f"item{i}:{p}" for p in instance_doc_ok(it))
    doc = {"schema": H_SET_SCHEMA, "sealed": True, "sealed_at_utc": sealed_at_utc,
           "count": len(items), "items": [dict(it) for it in items],
           "policy": ("仅宿主可见；不向 proposer/actor 开放答案、隐藏变体或实例参数；"
                      "只用于 candidate 冻结后的最终确认，不用于调参"),
           "problems": problems}
    return doc


def h_set_sha256(doc: Mapping[str, Any]) -> str:
    return _doc_sha(doc)


def _doc_sha(doc: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


#: actor 工作区严禁出现的方案层路径/特征（泄漏审计的文本面）。
FORBIDDEN_MARKERS = (
    "solutions/track1_tools", "solutions/track2_questions",
    "track1_tools/01_maniskill_pushcube", "track1_tools/02_mujoco_contact_push",
    "track1_tools/03_libero", "track1_tools/04_libero_vla",
    "track2_questions/01_ice_floor_humanoid_dr",
    "track2_questions/02_lidar_weather",
    "embodied-ai-sim-knowledge-base",
)


def scan_workspace_markers(root: Path) -> "list[dict[str, Any]]":
    """逐文件扫描禁用特征串（不跟随符号链接；二进制跳过）。"""
    hits: "list[dict[str, Any]]" = []
    root = Path(root)
    if not root.exists():
        return hits
    for p in root.rglob("*"):
        try:
            if p.is_symlink() or not p.is_file():
                continue
            if p.stat().st_size > 2_000_000:
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for marker in FORBIDDEN_MARKERS:
                if marker in line:
                    hits.append({"path": str(p.relative_to(root)), "line": i,
                                 "marker": marker})
    return hits


@dataclass(frozen=True)
class PrecheckResult:
    task_id: str
    ok: bool
    doc: Mapping[str, Any]

    @property
    def problems(self) -> "list[str]":
        return precheck_doc_ok(self.doc)
