#!/usr/bin/env python3
"""RSI-S2-R1 预注册 LOCK（冻结面；双通道评审签名后生效）。

verify_lock 重算 rules_sha/prereg_sha/instruments tree sha/lock sha，核对 engine_head 与
盘上文件一致；append_sign 落 signs.json 并回写 lock["signs"]。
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

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2r1_prereg_dir, rsi_s2r1_instruments_dir  # noqa: E402
from scripts.track.s2r1 import prereg as PR  # noqa: E402
from scripts.track.s2r1 import spec as S  # noqa: E402

SCHEMA = S.SCHEMA_LOCK
VERSION = "rev5"
LOCK_NAME = "S2R1-PREREG-LOCK.json"


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha_file(p: str | Path) -> str:
    return _sha_bytes(Path(p).read_bytes())


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _git_head() -> str:
    return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()



def _precheck_disk():
    p = rsi_s2r1_prereg_dir() / "precheck_s2r1.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))["checks"]["disk_avail_bytes"]
    except Exception:
        return None

def build_rules(instruments_root: Path) -> dict[str, Any]:
    table = json.loads((instruments_root / "numeric_compare_table.json").read_text(encoding="utf-8"))
    manifest = json.loads((instruments_root / "instruments_manifest.json").read_text(encoding="utf-8"))
    return {
        "scope": {
            "task": "track_2 Q33 Real2Worlds2Real 复现（A1-三 全链 + A3 三模块，排除真机）",
            "e1_items": S.E1_ITEMS,
            "degradation_order": S.DEGRADATION_ORDER,
            "excluded": ["真机（proposal 结论 1）", "论文未提及处不推测", "不重训论文未涉及模型"],
        },
        "numeric_comparison": {
            "table_file": "instruments/numeric_compare_table.json",
            "table_sha256": manifest["files"]["numeric_compare_table.json"]["sha256"],
            "paper_table_rows_count": len(table["paper_table_rows"]),
            "in_scope_thresholds": table["in_scope_thresholds"],
            "paper_rows_scope": PR.PAPER_ROWS_SCOPE,
            "eval_protocols_note": "N1-N10 的评估协议/种子/聚合与阈值依据见 instruments/numeric_compare_table.json 顶层 eval_protocols 与 rationale（整表 sha256 已绑定于 table_sha256）",
            "d01_note": S.D_01,
            "freeze_rule": "阈值与指标名单一经 LOCK 不得因读数改动；数值偏差如实登记；矛盾即结论不翻案",
        },
        "blind_review": {
            "checklist_file": "instruments/blind_review_checklist.json",
            "checklist_sha256": manifest["files"]["blind_review_checklist.json"]["sha256"],
            "dimensions": ["network_structure", "losses", "dataflow_preprocess"],
            "protocol": "双通道独立盲评、包带命令原文不截断、不含训练结果、揭盲前冻结；分歧 design 裁决；同一根因只计一项",
        },
        "visual_evidence": {
            "spec_file": "instruments/visual_spec.json",
            "spec_sha256": manifest["files"]["visual_spec.json"]["sha256"],
        },
        "smoke_criteria": {
            "file": "instruments/smoke_criteria.json",
            "sha256": manifest["files"]["smoke_criteria.json"]["sha256"],
        },
        "verdict_rules": {
            "definitions": {
                "E1_all_complete": "8 项 E1 矩阵（A1-1..A1-5, A3-1..A3-3）全部 status==complete；completion(item) := smoke_criteria[item] 全部交付/管线/契约条目通过（smoke_criteria 文本不含数字阈值；所有数字门槛只由 E2 N1-N10 判定，两轴正交）",
                "E2_evaluable": "in_scope_thresholds 10 项（N1..N10）逐项机判 pass/fail",
                "E2_majority": "E2 达阈数 >= 6/10（严格多数）",
                "core_modules": "A3-1/A3-2/A3-3 三个核心重实现模块（对应 E2 的 N8/N9/N10）",
                "core_all_not_attained": "N8、N9、N10 全部 fail（无论 A1 项是否完成）",
                "deviation_covered": "每一 fail 项在 closeout/deviation_registry.json 有已登记条目（id+证据+说明）",
            },
            "precedence": [
                "1) INSTRUMENT_DEFECT：仪器缺陷，LOCK 链修复后重测（独立判词）",
                "2) INVALID_CONTAMINATED：污染作废重跑（独立判词）",
                "3) REPRODUCED：E1_all_complete 且 E2 10/10 pass",
                "4) REPRODUCED_WITH_DEVIATIONS：E1_all_complete 且 E2_majority 且每一 fail 项 deviation_covered（含 D-01）",
                "5) NOT_REPRODUCED：core_all_not_attained（诚实负结果，能力边界读数）",
                "6) PARTIAL_REPRODUCTION：其余情形（按降级序砍模块/部分项未完成，逐项边界如实）",
            ],
            "note": "判词一经确定不重跑不改阈值翻案；递归性副轴只登记不进判决；分歧以本节 precedence 唯一裁定",
        },
        "e3_aggregation": "双通道各 12 项逐项 1/0；pass_rate=通过/12；E3 pass 当且仅当两通道均 >=0.8 且无 HIGH 未决分歧（design 裁决后计 1/0）",
        "deviation_registry": {
            "path": "closeout/deviation_registry.json",
            "policy": "append-only；LOCK 冻结后规则不改；新偏差须带证据与裁决记录",
            "initial": [S.D_01,
                        "D-02：执行环境为 Isaac Sim 6.2.0 / Isaac Lab 3（isaaclab 28.0.0）/ Newton 1.6.1 / Warp 1.17.0（来源：当前工作区既有 venv 与上游 real2sim/docs/ENVIRONMENTS.md 支持矩阵，非论文正文；论文未逐版本提及仿真栈）；采用上游 6.2 profile 与 Lab 3 导入序锁内适配",
                        "D-03：真机排除（proposal 结论 1）；Table 1(a)(b) 不作为数值判分",
                        "D-04：Table 2/3/S1 论文原评测切片/基线/任务数据未公开；逐项摘录为外部锚，E2 以 in_scope_thresholds 判分（Table S2 为定性表不参与数值对照）",
                        "D-05：/mnt 清理三批（batch1 小根/batch2 大根/batch3 archives 数据 tar 先流式提取文档/判件 68.9MB 后删）；权重副本删前逐文件 sha256（1398 unique inodes）：1278 个 HF 文件 repo/revision 钉死、103 个 HF cache 元数据（repo/revision null，自动下载缓存）、15 个 OpenPI GCS 资产 source_url+sha256（GCS 桶根 HTTP 200、对象路径 HTTP 404，无 HF revision；恢复配方：openpi 官方资产/ DAVIAN-Robotics/pi05_droid_jointpos HF 转换仓库（README 指向 gs://openpi-assets-simeval/pi05_droid_jointpos），以 manifest sha256 逐件校验）、2 个 0 字节本地标记；本地训练/来源不明文件 0",
                        "D-06：A1-1 走轻量路线（Agent-Blender + mesh 背景；proposal A2 省显存替代）；SAM3D/SAM3/DA3/VGGT/3DGRUT 重型视觉重建栈不启用（gated/权重未配置），Table 2 外部锚不判分",
                        "D-07：A1-2 以 native Newton/PhysX 合成滑移试验替代论文 Table 3 的 7 个真实视频参数任务（EV-RealPhys/IRIS/GAUGE 原评测切片与基线未随仓库发布）；N6 仅判管线数值验收，不冒充 Table 3",
                        "D-08：A3-2 以自建轻量 2D/3D 操作任务替代论文 Stack Cups/Fold Cloth 原任务（任务定义/数据未开源）；N9 判机制方向与保守阈值，不冒充 Table S1",
                        "D-09：A3-1 以自建 cloud_q29 合成示范（40 训练/10 held-out 固定种子）替代论文 60 条真机示范；N8 判训练器/运行时契约与可学性，不冒充论文真机 ACT 精度",
                        "D-10：A3-3 使用开源仓库自带样例/手描述与合成目标位姿，不涉及论文真机手标定或真机部署",
                        ]},
        "budget": {
            "session_cap": S.BUDGET["session_cap"],
            "sessions_plan": S.BUDGET["sessions_plan"],
            "usd_estimate": S.BUDGET["usd_estimate"],
            "usd_reckoning_line": S.BUDGET["usd_reckoning_line"],
            "gateway_hard_cap": S.BUDGET["gateway_hard_cap"],
            "gateway_task_caps": S.BUDGET["gateway_task_caps"],
            "disk_hard_stop_bytes": S.BUDGET["disk_hard_stop_bytes"],
            "disk_free_bytes_at_lock": _precheck_disk(),
            "disk_free_gib_at_lock": round((_precheck_disk() or 0) / 1024**3, 2),
            "repro_disk_budget": {
                "datasets_and_weights_cap_bytes": 80 * 1024**3,
                "training_outputs_cap_bytes": 30 * 1024**3,
                "total_new_repro_footprint_cap_bytes": 120 * 1024**3,
                "hard_stop_free_bytes": 10 * 1024**3,
                "overflow_action": "超出单项 cap 先停报用户；free < 10GiB 硬停（计划 §7）",
            },
            "gpu": S.BUDGET["gpu"],
        },
        "cleanup": {
            "manifest_path": "/mnt/artifacts/simpraxis/rsi_s2r1/prereg/prune_manifest.json",
            "addendum_path": "/mnt/artifacts/simpraxis/rsi_s2r1/prereg/prune_manifest_archives_addendum.json",
            "note": "计划称分两批；实际 batch1(小根)+batch2(大根)+batch3(archives 数据 tar，先流式提取文档/判件 68,905,918 B 至 closeout/evidence_keep/archives/ 后删 3 个 tar；batch3 路径 post-hoc 审计见 closeout/cleanup_batch3_guard_audit.json)。manifest 的 guards.protected_unchanged 已改为显式清单（不含 archives，archives 归 addendum 管辖）。precheck_s2r1.json sha256 入 LOCK hash 链。",
            "precheck_path": "/mnt/artifacts/simpraxis/rsi_s2r1/prereg/precheck_s2r1.json",
            "manifest_sha256": _sha_file("/mnt/artifacts/simpraxis/rsi_s2r1/prereg/prune_manifest.json"),
            "addendum_sha256": _sha_file("/mnt/artifacts/simpraxis/rsi_s2r1/prereg/prune_manifest_archives_addendum.json"),
            "addendum_note": "archives 3 个数据 tar（28,349,931,251 B）由用户 2026-12-17 补充授权覆盖，先流式提取 8,944 件文档/判件/签名/视觉（68,905,918 B 表观 / 约 89MB du 块占用）至 closeout/evidence_keep/archives/ 后以 batch3 删除；路径通过 guard_target 事后审计（post-hoc 复核件 closeout/cleanup_batch3_guard_audit.json；batch3 删除时 use same rm_rf_literal/guard 流程）",
            "target": "free >=200GiB; protected untouched",
        },
        "new_repo": {
            "local_path": S.REPRO_REPO_LOCAL,
            "manual_stop_gate": "GitHub 新仓创建与推送须用户显式批准 + 密钥扫描零命中 + diff 清单；执行期间不自行推送",
        },
        "instruments_freeze": "instruments/ 目录为冻结仪器集（instruments_tree_sha256 覆盖整树含 probes/paper；instruments_manifest.json 逐文件列 4 件定义仪器，其余探针日志/证据由 tree hash 覆盖）；新增探针/产物写 runs/ 或 prereg/，不得写入 instruments/，否则须升 rev 重建 LOCK",
        "branch": S.BRANCH,
        "ledger_phase": S.LEDGER_PHASE,
        "repo_hygiene": "每次提交 author Junchuan Zhang <zjunchuan@gmail.com> + Co-Authored-By trailer；提交后 check_git_author.sh",
    }


def instruments_tree_sha(instruments_root: Path) -> str:
    items = []
    for p in sorted(Path(instruments_root).rglob("*")):
        if p.is_file() and p.name != "instruments_manifest.json":
            items.append((str(p.relative_to(instruments_root)), _sha_file(p)))
    return _sha_bytes(_canon(items))


def build_lock(*, instruments_root: Path | None = None, prereg_path: Path | None = None,
               engine_head: str | None = None) -> dict[str, Any]:
    instruments_root = Path(instruments_root or rsi_s2r1_instruments_dir())
    PR.build_instruments(instruments_root)
    prereg = PR.build_prereg(instruments_root)
    prereg_path = Path(prereg_path or (rsi_s2r1_prereg_dir() / "S2R1-PREREG.json"))
    prereg_path.parent.mkdir(parents=True, exist_ok=True)
    prereg_path.write_text(json.dumps(prereg, ensure_ascii=False, indent=1), encoding="utf-8")
    rules = build_rules(instruments_root)
    lock = {
        "schema": SCHEMA,
        "version": VERSION,
        "created_at_iso": utc_now_iso_z(),
        "engine_head": engine_head or _git_head(),
        "plan_sha256": _sha_file(S.PLAN_PATH),
        "precheck_sha256": _sha_file(rsi_s2r1_prereg_dir() / "precheck_s2r1.json") if (rsi_s2r1_prereg_dir() / "precheck_s2r1.json").is_file() else None,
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
    body = {k: v for k, v in lock.items() if k not in ("signs", "lock_sha256")}
    return _sha_bytes(_canon(body))


def verify_lock(lock_path: Path, *, check_engine: bool = True) -> list[str]:
    problems: list[str] = []
    if not lock_path.is_file():
        return [f"LOCK 不存在：{lock_path}"]
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if lock.get("schema") != SCHEMA:
        problems.append("schema mismatch")
    if lock_digest(lock) != lock.get("lock_sha256"):
        problems.append("lock_sha256 不匹配（LOCK 被改动或损坏）")
    if _sha_file(S.PLAN_PATH) != lock.get("plan_sha256"):
        problems.append("plan_sha256 不匹配（计划文档已变化）")
    prereg_path = Path(lock.get("prereg_path", ""))
    if not prereg_path.is_file() or _sha_file(prereg_path) != lock.get("prereg_sha256"):
        problems.append("prereg_sha256 不匹配")
    instruments_root = rsi_s2r1_instruments_dir()
    manifest = lock.get("instruments", {})
    for name, meta in manifest.get("files", {}).items():
        p = instruments_root / name
        if not p.is_file():
            problems.append(f"instrument missing: {name}")
        elif _sha_file(p) != meta.get("sha256"):
            problems.append(f"instrument sha mismatch: {name}")
    if instruments_tree_sha(instruments_root) != lock.get("instruments_tree_sha256"):
        problems.append("instruments_tree_sha256 不匹配")
    cur_rules_sha = _sha_bytes(_canon(build_rules(instruments_root)))
    precheck_path = Path(lock.get("rules", {}).get("cleanup", {}).get("precheck_path", ""))
    if precheck_path.is_file() and lock.get("precheck_sha256") and _sha_file(precheck_path) != lock.get("precheck_sha256"):
        problems.append("precheck_sha256 不匹配")
    if cur_rules_sha != lock.get("rules_sha256"):
        problems.append("rules_sha256 不匹配（规则被改动或依赖仪器变化）")
    if check_engine:
        head = _git_head()
        if head != lock.get("engine_head"):
            problems.append(f"engine_head mismatch: lock={lock.get('engine_head')} repo={head}")
    signs = lock.get("signs") or []
    if len(signs) < 2 or {s.get("channel") for s in signs} != {"A", "B"}:
        problems.append("LOCK 双通道签名不足（需 A/B 各一）")
    for s in signs:
        if s.get("verdict") not in ("APPROVE", "APPROVE_WITH_COMMENTS"):
            problems.append(f"channel {s.get('channel')} verdict={s.get('verdict')}")
    return problems


def append_sign(lock_path: Path, *, channel: str, signer: str, verdict: str,
                head: str, summary: str = "", findings: list | None = None) -> dict[str, Any]:
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if head != lock.get("engine_head"):
        raise SystemExit(f"SIGN_HEAD_MISMATCH sign={head} lock={lock.get('engine_head')}")
    if verdict not in ("APPROVE", "APPROVE_WITH_COMMENTS", "REJECT"):
        raise SystemExit(f"BAD_VERDICT {verdict}")
    if channel not in ("A", "B"):
        raise SystemExit("BAD_CHANNEL")
    signs = [s for s in (lock.get("signs") or []) if s.get("channel") != channel]
    entry = {"channel": channel, "signer": signer, "verdict": verdict, "head": head,
             "rules_sha256": lock["rules_sha256"], "lock_sha256": lock["lock_sha256"],
             "signed_at_iso": utc_now_iso_z(), "summary": summary,
             "findings": findings or []}
    signs.append(entry)
    signs.sort(key=lambda s: s.get("channel", ""))
    lock["signs"] = signs
    lock_path.write_text(json.dumps(lock, ensure_ascii=False, indent=1), encoding="utf-8")
    signs_path = rsi_s2r1_prereg_dir() / "signs.json"
    signs_path.write_text(json.dumps({"lock_sha256": lock["lock_sha256"], "signs": signs},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
    return entry


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", default=str(rsi_s2r1_prereg_dir() / LOCK_NAME))
    b.add_argument("--engine-head", default=None)
    v = sub.add_parser("verify")
    v.add_argument("--lock", default=str(rsi_s2r1_prereg_dir() / LOCK_NAME))
    v.add_argument("--allow-engine-drift", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "build":
        lock = build_lock(engine_head=args.engine_head)
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(lock, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({"lock": str(out), "rules_sha256": lock["rules_sha256"],
                          "lock_sha256": lock["lock_sha256"], "engine_head": lock["engine_head"]},
                         ensure_ascii=False))
        return 0
    problems = verify_lock(Path(args.lock), check_engine=not args.allow_engine_drift)
    print(json.dumps({"ok": not problems, "problems": problems}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
