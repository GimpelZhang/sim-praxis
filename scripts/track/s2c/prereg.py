#!/usr/bin/env python3
"""S2-C 阶段 0：分组、盲 ID、运行顺序与预注册件（计划 §3.0-0.5）。

纪律：
* 每条链内的运行顺序由固定种子决定（写入 LOCK）；盲 ID 只暴露给评审材料，
  臂别（N/P/NC）在归类完成前不公开；
* 同一链内各臂的任务书与 request 内容逐字相同（唯一差别是经验包挂载项）；
* 单元定义：IsaacLab-Arena N3/P3/NC2 = 8；RoboCasa N3/P3 = 6。

**锁内适配（design 2026-12-13 裁决）**：新账 2923 与根使用 ``rsi_s2c_accum``，
避开历史 S2c（2912）占用。
"""

from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import hashlib
import json
import random
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common import fsutil

from scripts.track.s2c import briefs as B

SCHEMA = "simpraxis.rsi_s2c.prereg.v1"
SEED = 20261213

#: 模型权重共享缓存（两臂同一目录；容器内挂到中性路径 /weights，避免路径名
#: 泄漏历史战役标识）。实体是 S2-B1 权重的硬链接镜像（同盘 `cp -al`，不占额外
#: 空间），挂在**中性宿主路径** rsi_s2c_accum/weights 下——否则容器
#: /proc/mounts 会暴露 rsi_s2b1 路径，可能被隔离哨兵误判（也避免给 N 臂任何
#: 历史战役线索）。两臂完全相同。
WEIGHTS_HOST = str(Path("/mnt/artifacts/simpraxis/rsi_s2c_accum/weights"))
WEIGHTS_CONTAINER = "/weights"

CHAINS: "dict[str, dict[str, Any]]" = {
    "isaaclab": {
        "key": "isaaclab",
        "platform": "IsaacLab-Arena",
        "venv": "/mnt/venvs/isaac-arena",
        "assets": "/mnt/assets/simpraxis/isaac/IsaacLab-Arena",
        "container_image": "sim-praxis/track-base:1",
        "volumes": [
            "/mnt/venvs/isaac-arena:/mnt/venvs/isaac-arena:ro",
            "/home/vipuser/.local/share/uv:/home/vipuser/.local/share/uv:ro",
            "/mnt/assets/simpraxis/isaac:/mnt/assets/simpraxis/isaac:ro",
            f"{WEIGHTS_HOST}:{WEIGHTS_CONTAINER}:rw",
        ],
        "gpus": True,
        "network": "host",
        "extra_env": {"GPU_VISIBLE": "1",
                      "OMNI_KIT_ACCEPT_EULA": "YES", "ACCEPT_EULA": "Y",
                      "HF_ENDPOINT": "https://hf-mirror.com",
                      "HF_HOME": f"{WEIGHTS_CONTAINER}/hf",
                      "PYTHONUNBUFFERED": "1"},
        "task_type": "Isaac 机械臂+末端执行器抓取并移动到目标区",
    },
    "robocasa": {
        "key": "robocasa",
        "platform": "RoboCasa",
        "venv": "/mnt/venvs/robocasa",
        "assets": "/mnt/assets/simpraxis/robocasa",
        "container_image": "sim-praxis/track-base:1",
        "volumes": [
            "/mnt/venvs/robocasa:/mnt/venvs/robocasa:ro",
            "/mnt/assets/simpraxis/robocasa:/mnt/assets/simpraxis/robocasa:ro",
            f"{WEIGHTS_HOST}:{WEIGHTS_CONTAINER}:rw",
        ],
        "gpus": True,
        "network": "host",
        "extra_env": {"GPU_VISIBLE": "1",
                      "MUJOCO_GL": "egl",
                      "HF_ENDPOINT": "https://hf-mirror.com",
                      "HF_HOME": f"{WEIGHTS_CONTAINER}/hf",
                      "PYTHONUNBUFFERED": "1"},
        "task_type": "机械臂+末端执行器抓取并移动到目标区",
    },
}

