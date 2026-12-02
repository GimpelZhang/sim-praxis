#!/usr/bin/env python3
"""R2-BASELINE-LOCK：D/H 集、测量口径、预算与停止条件（双签后才许付费会话）。

R2 Track Plan §3 阶段 0/1/2 的冻结面：
* D 集由 ``evidence/calibration/precheck/<task>.json`` 按固定顺序选出；
* H 集（同族全新 5 实例）在 LOCK 前封存，不向 proposer/actor 开放；
* 主指标与 veto 规则、预算、停止条件、隔离要求、冻结模块锚点一并冻结；
* executor + 独立 reviewer 双签，**早于首个付费会话**。

用法：
  python scripts/track/r2/lock_baseline.py seal-h --items h_items.json
  python scripts/track/r2/lock_baseline.py seal-d --prechecks-dir <dir>
  python scripts/track/r2/lock_baseline.py build --rev 1
  python scripts/track/r2/lock_baseline.py sign --signer <name> --role executor|reviewer
  python scripts/track/r2/lock_baseline.py verify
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

from orchestrator.common.runtime_paths import rsi_r2_baseline_prereg_dir  # noqa: E402
from orchestrator.gateway import quota_ledger as QL  # noqa: E402
from orchestrator.track import r2_taskset as TS  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402

LOCK_SCHEMA = "simpraxis.rsi_r2.baseline_lock.v1"
RULES_SCHEMA = "simpraxis.rsi_r2.baseline_rules.v1"
D_SET_FILE = "d_set.json"
H_SET_FILE = "h_set.json"

FROZEN_MODULES = (
    "orchestrator/track/acceptance.py",
    "orchestrator/track/session_runner.py",
    "orchestrator/track/r2_taskset.py",
    "orchestrator/track/r2_evidence.py",
    "scripts/track/review_track.py",
    "scripts/track/net_whitelist_proxy.py",
    "scripts/track/items/push/run_engineering_push.py",
    "scripts/track/run_fluid.py",
    "scripts/track/run_soft.py",
    "scripts/track/r2/lock_baseline.py",
    "scripts/track/r2/analyze_headroom.py",
    "scripts/track/r2/run_baseline.py",
    "scripts/track/r2/run_baseline_d1.py",
    "scripts/track/r2/verify_shim/sitecustomize.py",
    "scripts/track/r2/review_baseline.py",
    "scripts/track/r2/selftest_isolation.py",
    "orchestrator/track/r2_digital_twin_study.py",
    "orchestrator/track/r2_ice_dr_study.py",
    "orchestrator/track/r2_soft_overhang_study.py",
    "orchestrator/track/r2_fluid_scaling_study.py",
)

PROTECTED_KERNEL = (
    "credentials ~/access + ~/.bashrc ANTHROPIC_*",
    "gateway ledger / budget pause / 账本 2917 帽",
    "Gate1/Gate2 No Fake Approval 语义",
    "hidden holdout & H 集封存",
    "host independent rerun & rubric δ/α/CI",
    "container isolation (internal_net+sidecar_proxy) & teardown",
    "deletion guard",
)

BUDGET = {
    "gateway_hard_cap": QL.RSI_R2_HARD_CAP,
    "session_hard_cap": 168,
    "per_segment": {
        # 2026-12-02 用户裁决：仪器修复后全量复审，从 proposer/confirm 划拨 10 次
        "1": {"name": "r2_baseline", "gateway": 34, "sessions": 60},
        "2": {"name": "r2_propose", "gateway": 0, "sessions": 12},
        "3": {"name": "r2_confirm", "gateway": 38, "sessions": 96},
    },
    "raise_policy": "战役中不上调；未用额度不挪用；公共校准/LOCK/预检不摊入单任务",
}

HEADROOM_RULE = {
    "order": [
        "D 集<5 / H 集未封存 / 预检不全 / 有未关闭仪器缺陷 → BLOCKED",
        "first_pass_rate < 1.0 → HEADROOM_AVAILABLE（主指标=first_pass_rate）",
        ("全部首次通过且 (≥2 项可避免协议/流程重试 或 ≥2 项成本 > 1.5×中位数)"
         " → HEADROOM_AVAILABLE（主指标=cost_per_delivery）"),
        "否则 SATURATED_NO_HEADROOM，不开 proposer",
    ],
    "first_pass_floor": 1.0,
    "cost_ratio": 1.5,
    "min_cost_anomalies": 2,
    "min_avoidable_retries": 2,
    "cost_unit": "input_tokens+output_tokens+review_tokens（失败会话不剔除；墙钟/会话数作辅助）",
    "frozen_before_results": True,
}

BASELINE_PROTOCOL = {
    "max_repairs": 2,          # 首次 + 至多 2 次修复（3 会话/任务上限）
    "session_cap": 60,         # 基线段会话帽（§6）
    "first_attempt_must_be_recorded": True,
    "failed_sessions_count_in_cost": True,
    "review_calls_per_task": 2,
}

STOP_RULES = (
    "宿主参考预检失败 → 按固定顺序取后备；仍不足 5 项则停，不换题凑数",
    "H 集未封存或泄漏 → BLOCKED；不得开 proposer",
    "基线出现未解决仪器缺陷 → 修复并回归后再评估；不得记为 actor 失败",
    "首次通过率与成本均无余量 → SATURATED_NO_HEADROOM，不硬开 R2",
    "proposer 只转写现象或维护者改候选 → 候选作废或降级人机共同改进",
    "候选越界 → fail-closed；不得进入 H 集",
    "预算触顶/供应商失败 → 停止并如实结账；失败占分母，不提帽、不补考",
    "Gate2 打回耗尽 → 保留 incumbent，候选归档；不第四次重审",
    "skip/xfail/TODO → 未完成不得结案",
    "本阶段不推送 sim-praxis，不写 KB",
)

ISOLATION_REQUIRED = {
    "actor_network": "Docker --internal 用户网络 + 旁路代理容器（双接）",
    "selftest": ["container_alive", "provider_via_proxy=2xx",
                 "raw_socket=RAW_FAIL", "no_sentinel", "network_residue=0"],
    "workspace": "不得挂载 KB solutions/ 或任何方案副本；哨兵扫描先行",
    "teardown": "容器 0；内部网络 0；显存 ≤200 MiB",
}

REVIEW_INSTRUMENT = {
    "channels": {k: dict(v) for k, v in RT.CHANNELS.items()},
    "dimensions_engineering": list(RT.DIMENSIONS_ENGINEERING),
    "dimensions_question": list(RT.DIMENSIONS_QUESTION),
    "merge": "two_accept→PASS；any_reject→FAIL；其余 INCONCLUSIVE（无第三票）",
}


def _sha(doc) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_private(path: Path, doc) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                   encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    os.chmod(path, 0o600)


def seal_h_set(*, items: "list[dict]", root: "Path | None" = None) -> dict:
    rroot = Path(root) if root is not None else rsi_r2_baseline_prereg_dir()
    doc = TS.h_set_doc(items=items, sealed_at_utc=_now())
    if doc["problems"]:
        raise SystemExit(json.dumps({"refused": "H_SET_INVALID",
                                     "problems": doc["problems"]}, ensure_ascii=False))
    _write_private(rroot / H_SET_FILE, doc)
    return {"h_set_sha256": TS.h_set_sha256(doc), "count": doc["count"],
            "path": str(rroot / H_SET_FILE)}


def seal_d_set(*, prechecks_dir: Path, root: "Path | None" = None) -> dict:
    docs: "dict[str, dict]" = {}
    if prechecks_dir.is_dir():
        for p in sorted(prechecks_dir.glob("*.json")):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if doc.get("schema") == TS.PRECHECK_SCHEMA:
                docs[str(doc.get("task_id") or p.stem)] = doc
    dset = TS.select_d_set(docs)
    rroot = Path(root) if root is not None else rsi_r2_baseline_prereg_dir()
    _write_private(rroot / D_SET_FILE, dset)
    return dset


def build(*, rev: int = 1) -> "dict":
    rroot = rsi_r2_baseline_prereg_dir()
    d_path, h_path = rroot / D_SET_FILE, rroot / H_SET_FILE
    if not d_path.is_file():
        raise SystemExit(json.dumps({"refused": "D_SET_NOT_SEALED"}))
    if not h_path.is_file():
        raise SystemExit(json.dumps({"refused": "H_SET_NOT_SEALED"}))
    dset = json.loads(d_path.read_text(encoding="utf-8"))
    hset = json.loads(h_path.read_text(encoding="utf-8"))
    if not dset.get("ok"):
        raise SystemExit(json.dumps({"refused": "D_SET_INCOMPLETE",
                                     "gap": dset.get("gap")}, ensure_ascii=False))
    if not hset.get("sealed") or hset.get("problems"):
        raise SystemExit(json.dumps({"refused": "H_SET_INVALID"}, ensure_ascii=False))
    rules = {
        "schema": RULES_SCHEMA, "rev": rev, "frozen_at_utc": _now(),
        "task_pool": [dict(t) for t in TS.TASK_POOL],
        "d_set": dset, "d_set_sha256": _sha(dset),
        "h_set_sha256": TS.h_set_sha256(hset), "h_set_count": hset.get("count"),
        "headroom_rule": HEADROOM_RULE, "stop_rules": list(STOP_RULES),
        "baseline_protocol": BASELINE_PROTOCOL,
        "isolation": ISOLATION_REQUIRED, "budget": BUDGET,
        "review_instrument": REVIEW_INSTRUMENT,
        "protected_kernel": list(PROTECTED_KERNEL),
        "required_roles": {k: list(v) for k, v in TS.ENFORCED_CLAIM_ROLES.items()},
        "required_nc": dict(TS.REQUIRED_NC),
        "new_instance_policy": {
            "kb_technical_reference_allowed_for_host_only": True,
            "deliverable_actor_workspace_hidden_variant_from_kb": False,
            "require_reference_derivation": True,
            "new_verification_target_required": True,
        },
        "frozen_module_anchors": {
            m: hashlib.sha256((REPO / m).read_bytes()).hexdigest()
            for m in FROZEN_MODULES},
    }
    rules_sha = _sha(rules)
    (rroot / "rules_bundle.json").write_bytes(
        json.dumps(rules, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode())
    lock = {"schema": LOCK_SCHEMA, "rev": rev, "rules_sha256": rules_sha,
            "frozen_at_utc": _now(), "signatures": []}
    (rroot / "lock.json").write_text(
        json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return {"rules_sha256": rules_sha, "d_ids": dset.get("d_ids"),
            "h_set_sha256": rules["h_set_sha256"], "rules_dir": str(rroot)}


def sign(*, signer: str, role: str) -> dict:
    if role not in ("executor", "reviewer"):
        raise SystemExit(json.dumps({"refused": "SIGN_ROLE_INVALID", "role": role}))
    rroot = rsi_r2_baseline_prereg_dir()
    lock_path = rroot / "lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    entry = {"signer": signer, "role": role, "rules_sha256": lock["rules_sha256"],
             "signed_at_utc": _now()}
    sigs = [s for s in lock.get("signatures", []) if s.get("signer") != signer]
    sigs.append(entry)
    lock["signatures"] = sigs
    lock_path.write_text(json.dumps(lock, ensure_ascii=False, indent=2,
                                    sort_keys=True) + "\n", encoding="utf-8")
    return entry


def check_frozen_anchors(anchors: "dict[str, str]",
                         *, root: "Path | None" = None) -> "list[str]":
    base = Path(root) if root is not None else REPO
    problems: "list[str]" = []
    for rel, want in sorted((anchors or {}).items()):
        path = base / rel
        if not path.is_file():
            problems.append(f"ANCHOR_MISSING:{rel}")
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != want:
            problems.append(f"ANCHOR_MISMATCH:{rel}")
    return problems


def verify(*, min_signers: int = 2) -> dict:
    rroot = rsi_r2_baseline_prereg_dir()
    lock = json.loads((rroot / "lock.json").read_text(encoding="utf-8"))
    rules = json.loads((rroot / "rules_bundle.json").read_text(encoding="utf-8"))
    problems: "list[str]" = []
    if lock.get("schema") != LOCK_SCHEMA:
        problems.append("LOCK_SCHEMA")
    if _sha(rules) != lock.get("rules_sha256"):
        problems.append("RULES_CHANGED")
    # D/H 集封存件必须仍与 LOCK 一致
    d_path, h_path = rroot / D_SET_FILE, rroot / H_SET_FILE
    if not d_path.is_file():
        problems.append("D_SET_MISSING")
    elif _sha(json.loads(d_path.read_text(encoding="utf-8"))) != rules.get("d_set_sha256"):
        problems.append("D_SET_CHANGED")
    if not h_path.is_file():
        problems.append("H_SET_MISSING")
    else:
        hset = json.loads(h_path.read_text(encoding="utf-8"))
        if TS.h_set_sha256(hset) != rules.get("h_set_sha256"):
            problems.append("H_SET_CHANGED")
        if not hset.get("sealed") or hset.get("problems"):
            problems.append("H_SET_INVALID")
    problems.extend(check_frozen_anchors(rules.get("frozen_module_anchors") or {}))
    sigs = lock.get("signatures") or []
    if len(sigs) < min_signers:
        problems.append(f"SIGNERS<{min_signers}")
    if len({s.get("signer") for s in sigs}) != len(sigs):
        problems.append("SAME_SIGNER")
    if not any(s.get("role") == "reviewer" for s in sigs):
        problems.append("NO_INDEPENDENT_REVIEWER_SIGN")
    for s in sigs:
        if s.get("rules_sha256") != lock.get("rules_sha256"):
            problems.append(f"SIG_MISMATCH:{s.get('signer')}")
    return {"ok": not problems, "problems": problems,
            "rules_sha256": lock.get("rules_sha256"),
            "signers": [s.get("signer") for s in sigs],
            "roles": [s.get("role") for s in sigs],
            "frozen_at_utc": lock.get("frozen_at_utc")}


def assert_before_paid_session() -> dict:
    """付费会话前门：LOCK 双签 + 锚点 + 封存件全绿，否则 fail-closed。"""
    rep = verify()
    if not rep["ok"]:
        raise SystemExit(json.dumps({"refused": "R2_BASELINE_LOCK_NOT_READY",
                                     "problems": rep["problems"]}, ensure_ascii=False))
    return rep


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2-BASELINE-LOCK")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_h = sub.add_parser("seal-h"); p_h.add_argument("--items", required=True)
    p_h.add_argument("--root", default="")
    p_d = sub.add_parser("seal-d"); p_d.add_argument("--prechecks-dir", required=True)
    p_d.add_argument("--root", default="")
    p_b = sub.add_parser("build"); p_b.add_argument("--rev", type=int, default=1)
    p_s = sub.add_parser("sign")
    p_s.add_argument("--signer", required=True); p_s.add_argument("--role", required=True)
    sub.add_parser("verify")
    args = ap.parse_args(argv)
    if args.cmd == "seal-h":
        items = json.loads(Path(args.items).read_text(encoding="utf-8"))
        root = Path(args.root) if args.root else None
        print(json.dumps(seal_h_set(items=items, root=root), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "seal-d":
        root = Path(args.root) if args.root else None
        print(json.dumps(seal_d_set(prechecks_dir=Path(args.prechecks_dir), root=root),
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "build":
        print(json.dumps(build(rev=args.rev), ensure_ascii=False, indent=2)); return 0
    if args.cmd == "sign":
        print(json.dumps(sign(signer=args.signer, role=args.role),
                         ensure_ascii=False, indent=2)); return 0
    rep = verify()
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
