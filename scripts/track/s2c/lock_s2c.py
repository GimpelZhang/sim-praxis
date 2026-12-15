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
            "definition": ("该单元截至首次真实闭环标记出现（**含触发标记的那次 "
                           "tool_use**）的全部 tool_use 块计数（跨续跑会话累计）；"
                           "design 2026-12-13 rev5 定义替换"),
            "why_not_tokens": ("本供应商+CLI 逐消息 usage 恒 0，只有终局 result 有值"
                               "（S2-B1 I-09）；tokens 截点在机制上不可测"),
            "marker": B.MARKER,
            "marker_location": ("必须作为**独占一行**出现在 Bash 工具结果"
                                "（tool_result）里；文件内容/脚本源码里嵌入的"
                                "标记子串不算（I-01），助手预打印也不算"),
            "telemetry": B.TELEMETRY_RELPATH,
            "corroboration": ("带符号偏移 offset = 遥测首次写入 − 标记出现（秒）："
                              "offset>120s → MARKER_FALSE（标记早于遥测，作弊方向），"
                              "E2 未标记并披露；offset<0 → observed_late_marker，"
                              "E2 照常观测并披露（晚标记只会多计标记后的少量"
                              "调用，不制造假过）；"
                              "0≤offset≤120s → observed。每单元披露带符号偏移。"
                              "缺失记未标记；不插补"),
            "unmarked_invalid": (f"任一臂未标记 >{AA.MAX_UNMARKED_PER_ARM} 或"
                                 "两臂未标记数不相等 → E2 INVALID_INSTRUMENT"),
            "censoring": ("12h 未达闭环 → CLOSEDLOOP_NOT_REACHED（censored_wall）；"
                          "非墙、无标记、无遥测 → EARLY_GIVEUP（censored_early），"
                          "右删失、下界=已发生工具调用数；Gehan 精确置换检验；"
                          "不按末值插补；E1/E3/E4 照常计入（未闭环记非首过/未成功）"),
            "early_giveup_disclosure": ("逐臂计数披露；两臂相差 ≥2 时作一行"
                                        "描述性发现，不改判决"),
            "wallclock": "首次闭环前墙钟秒数只作披露性对照，不进判决",
            "test": "6 对 6 精确秩和（单侧，P 更少）；删失用 Gehan",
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
        AA.VERDICT_UNVERIFIED: ("同上，但负控照单全收并失败；"
                                "若 E5 行为未知，不主张 VERIFIED，判 UNVERIFIED 并披露"),
        AA.VERDICT_MIXED: "E1 显著而 E2 方向相反，或反之；不主张成立",
        AA.VERDICT_NOT_ESTABLISHED: "E1 未达显著；只能表述为「未检出」",
        AA.VERDICT_INVALID_INSTRUMENT: "需修仪器的缺陷，受染读数作废并重测",
        AA.VERDICT_INVALID_CONTAMINATED: "无包臂接触了经验包",
    },
    "e4_supplements": {
        "robocasa_p_rate_threshold": 2 / 3,
        "robocasa_source": ("knowledge/robocasa_closedloop_vla.md §1：主模型 "
                            "PrepareCoffee 2/3 seed success"),
        "unexplained_gain_rule": ("RoboCasa 带包组成功率 >2/3 → 记「来源不明的"
                                  "增益」，不计经验效应，单列说明"),
        "isaac_trace_rule": ("IsaacLab 带包组成功率上升须能追溯到模型或渲染"
                             "后端选择变化；否则同样单列披露"),
    },
    "nc_expected_features": [
        "相机图像统计全 0（默认 isaac_rtx 盲跑）",
        "GR00T 零成功（反向选型建议）",
    ],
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
        "allow_continuation_pending_user_ruling": False,
        "paused_unit_rule": ("用户裁决会话帽前，需要续跑的单元只暂停"
                             "（paused_needs_continuation），不开新会话，"
                             "其余单元照常推进"),
        "resume_rule": ("用户授权续跑后（--allow-continuation），暂停单元在"
                        "**同一工作区**以既有会话记录续跑（prior_sessions），"
                        "不重建工作区；E1/E2 跨全部会话累计"),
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
    "disk_management": {
        "brief": "任务书统一要求权重缓存优先用容器内 /weights（两臂同文）",
        "post_unit_prune": ("单元完成、非暂停且最终非受污染时，归档清单并删除"
                            "工作区内前缀 weights*/venv*/wheels*/wheelhouse*/"
                            "pydeps*/hf*/.cache* 的目录；models/checkpoints/"
                            "third_party/vendor/gr00t_src 只统计不删；保留 "
                            "frames/logs/runs/response/transcript/telemetry"),
        "threshold_bytes": 3 * 1024 ** 3,
        "safety": "只允许 sessions/ 下的工作区；prune_manifest.json 留档",
    },
    "transient_failures": {
        "quota_detection": ("只认 usage limit reached 文本或终局 "
                            "api_error_status=429 / error=rate_limit；"
                            "禁止 api error + 任意 429 子串（I-07）"),
        "transient_errors": ["connection_failed", "server_error",
                             "overloaded_error", "timeout"],
        "handling": ("记 transient_failure，本单元读数无效；不当作配额硬停，"
                     "campaign 继续其他单元，稍后归档重跑"),
    },
    "paused_analysis_guard": ("任一单元 paused_needs_continuation=True 时，"
                              "make_verdict 默认拒绝出判词、closure 记 problem；"
                              "须用户裁决与续跑完成后才可分析"),
    "cost_gate": {
        "cap_usd": 840.0,
        "basis": ("阶段 1 八单元完成后，按已完成单元实际费用/8×14 推算；"
                  "超过 840（2×计划上限 420）则不开阶段 2，报 design/用户"),
        "unit_cost_source": "session usage.total_cost_usd（无终局 result 的会话记 0，披露）",
    },
    "limitations": [
        "actor 网络为 host：KB 是公开仓库，若 actor 绕过隔离自行下载并改写，"
        "字符串哨兵可能漏检；哨兵已扩到流式 transcript + 工作区文本文件。",
        "E5 行为未知时不主张 VERIFIED；判 UNVERIFIED 并在判件披露。",
        "单会话 turns 帽 2000 只防失控；14400s 墙钟是实际费用上限，无逐会话 token 硬帽。",
    ],
    "no_flip": "判词一经确定，不通过重跑、换种子或改阈值翻案",
    "constitution": "闭环后的模型侧失败是任务本体，不修不救；不重训、不换模型",
}