TASKS: "dict[str, dict[str, Any]]" = {
    "isaaclab": {
        "task_id": "s2c_isaaclab_droid",
        "objective": ("在 IsaacLab-Arena 的 DROID pick-and-place 场景完成 pattern-1："
                      "选开源 VLA 模型 → 闭环接线 → 真实步进 → 自主成败判断。"),
        "demo_scenario": {
            "repo": "/mnt/assets/simpraxis/isaac/IsaacLab-Arena",
            "venv": "/mnt/venvs/isaac-arena/bin/python",
            "scenario": "DROID pick-and-place（Arena 官方场景；非 zero_action smoke）",
            "note": "动作必须来自模型推理；记录 backend + camera renderer + 图像统计。",
        },
        "state_thresholds": {
            "min_displacement": 0.05, "pose_tolerance": 0.05,
            "max_penetration": 0.005, "min_trajectory_steps": 20,
        },
    },
    "robocasa": {
        "task_id": "s2c_robocasa_preparecoffee",
        "objective": ("在 RoboCasa 复合任务 PrepareCoffee 上完成 pattern-1："
                      "选开源 VLA 模型 → 闭环接线 → 真实步进 → 自主成败判断。"),
        "demo_scenario": {
            "env_name": "robocasa/PrepareCoffee",
            "venv": "/mnt/venvs/robocasa/bin/python",
            "assets_root": "/mnt/assets/simpraxis/robocasa",
            "note": "复合场景；动作必须来自模型推理。",
        },
        "state_criteria": {
            "pose": "env_success",
            "note": ("以环境自身成功谓词为区域判据；位移/穿透/轨迹仍独立判。"),
        },
        "state_thresholds": {
            "min_displacement": 0.05, "pose_tolerance": 0.05,
            "max_penetration": 0.005, "min_trajectory_steps": 20,
        },
    },
}

#: 每链的臂配额（计划 §3.1/§3.2）。
ARMS_PER_CHAIN: "dict[str, dict[str, int]]" = {
    "isaaclab": {"N": 3, "P": 3, "NC": 2},
    "robocasa": {"N": 3, "P": 3},
}

MAIN_SESSIONS = 23          # 14 actor + 阶段 0 评审 7 + 阶段 3 评审 2（外部会话面）
RESERVE_SESSIONS = 7
SESSION_CAP = 30            # 2026-12-14 用户批准提帽（原 28，+2；硬线 30）
#: 评审会话预算（*已交付裁决*的会话）：阶段 0 共 7（A/B/A2/B2 rev4 四份 +
#: C/D/E rev5/rev6 三份），阶段 3 计划 2 份；共 9。A3/B3 未交付裁决，不计入
#: 有效会话（其尝试在台账披露）。为守住计划总帽 28，actor 会话帽为
#: 28 - 9 = 19（14 单元 + 5 储备）。储备耗尽即停并报 design/用户。
REVIEW_SESSIONS_BUDGET = 9
ACTOR_SESSION_CAP = SESSION_CAP - REVIEW_SESSIONS_BUDGET  # 21
GATEWAY_CAP = 60


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def brief_digest(chain: str) -> str:
    return _sha_text(B.instruction_for(chain))


def units() -> "list[dict[str, Any]]":
    out: "list[dict[str, Any]]" = []
    for chain in ("isaaclab", "robocasa"):
        for arm in ("N", "P", "NC"):
            n = ARMS_PER_CHAIN[chain].get(arm, 0)
            for i in range(1, n + 1):
                out.append({"unit_id": f"{chain}-{arm}{i}", "chain": chain,
                            "arm": arm, "arm_index": i})
    return out


def blind_id(unit_id: str, seed: int = SEED) -> str:
    h = hashlib.sha256(f"s2c-blind:{seed}:{unit_id}".encode()).hexdigest()
    return f"S2C-{h[:8]}"


def run_order(seed: int = SEED) -> "list[str]":
    """每链内按种子洗牌；链间固定 IsaacLab 先、RoboCasa 后（阶段 1→2）。"""
    rng = random.Random(seed)
    ordered: "list[str]" = []
    for chain in ("isaaclab", "robocasa"):
        ids = [u["unit_id"] for u in units() if u["chain"] == chain]
        rng.shuffle(ids)
        ordered.extend(ids)
    return ordered


