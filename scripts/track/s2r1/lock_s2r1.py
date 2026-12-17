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
VERSION = "rev1"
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
            "REPRODUCED": "E1 全完成且 E2 in_scope 全达阈",
            "REPRODUCED_WITH_DEVIATIONS": "E1 全完成、E2 多数达阈且全部偏差登记解释（含 D-01）",
            "PARTIAL_REPRODUCTION": "按降级序砍模块/部分项未完成，逐项边界如实",
            "NOT_REPRODUCED": "核心模块均未达（诚实负结果）",
            "INSTRUMENT_DEFECT_OR_INVALID": "LOCK 链修复重测 / 作废重跑",
            "note": "判词一经确定不重跑不改阈值翻案；递归性副轴只登记不进判决",
        },
        "deviation_registry": {
            "path": "closeout/deviation_registry.json",
            "policy": "append-only；LOCK 冻结后规则不改；新偏差须带证据与裁决记录",
            "initial": [S.D_01,
                        "D-02：环境为 Isaac Sim 6.2.0 / Isaac Lab 3（isaaclab 28.0.0）/ Newton 1.6.1 / Warp 1.17.0（论文 5.1/Lab 2.3/Newton 1.7.0）；采用上游 6.2 profile 与 Lab 3 锁内导入序适配",
                        "D-03：真机排除（proposal 结论 1）；Table 1(a)(b) 不作为数值判分",
                        "D-04：Table 2/3/S1 论文原评测切片/基线/任务数据未公开；逐项摘录为外部锚，E2 以 in_scope_thresholds 判分",
                        "D-05：/mnt 清理三批（含 archives 27G 先流式提取文档/判件 89MB 后删数据 tar）；权重副本删前逐文件 sha256+HF repo/revision+可达性探针"]},
        "budget": {
            "session_cap": S.BUDGET["session_cap"],
            "sessions_plan": S.BUDGET["sessions_plan"],
            "usd_estimate": S.BUDGET["usd_estimate"],
            "usd_reckoning_line": S.BUDGET["usd_reckoning_line"],
            "gateway_hard_cap": S.BUDGET["gateway_hard_cap"],
            "gateway_task_caps": S.BUDGET["gateway_task_caps"],
            "disk_hard_stop_bytes": S.BUDGET["disk_hard_stop_bytes"],
            "gpu": S.BUDGET["gpu"],
        },
        "cleanup": {
            "manifest_path": "/mnt/artifacts/simpraxis/rsi_s2r1/prereg/prune_manifest.json",
            "addendum_path": "/mnt/artifacts/simpraxis/rsi_s2r1/prereg/prune_manifest_archives_addendum.json",
            "target": "free >=200GiB; protected untouched",
        },
        "new_repo": {
            "local_path": S.REPRO_REPO_LOCAL,
            "manual_stop_gate": "GitHub 新仓创建与推送须用户显式批准 + 密钥扫描零命中 + diff 清单；执行期间不自行推送",
        },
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