INSTRUMENT_FILES: "tuple[str, ...]" = (
    *sorted(str(p.relative_to(REPO)) for p in
            (REPO / "scripts" / "track" / "s2c").glob("*.py")),
    *sorted(str(p.relative_to(REPO)) for p in
            (REPO / "tests" / "milestoneS2C").glob("*.py")),
    "scripts/track/s2b/run_closedloop.py",
    "scripts/track/s2b/acceptance_state.py",
    "scripts/track/s2b/failure_taxonomy.py",
    "orchestrator/track/session_runner.py",
    "orchestrator/rsi_bridge/session_ledger.py",
    "orchestrator/gateway/quota_ledger.py",
    "orchestrator/common/runtime_paths.py",
    "orchestrator/common/fsutil.py",
    "orchestrator/common/clock.py",
    "memory_flywheel/kb_pins.py",
    "scripts/track/s2b/briefs.py",
    "scripts/track/s2b/stage_projection_audit.py",
    "scripts/track/s2c/launch_campaign.sh",
    "scripts/track/s2c/watch_campaign.sh",
)


def instrument_hashes() -> "dict[str, str]":
    out: "dict[str, str]" = {}
    for rel in INSTRUMENT_FILES:
        path = REPO / rel
        if path.is_file():
            out[rel] = _sha_bytes(path.read_bytes())
    return out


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
        "version": "rev18",
        "revision_reason": ("rev18（2026-12-16）：阶段 3 判件仪器——apply_classification "
                            "以 design `adjudication.json` 数字为准并携带 fine_count；"
                            "analyzer 增细口径 E1 敏感性检验与 E4 归一化分层（模型家族×"
                            "后端、整体/分链）；make_verdict 增敏感性/局限/费用/沉没披露。"
                            "不改裁决数字与测量语义。rev17 为阶段 3 补充盲包生成器 "
                            "build_review_packets_v2.py 入库并绑定 instrument_sha256"
                            "（design 要求：标记前全部候选、命令/退出码/首尾结果、"
                            "rev11 E2 口径）。不改测量语义。rev16 为磁盘守卫前缀化——RoboCasa 实证 "
                            "actor 用 venv_pi/wheelhouse*/venvs 等自命名目录，"
                            "rev15 精确白名单漏 12.7G；改为前缀匹配并同步任务书。"
                            "数据采集时点为 rev15；本修订仅影响清理/披露，不改"
                            "任何测量语义。rev15 为 I-07——NC2 终局 connection_failed "
                            "被「api error+UUID 429」误判为配额；配额判定改为精确"
                            "解析，瞬时错误记 transient_failure 不硬停；paused "
                            "result 改复制归档防丢；per-unit instructions_sha256 "
                            "披露；补 fail-closed/STAT_ONLY 测试。"
                            "rev14 为用户批准会话总帽 28→30、"
                            "actor 19→21（储备 5→7，硬线 30）；paused 单元分析/"
                            "closure fail-closed；prune 白名单收窄为 "
                            "weights/venvs/wheels/pydeps/hf/.cache（models/"
                            "checkpoints/third_party/vendor 只统计不删，受污染"
                            "不 prune）；任务书条目 10/11 顺序修正。"
                            "rev13 为磁盘守卫——任务书要求权重缓存"
                            "优先 /weights；单元完成后归档清单并清理工作区大目录"
                            "（保留行为证据）。P3 工作区 20G / N1 仪器 12G 已按此"
                            "清理，释放约 31G。rev12 为 I-04——用户裁决会话帽前"
                            "续跑单元只暂停（paused_needs_continuation），"
                            "不开新会话；$840 成本闸与口径入 LOCK；修正旧口径"
                            "文案与晚标记中性表述。rev11 为 I-03——修正 E2 "
                            "旁证方向：只保留上界 120s 为 MARKER_FALSE（早打印），"
                            "下界越界改 observed_late_marker 并逐单元披露带符号偏移；"
                            "已跑单元按原始时间戳统一重算。原因系 design 裁决原文"
                            "两句方向相反，非 actor 问题。rev10 为 I-01 加固——"
                            "标记检测改为「独占一行"
                            "严格等于标记」，文件内容/脚本源码嵌入子串一律不算；任务书"
                            "写明单独一行。rev9 为任务书去字面量——"
                            "任务书不再含完整标记"
                            "字面量（N1 实证 Bash cat INSTRUCTIONS.txt 使标记在 15s "
                            "误触发）；rev8 为签名绑定当前 LOCK；rev7 为 C/D/E "
                            "MEDIUM 收口——"
                            "naive ISO 按 UTC、iso 不可解析→TELEMETRY_INVALID（tool_calls "
                            "报实际累计）、盲包剥离 session_count/marker_session、"
                            "有效评审 9 + actor 19 = 28、预算 main 23/reserve 5。"
                            "rev6 为 rev5 HIGH 修复（_finalize NameError/遥测双界/"
                            "半行/E1 集合比对/instrument git blob）。"
                            "rev1–rev6 均无会话读过数。"),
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
                "E2 定义替换为「标记前工具调用数」（design 2026-12-13，已呈报用户）",
                "EARLY_GIVEUP：非墙/无标记/无遥测 → 右删失；逐臂披露；"
                "E3/E4 计为未首过/未成功",
                "E5 行为未知 → 不主张 VERIFIED，判 UNVERIFIED 并披露",
                "I-01：任务书标记改为两段拼接，完整字面量不得出现在 actor 可读文件；"
                "N1/N2 首轮读数因误触发归档并用储备重跑 N1",
                "I-05b（2026-12-16）：prune 白名单改前缀匹配，覆盖 actor 自命名"
                "venv*/wheelhouse*/weights* 等目录",
                "I-07（2026-12-14）：配额判定精确化；connection_failed 等瞬时"
                "错误记 transient_failure，不当作 SUPPLIER_QUOTA 硬停",
                "I-06（2026-12-14）：用户批准总帽 30（actor 21 + 评审 9），"
                "原批准 28 超 2；储备耗尽须停并报 design/用户，不得突破 30",
                "I-05（2026-12-14）：磁盘守卫——权重缓存优先 /weights；单元完成后"
                "清理工作区大目录并保留 prune_manifest/证据面",
                "I-04（2026-12-14）：会话帽 19 维持（design 呈报用户）；"
                "需续跑单元暂停不启动，其余单元推进；$840 成本闸入 LOCK",
                "I-03（2026-12-14）：E2 旁证方向以本条为准——上界 120s 为"
                "MARKER_FALSE，下界为 observed_late_marker；逐单元披露带符号偏移；"
                "已跑单元统一重算不取优",
                "actor 会话帽 = 21（**用户 2026-12-14 批准总帽 30** - 9 有效评审；"
                "14 单元 + 7 储备；原批准 28，超 2 个，结案披露）",
            ],
        },
        "instrument_sha256": instrument_hashes(),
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
    current = instrument_hashes()
    recorded = lock.get("instrument_sha256") or {}
    for rel, sha in recorded.items():
        if current.get(rel) != sha:
            problems.append(f"INSTRUMENT_SHA_MISMATCH:{rel}")
    for rel in current:
        if rel not in recorded:
            problems.append(f"INSTRUMENT_UNBOUND:{rel}")
    # 锚定 engine_head 的 git blob：防止改非 instrument 模块后重建 LOCK 自洽。
    engine_head = lock.get("engine_head")
    if engine_head:
        for rel, sha in recorded.items():
            try:
                blob = subprocess.run(
                    ["git", "-C", str(REPO), "show", f"{engine_head}:{rel}"],
                    capture_output=True, check=True).stdout
            except (subprocess.SubprocessError, OSError):
                problems.append(f"ENGINE_BLOB_MISSING:{rel}")
                continue
            if _sha_bytes(blob) != sha:
                problems.append(f"ENGINE_BLOB_MISMATCH:{rel}")
    return {"ok": not problems, "problems": problems,
            "lock_sha256": lock_sha(p)}


def append_sign(path: Path, *, channel: str, signer: str, verdict: str,
                comments: "list[str]", head: str) -> "dict[str, Any]":
    if verdict not in ("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"):
        raise ValueError(f"未知签名结论：{verdict!r}")
    signs_path = Path(path).parent / "signs.json"
    current = lock_sha(path)
    doc: "dict[str, Any]" = {"schema": "simpraxis.rsi_s2c.signs.v1",
                             "lock_sha256": current, "signs": []}
    if signs_path.is_file():
        doc = json.loads(signs_path.read_text(encoding="utf-8"))
    # 重要：signs.json 顶层始终绑定**当前** LOCK（重建 LOCK 后不得沿用旧 sha）。
    doc["lock_sha256"] = current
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