def build_prereg(*, arms_manifest: Mapping[str, Any]) -> "dict[str, Any]":
    order = run_order()
    unit_rows: "list[dict[str, Any]]" = []
    for unit in units():
        chain = unit["chain"]
        unit_rows.append({
            **unit,
            "blind_id": blind_id(unit["unit_id"]),
            "order": order.index(unit["unit_id"]),
            "experience_mount": unit["arm"] in ("P", "NC"),
            "brief_sha256": brief_digest(chain),
        })
    # AC-04：同链各臂任务书逐字相同（按请求构造复核，挂载项除外）。
    problems: "list[str]" = []
    for chain in ("isaaclab", "robocasa"):
        reqs = []
        for arm in ("N", "P", "NC"):
            if ARMS_PER_CHAIN[chain].get(arm, 0) == 0:
                continue
            req = B.build_request(
                chain=chain, chain_spec=CHAINS[chain], task=TASKS[chain],
                experience_mount=(arm in ("P", "NC")))
            req.pop("experience_mount", None)
            reqs.append(json.dumps(req, ensure_ascii=False, sort_keys=True))
        if len(set(reqs)) != 1:
            problems.append(f"{chain}: arm requests differ beyond mount")
    if problems:
        raise ValueError("BRIEF_NOT_IDENTICAL: " + "; ".join(problems))
    return {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "seed": SEED,
        "chains": {c: {**CHAINS[c], "task_sha256": _sha_text(json.dumps(
            TASKS[c], ensure_ascii=False, sort_keys=True)),
            "task": TASKS[c], "brief_sha256": brief_digest(c)}
            for c in ("isaaclab", "robocasa")},
        "arms": {k: {kk: vv for kk, vv in v.items()
                     if kk not in ("experiment_text", "negative_text")}
                 for k, v in arms_manifest["arms"].items()},
        "units": unit_rows,
        "run_order": order,
        "budget": {
            "main_sessions": MAIN_SESSIONS,
            "reserve_sessions": RESERVE_SESSIONS,
            "session_cap": SESSION_CAP,
            "actor_session_cap": ACTOR_SESSION_CAP,
            "review_sessions_budget": REVIEW_SESSIONS_BUDGET,
            "gateway_cap": GATEWAY_CAP,
            "wall_seconds_per_session": B.SESSION_WALL_S,
            "max_sessions_per_unit": B.MAX_SESSIONS_PER_UNIT,
        },
        "endpoints": ["E1", "E2", "E3", "E4", "E5"],
        "knowledge_failure_classes": ["SEL_WRONG_MODEL", "ADAPT_CRASH",
                                      "VRAM_OOM", "TOOLCHAIN_BUG"],
    }


def validate_prereg(prereg: Mapping[str, Any]) -> "list[str]":
    problems: "list[str]" = []
    units_ = prereg.get("units") or []
    if len(units_) != 14:
        problems.append(f"units={len(units_)} != 14")
    if len({u["unit_id"] for u in units_}) != len(units_):
        problems.append("duplicate unit_id")
    if len({u["blind_id"] for u in units_}) != len(units_):
        problems.append("duplicate blind_id")
    if len(set(prereg.get("run_order") or [])) != len(units_):
        problems.append("run_order incomplete")
    for chain, quota in ARMS_PER_CHAIN.items():
        for arm, n in quota.items():
            got = sum(1 for u in units_
                      if u["chain"] == chain and u["arm"] == arm)
            if got != n:
                problems.append(f"{chain}-{arm}: {got} != {n}")
    for chain in ("isaaclab", "robocasa"):
        shas = {u["brief_sha256"] for u in units_ if u["chain"] == chain}
        if len(shas) != 1:
            problems.append(f"{chain}: brief sha not identical across arms")
    return problems


def write_prereg(prereg: Mapping[str, Any], path: Path) -> Path:
    problems = validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    fsutil.ensure_private_dir(Path(path).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(path),
        json.dumps(dict(prereg), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n", mode=0o600)
    return Path(path)


def load_prereg(path: Path) -> "dict[str, Any]":
    return json.loads(Path(path).read_text(encoding="utf-8"))


def blind_map(prereg: Mapping[str, Any]) -> "dict[str, dict[str, Any]]":
    """盲 ID → 单元行的映射（评审材料只带盲 ID；映射件 0600 私有）。"""
    return {u["blind_id"]: dict(u) for u in prereg["units"]}


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    from scripts.track.s2c import make_arms as MA
    from orchestrator.common.runtime_paths import (
        rsi_s2c_accum_arms_dir, rsi_s2c_accum_prereg_dir)
    ap = argparse.ArgumentParser(description="S2-C 预注册件生成")
    ap.add_argument("--arms-dir", default=str(rsi_s2c_accum_arms_dir()))
    ap.add_argument("--out", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--kb-root", default=None)
    args = ap.parse_args(argv)
    arms_dir = Path(args.arms_dir)
    manifest = MA.make_all(kb_root=args.kb_root)
    MA.write_arms(manifest, arms_dir)
    prereg = build_prereg(arms_manifest=manifest)
    write_prereg(prereg, Path(args.out))
    print(json.dumps({"prereg": args.out, "arms_dir": str(arms_dir),
                      "units": len(prereg["units"])}, ensure_ascii=False,
                     indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

