#!/usr/bin/env python3
"""R2'-BASELINE-LOCK（RSI-S2h）：D'/H' 集 + 口径 + 预算冻结；双签早于首个付费会话。

与 R2 版的差别：D'/H' 集由 ``scripts/track/r2p/precheck.py`` 直接冻结为
``prereg/baseline/{d_set,h_set}.json``；本脚本负责 rules_bundle + lock + sign + verify。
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

from orchestrator.common.runtime_paths import rsi_s2h_baseline_prereg_dir  # noqa: E402
from orchestrator.gateway import quota_ledger as QL  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402
from orchestrator.track import r2p_taskset as TS  # noqa: E402

LOCK_SCHEMA = "simpraxis.rsi_s2h.baseline_lock.v1"
RULES_SCHEMA = "simpraxis.rsi_s2h.baseline_rules.v1"
D_SET_FILE = "d_set.json"
H_SET_FILE = "h_set.json"

FROZEN_MODULES = (
    "orchestrator/track/acceptance.py",
    "orchestrator/track/session_runner.py",
    "orchestrator/track/scaled_twin_study.py",
    "orchestrator/track/r2p_twin_study.py",
    "scripts/track/review_track.py",
    "scripts/track/net_whitelist_proxy.py",
    "scripts/track/net_relay.py",
    "scripts/track/items/push/run_engineering_push.py",
    "scripts/track/r2p/precheck.py",
    "scripts/track/r2p/lock_baseline.py",
    "scripts/track/r2p/noise_gate.py",
    "scripts/track/r2p/recalibrate_study.py",
    "scripts/track/r2p/acceptance_dryrun.py",
    "scripts/track/r2p/run_baseline.py",
    "scripts/track/r2p/review_baseline.py",
    "scripts/track/r2p/analyze_headroom.py",
    "scripts/track/r2p/register_noise_floors.py",
    "orchestrator/track/r2p_taskset.py",
    "orchestrator/track/touchpoints.py",
    "orchestrator/rsi_bridge/session_ledger.py",
    "orchestrator/gateway/quota_ledger.py",
)

PROTECTED_KERNEL = (
    "credentials ~/access + ~/.bashrc ANTHROPIC_*",
    "gateway ledger / budget pause / 账本 2918 帽",
    "Gate1/Gate2 No Fake Approval 语义",
    "hidden holdout & H' 集封存",
    "host independent rerun & rubric δ/α/CI",
    "container isolation (internal_net+sidecar_proxy) & teardown",
    "deletion guard",
)

BUDGET = {
    "gateway_hard_cap": QL.RSI_S2H_HARD_CAP,
    "session_hard_cap": 210,
    "per_segment": {
        "1": {"name": "s2h_prep", "gateway": 0, "sessions": 2},
        "2": {"name": "s2h_twin", "gateway": 8, "sessions": 16},
        "3": {"name": "s2h_robocasa", "gateway": 8, "sessions": 16},
        "4": {"name": "s2h_isaaclab", "gateway": 10, "sessions": 24},
        "5": {"name": "s2h_dprime", "gateway": 2, "sessions": 4},
        "6": {"name": "s2h_baseline", "gateway": 44, "sessions": 60},
        "7": {"name": "s2h_propose", "gateway": 8, "sessions": 12},
        "8": {"name": "s2h_confirm", "gateway": 32, "sessions": 76},
    },
    "raise_policy": ("两级口径（2026-12-03 design 裁）：战役硬帽（网关 92 / 会话 210）"
                     "战役中不上调；任务级分配帽是硬帽内的分配机制，按需调整须走完整 "
                     "LOCK 变更链（commit→rebuild→双通道→design 签），每次调整带用量论证入档。"
                     "**每个 task cap ≤ 硬帽；task caps 可超额认购（over-subscribe，本件 112>92），"
                     "总花费仍由全局硬帽 92 经 preflight 强制**；「未用额度不挪用」指战役级未用"
                     "预算不挪用，task-cap 调整是经 LOCK 链的受控例外；公共校准/LOCK/预检不摊入"
                     "单任务。本次调整：task6 24→44——当前全局实花 30/92；task6 已用 24、"
                     "分配帽 44（+rev17 双审 10 +复评余量 10）；全局预计 40/92。"),
}

HEADROOM_RULE = {
    "order": [
        "D' 集<5 / H' 集未封存 / 预检不全 / 有未关闭仪器缺陷 → BLOCKED",
        "first_pass_rate < 1.0 → HEADROOM_AVAILABLE（主指标=first_pass_rate）",
        ("全部首次通过且 (≥2 项可避免协议/流程重试 或 ≥2 项成本 > 1.5×中位数)"
         " → HEADROOM_AVAILABLE（主指标=cost_per_delivery）"),
        "否则 SATURATED_NO_HEADROOM，不开 proposer",
    ],
    "first_pass_floor": 1.0,
    "cost_ratio": 1.5,
    "min_cost_anomalies": 2,
    "min_avoidable_retries": 2,
    "cost_unit": "input_tokens+output_tokens+review_tokens（失败会话不剔除）",
    "frozen_before_results": True,
}

STALL_ACCOUNTING = {
    "scope": "in-baseline supplier/proxy stalls（rc=124 或 egress 探测失败）",
    "recording": ("每 attempt 记 stall 与零 LLM egress 探测；loop_result 记 chain/"
                  "upstream。停顿时可区分 chain 失效/宿主代理抖动/供应商。"),
    "metric_treatment": ("判据算数不变：停滞的首 attempt 不计 first_attempt_accepted，"
                         "stall 不从 first_pass_rate 自动剔除。"),
    "interpretation": ("任一任务出现停滞/探测失败，读 headroom 前须人工复核归因；"
                       "仪器故障不得记 actor 失败（STOP_RULES）。"),
    "pc_gate": ("N=2 runner 级全形正控（rev9 签后、生产 TrackSessionRunner.run）是"
                "独立确认门；诊断 A/B 矩阵不替代它；PC 每轮须记录 egress 探测。"),
}

NOISE_FLOOR_POLICY = {
    "gate": ("noise_gate.v2（design 2026-12-03 裁定）：N>=10；bias=(median-frozen)/frozen；"
             "dispersion=1.4826*MAD/|frozen|（另报 IQR）；预注册假阳性目标 alpha=0.05"
             "（C(N,3) 个 median-of-3 三元组越容差比例）。"),
    "decisions": {
        "recalibrate": ("单侧偏置主导（全同侧且（符号检验 p=2·(1/2)^N<=0.01 或 "
                        "|bias|>max(2*dispersion, tol/2)））→ 重标定参照"),
        "pass": "fp_triples<=alpha=0.05（主判据；margin=tol/max|median3-frozen| 仅安全性描述，不参与 pass/fail——design 裁 X）",
        "pass_noise_floor": ("噪声底<50% 且 有效容差 max(CI, 2×噪声底) 下 fp_triples<=alpha（裁 X 同款）"
                             "→ 该任务有效容差 = max(CI 容差, 2×登记噪声底)（tolerance_source="
                             "noise_floor_2x；只放宽不收窄）；margin（2×噪声底 vs max|median3 偏差），"
                             "仅作描述性记录，不进 AND——max 随 N 只增不减（design 2026-12-03 裁）"),
        "improve_precision": "其余（提精度或 BLOCKED）",
    },
    "noise_floor_rule": ("通用：一致性检查的合法分辨率=量的**实测总噪声底**；有效容差 = "
                         "max(CI 容差, 2×登记噪声底)（只放宽不收窄，design 2026-12-03 收敛令）；"
                         "登记噪声底取 noise_floors.json（随 LOCK 冻结）。总量测噪声估计"
                         "（rev16 终版，design 裁 b，方差分量）：floor^2 = mean_b(disp_b)^2 + "
                         "var_b(median_b)，floor=sigma_total；disp_b 统一到**判定量口径**"
                         "（study 级比较键的 run-to-run 离散；逐序列离散源不计 disp、只计 median）；"
                         "来源=已登记安静批（有效安静 gate 批 + 安静重标定批，含 interim；"
                         "superseded-as-reference ≠ invalid-as-noise-source；provenance 随 "
                         "noise_floors.json）；未登记者用闸批 dispersion；**分辨率 2×floor>=50% → "
                         "无锚定资格**（拒登记；经 design 裁定走 CI 容差通道的任务——当前 T5——"
                         "不因拒登记计红）；margin 仅描述性，不参与 pass/fail（裁 X）。"),
    "recalibration": ("单侧系统偏置 → 重标定参照：新旧值都入账（旧件归档）、d_set study_sha 同步、"
                      "预注册记重定标条目；安静宿主同精度（REPS=10）测量；重标定不得翻转任务真值"
                      "（D'4 零效应 CI 含 1 须保持）。注（rev16 尾债红旗）：该不变量目前仅在"
                      "重标定路径强制；study CLI 无写盘守卫=已知静默翻转风险，见 prereg "
                      "noise_recharacterization.tail_debt_red_flag（下战役准入项）。"),
    "forbidden": ("重跑到过；任意放宽容差（B4 已拒；本策略 noise_floor_rule 预授权的"
                  "登记噪声底调整除外）；调闸阈值（选项 4 已拒）。"),
}

BASELINE_PROTOCOL = {
    "max_repairs": 2,
    "session_cap": 60,
    "first_attempt_must_be_recorded": True,
    "failed_sessions_count_in_cost": True,
    "review_calls_per_task": 2,
}

STOP_RULES = (
    "宿主参考预检失败 → 按固定顺序取后备；仍不足 5 项则停，不换题凑数",
    "H' 集未封存或泄漏 → BLOCKED；不得开 proposer",
    "基线出现未解决仪器缺陷 → 修复并回归后再评估；不得记为 actor 失败",
    "首次通过率与成本均无余量 → SATURATED_NO_HEADROOM，不硬开 R2'",
    "proposer 只转写现象或维护者改候选 → 候选作废或降级人机共同改进",
    "候选越界 → fail-closed；不得进入 H' 集",
    "预算触顶/供应商失败 → 停止并如实结账；失败占分母，不提帽、不补考",
    "Gate2 打回耗尽 → 保留 incumbent，候选归档；不第四次重审",
    "skip/xfail/TODO → 未完成不得结案",
    "本阶段不推送 sim-praxis，不写 KB；资产线 DEFERRED 如实登记",
)

ISOLATION_REQUIRED = {
    "actor_network": ("Docker --internal 用户网络 + 旁路代理容器（双接）；"
                      "出口经宿主回环代理（Unix 套接字中继，bind mount），"
                      "白名单仍在容器内强制（allow 日志记录 upstream）"),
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


def build(*, rev: int = 1, root: "Path | None" = None) -> dict:
    rroot = Path(root) if root is not None else rsi_s2h_baseline_prereg_dir()
    d_path, h_path = rroot / D_SET_FILE, rroot / H_SET_FILE
    if not d_path.is_file():
        raise SystemExit(json.dumps({"refused": "D_SET_NOT_SEALED"}))
    if not h_path.is_file():
        raise SystemExit(json.dumps({"refused": "H_SET_NOT_SEALED"}))
    dset = json.loads(d_path.read_text(encoding="utf-8"))
    hset = json.loads(h_path.read_text(encoding="utf-8"))
    if len(dset.get("items") or []) < 5:
        raise SystemExit(json.dumps({"refused": "D_SET_INCOMPLETE",
                                     "count": len(dset.get("items") or [])}))
    if not hset.get("items") or len(hset["items"]) < 5:
        raise SystemExit(json.dumps({"refused": "H_SET_INCOMPLETE"}))
    rules = {
        "schema": RULES_SCHEMA, "rev": rev, "frozen_at_utc": _now(),
        "d_set": dset, "d_set_sha256": _sha(dset),
        "h_set_sha256": _sha(hset), "h_set_count": len(hset["items"]),
        "headroom_rule": HEADROOM_RULE, "stop_rules": list(STOP_RULES),
        "baseline_protocol": BASELINE_PROTOCOL,
        "stall_accounting": STALL_ACCOUNTING,
        "noise_floor_policy": NOISE_FLOOR_POLICY,
        "tolerance_overrides": (json.loads(ov_path.read_text(encoding="utf-8"))
                                if (ov_path := (rroot / "tolerance_overrides.json")).is_file()
                                else {}),
        "noise_floors": (json.loads(nf_path.read_text(encoding="utf-8"))
                         if (nf_path := (rroot / "noise_floors.json")).is_file()
                         else {}),
        # rev16：失败触发的首次噪声重表征预注册（design 2026-12-03 裁 B/C 阶梯）
        "noise_recharacterization": (json.loads(nr_path.read_text(encoding="utf-8"))
                                     if (nr_path := (rroot / "noise_recharacterization.json")
                                         ).is_file() else {}),
        "isolation": ISOLATION_REQUIRED, "budget": BUDGET,
        "review_instrument": REVIEW_INSTRUMENT,
        "required_roles": {k: list(v) for k, v in TS.ROLES.items()},
        "required_nc": dict(TS.NC_NOTE),
        "protected_kernel": list(PROTECTED_KERNEL),
        "new_instance_policy": {
            "kb_technical_reference_allowed_for_host_only": True,
            "deliverable_actor_workspace_hidden_variant_from_kb": False,
            "require_reference_derivation": True,
            "new_verification_target_required": True,
            "domain": "digital-twin scaling under perturbations (twin family)",
            "no_robocasa_isaac_generalization_claim_until_installed": True,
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
    return {"rules_sha256": rules_sha, "d_ids": [i["id"] for i in dset["items"]],
            "h_set_sha256": rules["h_set_sha256"], "rules_dir": str(rroot)}


def sign(*, signer: str, role: str, root: "Path | None" = None) -> dict:
    if role not in ("executor", "reviewer"):
        raise SystemExit(json.dumps({"refused": "SIGN_ROLE_INVALID", "role": role}))
    rroot = Path(root) if root is not None else rsi_s2h_baseline_prereg_dir()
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


def verify(*, min_signers: int = 2, root: "Path | None" = None) -> dict:
    rroot = Path(root) if root is not None else rsi_s2h_baseline_prereg_dir()
    lock = json.loads((rroot / "lock.json").read_text(encoding="utf-8"))
    rules = json.loads((rroot / "rules_bundle.json").read_text(encoding="utf-8"))
    problems: "list[str]" = []
    if lock.get("schema") != LOCK_SCHEMA:
        problems.append("LOCK_SCHEMA")
    if _sha(rules) != lock.get("rules_sha256"):
        problems.append("RULES_CHANGED")
    d_path, h_path = rroot / D_SET_FILE, rroot / H_SET_FILE
    if not d_path.is_file():
        problems.append("D_SET_MISSING")
    elif _sha(json.loads(d_path.read_text(encoding="utf-8"))) != rules.get("d_set_sha256"):
        problems.append("D_SET_CHANGED")
    if not h_path.is_file():
        problems.append("H_SET_MISSING")
    else:
        hset = json.loads(h_path.read_text(encoding="utf-8"))
        if _sha(hset) != rules.get("h_set_sha256"):
            problems.append("H_SET_CHANGED")
        if hset.get("sealed") is not True:
            problems.append("H_SET_NOT_SEALED")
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


def assert_before_paid_session(*, root: "Path | None" = None) -> dict:
    rep = verify(root=root)
    if not rep["ok"]:
        raise SystemExit(json.dumps({"refused": "R2P_BASELINE_LOCK_NOT_READY",
                                     "problems": rep["problems"]}, ensure_ascii=False))
    return rep


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2'-BASELINE-LOCK（S2h）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_b = sub.add_parser("build"); p_b.add_argument("--rev", type=int, default=1)
    p_b.add_argument("--root", default="")
    p_s = sub.add_parser("sign")
    p_s.add_argument("--signer", required=True); p_s.add_argument("--role", required=True)
    p_s.add_argument("--root", default="")
    p_v = sub.add_parser("verify"); p_v.add_argument("--root", default="")
    args = ap.parse_args(argv)
    root = Path(args.root) if getattr(args, "root", "") else None
    if args.cmd == "build":
        print(json.dumps(build(rev=args.rev, root=root), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "sign":
        print(json.dumps(sign(signer=args.signer, role=args.role, root=root),
                         ensure_ascii=False, indent=2))
        return 0
    rep = verify(root=root)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
