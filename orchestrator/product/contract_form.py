"""Core B1：从工单确定性生成 Gate1 契约（纯函数，不调模型、不猜平台）。

契约正文落 tasks/<id>/state/contract.json，正文永不含 contract_sha256；
sha256=正文 canonical JSON 的哈希，放入任务 environment 进入 Gate1 绑定摘要。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.delivery_format import DELIVERY_FORMAT_VERSION
from orchestrator.product.delivery_host import infer_proof_goal_min
from orchestrator.product.errors import ProductError

CONTRACT_SCHEMA = "simpraxis.product.contract.v1"
COMMON_CLAUSE = "隐藏材料与验收设备由宿主保管；不读取或注入人工提示文件；未获签收不公开或写入私有库。"
DESIGN_CONSTRAINTS = ("仅依据用户原话与冻结验收清单设计；独立设计会话不看求解结果；隐藏输入仅宿主保管；"
                      "失败只给公开反馈；不得外联未授权范围。")
TIMEOUT_DEFAULTS = {"design_timeout_s": 2400, "solve_timeout_s": 5400,
                    "gate1_timeout_s": 3600, "signoff_timeout_s": 3600}


def canonical_contract_bytes(contract: Mapping[str, Any]) -> bytes:
    return json.dumps(dict(contract), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def contract_sha256(contract: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_contract_bytes(contract)).hexdigest()


def _needs(track: Any, toolchain: Any, clar: list[str]) -> dict[str, Any]:
    return {"status": "needs_clarification", "track": track,
            "toolchain": toolchain, "clarifications": clar}


def _find_platform(platforms: Mapping[str, Any], name: str):
    want = name.strip().lower()
    for key, val in platforms.items():
        if str(key).strip().lower() == want:
            return str(key), val
    return None


def resolve_platform(task: Mapping[str, Any], cfg: Any) -> dict[str, Any]:
    extra = dict(getattr(cfg, "extra", {}) or {})
    platforms = extra.get("platforms") or {}
    if not isinstance(platforms, Mapping):
        platforms = {}
    toolchain = str(task.get("toolchain") or "").strip()
    if toolchain:
        hit = _find_platform(platforms, toolchain)
        if hit is None:
            return _needs(task.get("track"), toolchain, [
                f"工具链 {toolchain!r} 未在 extra.platforms 中配置："
                "不猜平台，也不回退 default_research_platform；"
                "请配置该平台或改用已支持的平台。"])
        return {"status": "ok", "key": hit[0], "entry": hit[1],
                "source": "toolchain", "toolchain": toolchain}
    dkey = str(extra.get("default_research_platform") or "").strip()
    if dkey:
        hit = _find_platform(platforms, dkey)
        if hit is None:
            return _needs(task.get("track"), toolchain or None, [
                f"配置 extra.default_research_platform={dkey!r} 在 extra.platforms 中不存在"])
        return {"status": "ok", "key": hit[0], "entry": hit[1],
                "source": "default_research_platform", "toolchain": toolchain}
    what = f"工具链 {toolchain!r}" if toolchain else "工单未写明工具链"
    return _needs(task.get("track"), toolchain or None, [
        f"无法识别平台（{what}）：请在 extra.platforms 配置对应平台，"
        "或显式设置 extra.default_research_platform；不猜平台。"])


def build_contract(task: Mapping[str, Any], cfg: Any) -> dict[str, Any]:
    extra = dict(getattr(cfg, "extra", {}) or {})
    defaults = extra.get("contract_defaults") or {}
    defaults = defaults if isinstance(defaults, Mapping) else {}
    track = task.get("track")
    statement = str(task.get("statement") or "")
    clar: list[str] = []
    if track not in (1, 2):
        clar.append(f"轨道非法或缺失：{track!r}（须 track_1 或 track_2）")
    if not statement.strip():
        clar.append("用户原话为空，无法形成契约清单")
    _env_in = task.get("environment") if isinstance(
        task.get("environment"), Mapping) else {}
    _cl = _env_in.get("acceptance_clauses")
    clauses: list[str] = []
    if isinstance(_cl, list):
        clauses = [str(x).strip() for x in _cl
                   if isinstance(x, str) and x.strip()]
    if not (3 <= len(clauses) <= 6) or \
            (isinstance(_cl, list) and len(clauses) != len(_cl)):
        clar.append(
            "缺 3–6 条人话验收条款（怎样算做成/怎样不算）：由接单会话起草、"
            "用户当场确认或修改后随 CLI --clause 传入；条款缺失不得回退通用套话"
            "自动接单，请补充后再提交")
    if clar:
        return _needs(track, task.get("toolchain"), clar)
    plat = resolve_platform(task, cfg)
    if plat["status"] != "ok":
        return plat
    entry = plat["entry"]
    if not isinstance(entry, Mapping):
        return _needs(track, task.get("toolchain"),
                      [f"extra.platforms.{plat['key']} 必须为对象"])
    image = str(entry.get("image") or "").strip()
    if not image:
        return _needs(track, task.get("toolchain"),
                      [f"平台 {plat['key']!r} 缺 image 配置；不猜镜像"])
    timeouts: dict[str, int] = {}
    for name, default in TIMEOUT_DEFAULTS.items():
        val = entry.get(name, default)
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            return _needs(track, task.get("toolchain"), [
                f"平台 {plat['key']!r} 的 {name} 必须为正整数，收到 {val!r}"])
        timeouts[name] = val
    env: dict[str, Any] = {
        "image": image, "timeouts": timeouts,
        "platform_resolution": {"key": plat["key"], "source": plat["source"],
                                "toolchain": plat["toolchain"]},
        "acceptance_clauses": list(clauses),
    }
    for key in ("platform_profile", "platform", "environment_description"):
        if entry.get(key) not in (None, ""):
            env[key] = entry[key]
    try:
        from orchestrator.product import provisioning as PR
        env["provisioning_envelope"] = PR.build_authorization_envelope(cfg, entry)
    except ProductError as exc:
        return _needs(track, task.get("toolchain"), [
            f"预置授权信封非法（{exc.code}）：{exc.detail}"])
    scope: list[str] = []
    for src in (task.get("external_contact_scope") or [],
                getattr(cfg, "external_contact_scope", None) or []):
        for item in src:
            text = str(item)
            if text and text not in scope:
                scope.append(text)
    task_media = [str(x) for x in (task.get("media_scope") or [])]
    media = task_media or [str(x) for x in (defaults.get("media_scope") or ["report"])]
    goal_min, goal_hits = infer_proof_goal_min(str(task.get("statement") or ""))
    contract: dict[str, Any] = {
        "schema": CONTRACT_SCHEMA, "task_id": str(task["task_id"]),
        "title": str(task.get("title") or "").strip() or "SimPraxis Gate1",
        "checklist": [statement, *clauses, COMMON_CLAUSE],
        "acceptance_clauses": clauses,
        "design_constraints": str(defaults.get("design_constraints") or DESIGN_CONSTRAINTS),
        "environment": env, "external_contact_scope": scope, "media_scope": media,
        "signoff_required": track == 1, "require_candidates": track == 1,
        "acceptance_level": str(defaults.get("acceptance_level") or "L3"),
        "contract_version": 2 if track == 2 else 1,
        "delivery_format_version": DELIVERY_FORMAT_VERSION,
        "proof_goal_min": goal_min, "proof_goal_hits": list(goal_hits[:8]),
    }
    if track == 2:
        contract["research_label"] = str(defaults.get("research_label") or "")
    return {"status": "ok", "contract": contract}


def write_task_contract(store: Any, cfg: Any, task_id: str) -> dict[str, Any]:
    task = store.get_task(task_id)
    res = build_contract(task, cfg)
    if res["status"] != "ok":
        return res
    contract = res["contract"]
    data = canonical_contract_bytes(contract)
    sha = hashlib.sha256(data).hexdigest()
    path = store.write_task_file(task_id, "state", "contract.json", data)
    env = dict(task.get("environment") or {})
    old_sha = str(env.get("contract_sha256") or "")
    new_env = dict(env, contract_sha256=sha)
    if new_env != env:
        store.update_fields(task_id, environment_json=new_env)
    return {"status": "ok", "contract": contract, "contract_sha256": sha,
            "contract_path": str(path), "changed": old_sha != sha,
            "needs_reapproval": bool(task.get("gate1_digest") and old_sha != sha)}


def verify_task_contract(store: Any, cfg: Any, task_id: str) -> dict[str, Any]:
    task = store.get_task(task_id)
    res = build_contract(task, cfg)
    if res["status"] != "ok":
        raise ProductError("CONTRACT_NEEDS_CLARIFICATION",
                           "; ".join(res["clarifications"]))
    exp_sha = hashlib.sha256(canonical_contract_bytes(res["contract"])).hexdigest()
    path: Path = store.task_path(task_id, "state", "contract.json")
    env = task.get("environment") or {}
    env_sha = str(env.get("contract_sha256") or "")
    if not path.is_file():
        raise ProductError("CONTRACT_MISSING", "缺 state/contract.json")
    file_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if file_sha != exp_sha or env_sha != exp_sha:
        raise ProductError("CONTRACT_CHANGED", (
            f"契约/绑定摘要已变（file={file_sha[:12]} env={env_sha[:12] or '无'} "
            f"期望={exp_sha[:12]}），须重新批准"))
    return res["contract"]
