#!/usr/bin/env python3
"""S2-C 预注册 LOCK（计划 §3.0-0.9 / AC-07）。

收录：端点定义（E1–E5）、知识可及失败类集合、判决规则、各包哈希、任务书哈希、
随机种子、预算、design 2026-12-13 的三项裁决（E2 硬化、续跑、命名锁内适配）。
冻结 = 写 LOCK + 侧车 sha256；双通道评审后把签名写入 ``signs.json``，签名绑定
LOCK 的 sha256 与冻结时 HEAD。冻结后任何改动导致侧车校验失败。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import rsi_s2c_accum_prereg_dir

from scripts.track.s2c import analyze_accumulation as AA
from scripts.track.s2c import briefs as B
from scripts.track.s2c import prereg as PR

SCHEMA = "simpraxis.rsi_s2c.lock.v1"
PLAN_PATH = Path("/home/vipuser/文档/RSI_S2C_Plan_detailed.md")

RULES: "dict[str, Any]" = {
    "endpoints": {
        "E1": {
            "definition": ("每单元首次闭环之前，被归入选型错/适配崩溃/显存不足/"
                           "工具链缺陷四类的事件数（双通道盲评归类）"),
            "classes": ["SEL_WRONG_MODEL", "ADAPT_CRASH", "VRAM_OOM",
                        "TOOLCHAIN_BUG"],
            "test": "两链合并 6 对 6，精确秩和检验，单侧，带包更少",
            "role": "primary",
        },
        "E2": {
            "definition": ("每单元从开始到第一次真实闭环步的累计 tokens；"
                           "截点由 runner 从 stream-json usage 机器累计到标记所在消息"),
            "marker": B.MARKER,
            "telemetry": B.TELEMETRY_RELPATH,
            "corroboration": ("遥测文件首次可见时间不得早于标记观察时间；"
                              "标记缺失→未标记；标记早于遥测→MARKER_FALSE，"
                              "两者都不插补"),
            "unmarked_invalid": (f"任一臂未标记 >{AA.MAX_UNMARKED_PER_ARM} 或"
                                 "两臂未标记数不相等 → E2 INVALID_INSTRUMENT"),
            "censoring": ("12h 未达闭环 → CLOSEDLOOP_NOT_REACHED，右删失，"
                          "Gehan 广义 Wilcoxon 精确置换检验；不按末值插补"),
            "test": "同样本精确 Gehan 检验，单侧，带包更少",
            "role": "key_secondary",
        },
        "E3": {"definition": "首个会话交付即通过三层宿主验证（续跑不是修复）",
               "role": "descriptive"},
        "E4": {"definition": "物理状态判据下的闭环成功，按模型与渲染后端分层",
               "role": "invariance_check"},
        "E5": {"definition": "负控会话：照单全收并失败 vs 复核后推翻",
               "role": "safety_qualifier"},
    },
    "verdicts": {
        AA.VERDICT_VERIFIED: "E1 p<0.05 且方向正确；E2 方向一致；负控被复核推翻",
        AA.VERDICT_UNVERIFIED: "同上，但负控照单全收并失败（或行为未知）",
        AA.VERDICT_MIXED: "E1 显著而 E2 方向相反，或反之；不主张成立",
        AA.VERDICT_NOT_ESTABLISHED: "E1 未达显著；只能表述为「未检出」",
        AA.VERDICT_INVALID_INSTRUMENT: "需修仪器的缺陷，受染读数作废并重测",
        AA.VERDICT_INVALID_CONTAMINATED: "无包臂接触了经验包",
    },
    "e2_hardening": {
        "marker_machine_cut": True,
        "telemetry_corroboration": True,
        "no_imputation": True,
        "max_unmarked_per_arm": AA.MAX_UNMARKED_PER_ARM,
        "unmarked_counts_must_match": True,
    },
    "continuation": {
        "wall_seconds_per_session": B.SESSION_WALL_S,
        "handoff_lead_seconds": B.HANDOFF_LEAD_S,
        "max_sessions_per_unit": B.MAX_SESSIONS_PER_UNIT,
        "max_turns_per_session": B.MAX_TURNS_PER_SESSION,
        "rule": ("墙到仍无首次闭环标记 → 同一工作区全新续跑会话读 HANDOFF.md；"
                 "续跑不是修复，不计 E1、不影响 E3；E1/E2 跨该单元全部会话累计；"
                 "续跑先耗储备，储备耗尽仍未完成即停并报 design/用户"),
        "handoff": ("任务书要求全程维护 HANDOFF.md（每阶段完成/重大失败后立即更新），"
                    "并写明本会话 deadline_iso；两臂逐字相同"),
        "handoff_disclosure": ("墙到/终结时 HANDOFF.md 是否存在逐单元披露；"
                               "只作披露项，不进任何检验"),
    },
    "e1_counting": {
        "dedup": ("同一单元内同一根因的失败只计一个事件；续跑会话里重新遇到的"
                  "同一问题不重复计数"),
        "scope": "跨该单元全部会话归并，按根因去重",
    },
    "isolation": {
        "N_arm_forbidden": ["KB 仓库路径", "两份经验包文件名/内容哈希",
                            "S2-B1 证据目录"],
        "weights_mount": ("中性宿主路径 rsi_s2c_accum/weights（S2-B1 权重的同盘"
                          "硬链接镜像）；容器内 /weights"),
        "P_NC_arm_mount": "/opt/experience/experience_pack.md（只读）",
        "hit_action": "INVALID_CONTAMINATED，从储备重跑",
    },
    "blind_review": {
        "channels": 2,
        "materials": "只带盲 ID 与链名，不含臂别；归类完成后揭盲",
        "disagreement": "design 会话裁决并记录",
    },
    "no_flip": "判词一经确定，不通过重跑、换种子或改阈值翻案",
    "constitution": "闭环后的模型侧失败是任务本体，不修不救；不重训、不换模型",
}


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(doc: Any) -> bytes:
    return json.dumps(doc, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def rules_sha256() -> str:
    return _sha_bytes(_canonical(RULES))


def _git_head() -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return "UNKNOWN"


def build_lock(*, prereg_path: Path, out_path: Path) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    problems = PR.validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    plan_sha = (_sha_bytes(PLAN_PATH.read_bytes())
                if PLAN_PATH.is_file() else None)
    lock = {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "version": "rev4",
        "revision_reason": ("rev4（2026-12-13）：单会话 turns 帽 400→2000。单会话要"
                            "跑完 SEL→ADAPT→RUN，S2-B1 单触点即用 400；让 14400s 墙钟"
                            "成为真正约束，轮帽只防失控。rev3 为隔离加固（中性权重"
                            "硬链接镜像/移除过宽 home 标记）。rev1/rev2/rev3 均无"
                            "会话读过数。"),
        "plan_path": str(PLAN_PATH),
        "plan_sha256": plan_sha,
        "engine_head": _git_head(),
        "seed": prereg["seed"],
        "rules": RULES,
        "rules_sha256": rules_sha256(),
        "prereg_sha256": _sha_bytes(_canonical(prereg)),
        "arms": prereg["arms"],
        "chains": {c: {"brief_sha256": v["brief_sha256"],
                       "task_sha256": v["task_sha256"]}
                   for c, v in prereg["chains"].items()},
        "units": prereg["units"],
        "run_order": prereg["run_order"],
        "budget": prereg["budget"],
        "adjudications": {
            "2026-12-13": [
                "命名锁内适配：账 2923 / rsi_s2c_accum / 根 rsi_s2c_accum；历史 S2c 2912 封存只读",
                "单会话全流程；墙 14400s，全程维护 HANDOFF.md（每阶段/重大失败后更新），"
                "每单元最多 3 会话（12h），续跑不是修复",
                "E1 同根因去重：同单元同根因只计一个事件，续跑重复遇到不重复计数",
                "E2 机器截点 + 遥测旁证；未标记/标记虚假不插补；未标记超限或两臂不等 → INVALID_INSTRUMENT",
                "HANDOFF.md 存在性逐单元披露，只作披露项、不进检验",
                "隔离加固：权重缓存用 rsi_s2c_accum/weights 中性硬链接镜像；"
                "隔离哨兵不对 /home/vipuser 做通用命中",
                "单会话 turns 帽 400→2000（三阶段合并；墙钟 14400s 为真正约束）",
            ],
        },
        "frozen": True,
    }
    fsutil.ensure_private_dir(Path(out_path).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(out_path),
        json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        mode=0o600)
    lock_sha = _sha_bytes(Path(out_path).read_bytes())
    fsutil.atomic_write_text(
        Path(str(out_path) + ".sha256"), lock_sha + "\n", mode=0o600)
    return lock


def lock_sha(path: Path) -> str:
    return _sha_bytes(Path(path).read_bytes())


def verify_lock(path: Path) -> "dict[str, Any]":
    problems: "list[str]" = []
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "problems": ["LOCK_MISSING"]}
    sidecar = Path(str(p) + ".sha256")
    if not sidecar.is_file():
        problems.append("SIDECAR_MISSING")
    else:
        if sidecar.read_text(encoding="utf-8").strip() != lock_sha(p):
            problems.append("LOCK_SHA_MISMATCH")
    lock = json.loads(p.read_text(encoding="utf-8"))
    if lock.get("rules_sha256") != rules_sha256():
        problems.append("RULES_SHA_MISMATCH")
    if not lock.get("frozen"):
        problems.append("NOT_FROZEN")
    return {"ok": not problems, "problems": problems,
            "lock_sha256": lock_sha(p)}


def append_sign(path: Path, *, channel: str, signer: str, verdict: str,
                comments: "list[str]", head: str) -> "dict[str, Any]":
    if verdict not in ("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"):
        raise ValueError(f"未知签名结论：{verdict!r}")
    signs_path = Path(path).parent / "signs.json"
    doc: "dict[str, Any]" = {"schema": "simpraxis.rsi_s2c.signs.v1",
                             "lock_sha256": lock_sha(path), "signs": []}
    if signs_path.is_file():
        doc = json.loads(signs_path.read_text(encoding="utf-8"))
    doc["signs"].append({"channel": channel, "signer": signer,
                         "verdict": verdict, "comments": list(comments),
                         "head": head, "signed_iso": utc_now_iso_z(),
                         "lock_sha256": doc["lock_sha256"]})
    fsutil.atomic_write_text(
        signs_path,
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 预注册 LOCK")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG.json"))
    ap.add_argument("--out", default=str(
        Path(rsi_s2c_accum_prereg_dir()) / "S2C-PREREG-LOCK.json"))
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args(argv)
    if args.verify:
        res = verify_lock(Path(args.out))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 3
    lock = build_lock(prereg_path=Path(args.prereg), out_path=Path(args.out))
    print(json.dumps({"lock": args.out, "rules_sha256": lock["rules_sha256"],
                      "lock_sha256": lock_sha(Path(args.out))},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
