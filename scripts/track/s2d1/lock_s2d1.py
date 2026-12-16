#!/usr/bin/env python3
"""RSI-S2D1 预注册 LOCK（冻结面；双通道评审后签名写 signs.json）。

冻结内容：D 集与冻结模型、三段切分与种子、EvolutionSpec、统计门参数、效应量
门槛、失败归类口径、评测器/仪器 sha、资产清单与哈希、预算、裁决记录。
verify_lock：重算 rules_sha/plan_sha/prereg_sha/instrument_sha/instruments tree
sha，并核对 engine_head 的 git blob 与盘上文件一致。"""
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
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2d1_instruments_dir, rsi_s2d1_prereg_dir, rsi_s2d1_root)

from scripts.track.s2d1 import instruments as INS  # noqa: E402
from scripts.track.s2d1 import prereg as PR  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402

SCHEMA = S.SCHEMA_LOCK
PLAN_PATH = Path(S.PLAN_PATH)
VERSION = "rev2"
REVISION_REASON = (
    "rev2（双通道 REJECT 评审修复，全部在首个付费单元前）："
    "① HIGH-1 AST 沙箱加固：numpy 仅允许精确模块 numpy/numpy.linalg，"
    "禁 fromfile/tofile/load/save*/savetxt/loadtxt/memmap/random/ctypeslib/lib/"
    "core/compat/npyio/testing/f2py 等属性，禁 numpy 别名属性赋值（防跨回合状态）、"
    "禁 str.format 逃逸、禁 from numpy import 危险名；"
    "② HIGH-2 资产哈希入 LOCK：build_lock 改读 rsi_s2d1_root()/assets_manifest.json"
    "（非 null，缺失即抛），verify_lock 对 null/缺失/不符 fail-closed；closure AC-02"
    " 重算资产树哈希、precheck 全量校验并记 assets 段；assets.verify 改为无副作用"
    "且比对键全集；"
    "③ MEDIUM 盲包脱敏：scene_start 去 split/seed_root/scene_seed/attempt，摘要去"
    "宿主路径；单测用真实结构日志；"
    "④ MEDIUM make_verdict/select_round 硬约束：eval 完整性/无 env_error/split/"
    "manifest_sha/n_units/trials 与 harness_tree_sha 绑定；E3 哨兵与 IsaacLab 非回归"
    "缺记录即失败（fail-closed）；REGRESSION 优先于 MIXED；新增 INSTRUMENT_DEFECT/"
    "INVALID_CONTAMINATED 路径；E2 分母与基线失败集/分类严格绑定；"
    "⑤ MEDIUM 阶段 1 MODEL_SIDE C<3 门槛在 prep_round 前机判拦截（stage1_gate）；"
    "⑥ MEDIUM closure 加固：AC-08 三连无继承后禁后续轮/继承轮前提校验；AC-03 每轮"
    "diff 复算；AC-04/05 重跑/重算（解析记录逐字段一致，非字节）；AC-06 缺会话账"
    "不再放行（除非 MODEL_SIDE 零轮）；AC-09 终测哨兵非回归门与误继承定义（作废回退"
    "不计误继承）；AC-10 report-only 存在与未回流；AC-11 判词一致性重算；AC-12 重算"
    "E5；AC-15 三签绑 presign 与 cold-run 日志重算；AC-16 显存<=200MiB/容器 0/零推送；"
    "⑦ MEDIUM 双试确定性自检扩到 2 个 dev 单元并改准确表述（除 trial 元数据外解析"
    "记录完全一致）；proposer 校验收紧（changed_files 覆盖实际 diff、round 匹配、"
    "凭据不出现于 transcript/工作区、隔离 INVALID 不得继承）；"
    "⑧ LOW 修复：spec 注释 C<3 漂移、--sentinel-ok 覆盖移除、finalize 只信实测复测件、"
    "record_lock_sign 默认用锁内 head、valid_lock_signs 以每通道最新签为准。")

RULES: "dict[str, Any]" = {
    "scope": ("操作域驾驭层进化：冻结 VLA（openvla-libero-spatial），进化 LIBERO 变体链的"
              "外围控制代码 H_k（五类模块 + params.json）；paired vary→evaluate→select。"
              "IsaacLab/ManiSkill/MuJoCo 作为非回归/迁移读数与哨兵，不作主端点。"),
    "model_freeze": {
        "main": {"model_id": S.LIBERO_MODEL_ID, "model_path": S.LIBERO_MODEL_PATH,
                 "unnorm_key": S.LIBERO_UNNORM_KEY},
        "isaac": {"model_id": S.ISAAC_MODEL_ID, "workspace": S.ISAAC_WORKSPACE,
                  "baseline_rate": S.ISAAC_BASELINE_RATE},
        "no_model_change": "中途换模型=硬规则 1 停；本战役不换模型。",
    },
    "splits": {
        name: {"seed": S.SPLITS[name]["seed"], "n": S.SPLITS[name]["n"],
               "visible_to_proposer": S.SPLITS[name]["visible_to_proposer"],
               "provenance": S.SPLITS[name].get("provenance", "new seed")}
        for name in S.SPLIT_ORDER
    },
    "splits_rule": ("单元 = 场景 × 初始状态变体；validation 复用 S2B1 公开 seed 20261209 "
                    "20 场景（原记录 13/20=0.65）；dev/report_only 新种子；manifest 0600；"
                    "report-only 永不回流；" + S.VALIDATION_BASELINE_NOTE),
    "randomisation": S.RANDOMISATION,
    "evaluation": {
        "thresholds": S.thresholds(),
        "max_steps": S.MAX_STEPS,
        "num_wait_steps": S.NUM_WAIT_STEPS,
        "trials_per_unit": S.TRIALS_PER_UNIT,
        "max_queries_per_episode": S.MAX_QUERIES_PER_EPISODE,
        "max_queries_per_step": S.MAX_QUERIES_PER_STEP,
        "success_rule": ("env_success ∧ displacement≥0.05 ∧ dist_target≤0.05 ∧ "
                         "max_penetration≤0.005 ∧ steps≥20 ∧ no harness_error"),
        "h0_definition": "harness_h0 透传 Controller：每步恰好一次真实 VLA 前向，动作原样执行",
        "frame_keyframes": list(S.FRAME_KEYFRAMES),
    },
    "evolution_spec": {
        "mutable_files": list(S.MUTABLE_FILES),
        "mutable_extra_prefix": S.MUTABLE_EXTRA_PREFIX,
        "limited_bytes": {
            "file": S.MAX_MUTABLE_FILE_BYTES, "params": S.MAX_PARAMS_BYTES,
            "total": S.MAX_HARNESS_TOTAL_BYTES},
        "classes": list(S.EVOLUTION_CLASSES),
        "immutable": list(S.IMMUTABLE_SURFACE),
        "interface": S.HARNESS_INTERFACE_NOTE,
        "out_of_surface_diff_rule": "越界 diff（任何非变异面文件/路径/符号链接）直接拒绝（AC-03）",
    },
    "stats_gate": {
        "endpoint": "E1",
        "definition": S.ENDPOINTS["E1"]["definition"],
        "alpha": S.ALPHA,
        "min_net_flip": S.MIN_NET_FLIP,
        "permutation_policy": S.PERMUTATION_POLICY,
        "paired_betting_reserved": S.PAIRED_BETTING_RESERVED,
        "effect_rule": "双门槛：p<0.05 且单元级净翻转 #(d>0)-#(d<0) >= 2",
        "parent_cache_rule": ("父代验证结果缓存自其自身同 harness sha/同 seed 双试评测；"
                              "AC-05 已证双试逐动作逐字节一致。"),
    },
    "e2_rule": S.E2_SIGNATURE_RULE,
    "model_side_rule": S.MODEL_SIDE_RULE,
    "endpoints": S.ENDPOINTS,
    "verdicts": list(S.VERDICTS),
    "verdict_rules": S.VERDICT_RULES,
    "blind_classification": {
        "labels": list(S.CLASS_LABELS),
        "rubric": S.CLASS_RUBRIC,
        "decision_rules": S.CLASS_DECISION_RULES,
        "object": "基线 y_parent<1 的单元（dev+validation；含 0.5 部分失败；y=1 不分类）",
        "proposer_isolation": "validation C/M 绝不进入 proposer 输入；proposer 仅见 dev C 清单",
    },
    "isaac_scope": S.ISAAC_SCOPE_RULE,
    "sentinels": {
        "chains": S.SENTINEL_CHAINS,
        "protocol": S.SENTINEL_PROTOCOL,
        "limitations": S.SENTINEL_NOTE,
    },
    "rounds": {
        "max_rounds": S.MAX_ROUNDS,
        "stop_after_consecutive_no_inherit": S.STOP_AFTER_CONSECUTIVE_NO_INHERIT,
        "proposer_protocol": ("每轮 fresh headless claude -p 会话（墙 14400s，最多 2 会话/"
                              "轮，总帽 8h，HANDOFF.md 续跑）；输出=变异面 diff + PROPOSAL.json；"
                              "越界拒；shadow gate → 验证集配对评测 → 统计门 → inherit/retain；"
                              "inherit 后哨兵复测（同基线协议/种子），跌破即该轮继承作废回退。"),
        "shadow_gate": ("固定 dev 冒烟集：全部 dev 基线失败单元（至多 5）+ 3 个固定 dev 基线"
                        "成功单元；候选须无 harness_error、动作有限、成功单元 3/3 保持成功。"),
        "proposer_visible": ["EvolutionSpec/接口", "当前父代 harness", "dev 基线证据",
                             "dev C 清单", "历史提案与继承/保留决定"],
        "proposer_forbidden": ["validation/report_only manifest 或结果", "validation C/M 分类",
                               "/mnt/artifacts/simpraxis/rsi_s2b1/**", "KB"],
    },
    "budget": S.budget(),
    "session_budget_rule": (
        "计划会话预算：阶段 0=2、阶段 1=2、阶段 2=8、阶段 3=4、储备 2；主用 18，总帽 24。"
        "SessionLedger 硬帽 14（proposer 面：8+2 储备+4 余量）；评审/盲评预算 10；"
        "网关面帽 60；task caps 之和 60。"),
    "asset_pins": {
        "libero_model_dir": S.LIBERO_MODEL_PATH,
        "libero_deps": S.LIBERO_DEPS,
        "libero_tour": S.LIBERO_TOUR,
        "libero_venv_python": S.LIBERO_VENV_PYTHON,
        "s2b1_validation_scenes_ref": INS.S2B1_VAL_SCENES,
        "s2b1_sentinel_workspaces": {k: v["workspace"] for k, v in S.SENTINEL_CHAINS.items()},
        "isaac_workspace": S.ISAAC_WORKSPACE,
        "asset_manifest_path": "rsi_s2d1 根 assets_manifest.json（$root/assets_manifest.json）",
        "hash_rule": ("LOCK 强制记录 assets_manifest sha256（缺失/不符 fail-closed）；"
                      "verify_lock 核对清单 sha；precheck 与 closure 重算资产树哈希。"),
    },
    "adjudications": {
        "2026-12-16_design_round1": [
            "资产复用认可：哨兵非裸 VLA 入 limitations；每轮 inherit 后哨兵复测；LOCK 钉资产哈希",
            "三段切分 20/20/20 认可；效应算术正确",
            "E1 口径选 B：y_u 两试均值 {0,0.5,1}；d_u；T=Σd_u；单元级符号置换精确单侧 alpha=0.05；双门槛 p<0.05 且净翻转>=2；2×2 全披露；paired-betting 保留备选不混用",
            "会话预算映射认可（18/24；独立评审 subagent；design 终签）",
            "盲分类：对象=y_parent<1（含 0.5）；validation C/M 不入 proposer；双通道盲评不含进化结果；阶段 2 前冻结",
            "帧证据关键帧模式；逐单元清理；/mnt <10G 暂停上报；每轮 80 回合约 1.3-1.8h 可行",
        ],
        "2026-12-16_design_round2": [
            "验证集复用 S2B1 seed 20261209 认可：proposer 禁含 rsi_s2b1 路径/KB/历史清单；validation 分类不入 proposer；本地双试基线为准（不锚 13/20）；limitations 披露验证集部分公开、隐藏性靠工作区围栏",
            "E2 规则（C 净>0 且 C>M）认可；MODEL_SIDE_DOMINATED 触发线改为 C<3（C=2 时 E1 需>=3 M 翻转而 E2 恒不成立；C>=3 可构造达标）",
            "IsaacLab 降级为非回归/迁移读数：E3=冻结链路非回归（阶段1本地基线 vs 阶段3复测）；兼容适配器下配对迁移只作探索披露不进 E1/E2；边界写明未纳入配对进化面",
            "MuJoCo 笔误独立核验确认（S2B1 evidence 17/20=0.85；ManiSkill 20/20=1.0）；哨兵基线以阶段 1 本地复测为准",
        ],
    },
    "plan_upstream": ("RSI_Roadmap_Recalibration_v2_2026-12-13.md §4 S2-D1；"
                      "RSI_S2E1_Plan_errata.md 命名拆分；RSI_S2B1_Plan_Complete.md。" ),
}


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return _sha_bytes(Path(path).read_bytes())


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


def _instrument_relpaths() -> "list[str]":
    rels = []
    base = REPO / "scripts" / "track" / "s2d1"
    for pat in ("*.py", "*.sh", "harness_h0/*", "libero_config/*"):
        for p in sorted(base.glob(pat)):
            if p.is_file():
                rels.append(str(p.relative_to(REPO)))
    for rel in (
        "orchestrator/track/session_runner.py",
        "orchestrator/rsi_bridge/session_ledger.py",
        "orchestrator/gateway/quota_ledger.py",
        "orchestrator/common/runtime_paths.py",
        "orchestrator/common/fsutil.py",
        "orchestrator/common/clock.py",
        "scripts/track/net_whitelist_proxy.py",
        "scripts/track/net_relay.py",
    ):
        if (REPO / rel).is_file():
            rels.append(rel)
    tests = REPO / "tests" / "milestoneS2D1"
    if tests.is_dir():
        for p in sorted(tests.glob("*.py")):
            rels.append(str(p.relative_to(REPO)))
    return sorted(set(rels))


def instrument_hashes() -> "dict[str, str]":
    out: "dict[str, str]" = {}
    for rel in _instrument_relpaths():
        p = REPO / rel
        if p.is_file():
            out[rel] = _sha_file(p)
    return out


def build_lock(*, prereg_path: Path, out_path: Path,
               instruments_root: "Path | None" = None) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    problems = PR.validate_prereg(prereg)
    if problems:
        raise ValueError("PREREG_INVALID: " + "; ".join(problems))
    iroot = Path(instruments_root) if instruments_root else rsi_s2d1_instruments_dir()
    vm = INS.verify_manifest(iroot)
    if not vm["ok"]:
        raise ValueError("INSTRUMENTS_INVALID: " + "; ".join(vm["problems"]))
    manifest_path = iroot / "instruments_manifest.json"
    assets_manifest = rsi_s2d1_root() / "assets_manifest.json"
    if not assets_manifest.is_file():
        raise ValueError("ASSETS_MANIFEST_MISSING (run scripts/track/s2d1/assets.py first)")
    lock = {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "version": VERSION,
        "revision_reason": REVISION_REASON,
        "campaign": S.CAMPAIGN_ID,
        "plan_path": str(PLAN_PATH),
        "plan_sha256": _sha_file(PLAN_PATH) if PLAN_PATH.is_file() else None,
        "engine_head": _git_head(),
        "rules": RULES,
        "rules_sha256": rules_sha256(),
        "prereg_sha256": _sha_bytes(_canonical(prereg)),
        "prereg_path": str(prereg_path),
        "model": prereg["model"],
        "splits": prereg["splits"],
        "evolution_spec": prereg["evolution_spec"],
        "stats_gate": prereg["stats_gate"],
        "e2_rule": prereg["e2_rule"],
        "model_side_rule": prereg["model_side_rule"],
        "endpoints": prereg["endpoints"],
        "verdict_rules": prereg["verdict_rules"],
        "blind_classification": prereg["blind_classification"],
        "rounds": prereg["rounds"],
        "budget": prereg["budget"],
        "instruments_manifest_sha256": _sha_file(manifest_path),
        "instruments_tree_sha256": vm["tree_sha256"],
        "assets_manifest_path": str(assets_manifest),
        "assets_manifest_sha256": _sha_file(assets_manifest),
        "instrument_sha256": instrument_hashes(),
        "frozen": True,
    }
    fsutil.ensure_private_dir(Path(out_path).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(out_path), json.dumps(lock, ensure_ascii=False, indent=2,
                                   sort_keys=True) + "\n", mode=0o600)
    lock_sha = _sha_file(Path(out_path))
    fsutil.atomic_write_text(
        Path(str(out_path) + ".sha256"), lock_sha + "\n", mode=0o600)
    return lock


def lock_sha(path: Path) -> str:
    return _sha_file(path)


def verify_lock(path: Path, *, instruments_root: "Path | None" = None
                ) -> "dict[str, Any]":
    problems: "list[str]" = []
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "problems": ["LOCK_MISSING"]}
    sidecar = Path(str(p) + ".sha256")
    if not sidecar.is_file():
        problems.append("SIDECAR_MISSING")
    elif sidecar.read_text(encoding="utf-8").strip() != lock_sha(p):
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
    plan_path = Path(lock.get("plan_path") or PLAN_PATH)
    if not plan_path.is_file():
        problems.append("PLAN_MISSING")
    elif _sha_file(plan_path) != lock.get("plan_sha256"):
        problems.append("PLAN_SHA_MISMATCH")
    engine_head = lock.get("engine_head")
    if engine_head and engine_head != "UNKNOWN":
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
    iroot = Path(instruments_root) if instruments_root else rsi_s2d1_instruments_dir()
    mp = iroot / "instruments_manifest.json"
    if not mp.is_file():
        problems.append("INSTRUMENTS_MANIFEST_MISSING")
    else:
        if _sha_file(mp) != lock.get("instruments_manifest_sha256"):
            problems.append("INSTRUMENTS_MANIFEST_SHA_MISMATCH")
        vm = INS.verify_manifest(iroot)
        if not vm["ok"]:
            problems.extend(f"INSTRUMENTS:{x}" for x in vm["problems"][:20])
        if vm.get("tree_sha256") != lock.get("instruments_tree_sha256"):
            problems.append("INSTRUMENTS_TREE_SHA_MISMATCH")
    am = Path(lock.get("assets_manifest_path")
              or (rsi_s2d1_root() / "assets_manifest.json"))
    rec_am = lock.get("assets_manifest_sha256")
    if not rec_am:
        problems.append("ASSETS_MANIFEST_UNBOUND")
    elif not am.is_file():
        problems.append("ASSETS_MANIFEST_MISSING")
    else:
        if _sha_file(am) != rec_am:
            problems.append("ASSETS_MANIFEST_SHA_MISMATCH")
        try:
            adm = json.loads(am.read_text(encoding="utf-8"))
            if adm.get("schema") != "simpraxis.rsi_s2d1.assets.v1":
                problems.append("ASSETS_MANIFEST_SCHEMA_MISMATCH")
            if adm.get("frozen_model_id") != S.LIBERO_MODEL_ID:
                problems.append("ASSETS_MANIFEST_MODEL_MISMATCH")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"ASSETS_MANIFEST_UNREADABLE:{exc}")
    try:
        prereg_path = Path(lock.get("prereg_path")
                           or (Path(p).parent / "S2D1-PREREG.json"))
        prereg = PR.load_prereg(prereg_path)
        if _sha_bytes(_canonical(prereg)) != lock.get("prereg_sha256"):
            problems.append("PREREG_SHA_MISMATCH")
        pp = PR.validate_prereg(prereg)
        if pp:
            problems.extend(f"PREREG:{x}" for x in pp)
    except Exception as exc:  # noqa: BLE001
        problems.append(f"PREREG_UNREADABLE:{exc}")
    return {"ok": not problems, "problems": problems,
            "lock_sha256": lock_sha(p),
            "rules_sha256": rules_sha256(),
            "engine_head": engine_head,
            "version": lock.get("version")}


def append_sign(path: Path, *, channel: str, signer: str, verdict: str,
                comments: "list[str] | None" = None, head: str = ""
                ) -> "dict[str, Any]":
    current = lock_sha(Path(path))
    signs_path = Path(path).parent / "signs.json"
    doc: "dict[str, Any]" = {"schema": "simpraxis.rsi_s2d1.signs.v1",
                             "lock_sha256": current, "signs": []}
    if signs_path.is_file():
        doc = json.loads(signs_path.read_text(encoding="utf-8"))
    if doc.get("lock_sha256") != current:
        doc = {"schema": "simpraxis.rsi_s2d1.signs.v1",
               "lock_sha256": current, "signs": []}
    doc.setdefault("signs", []).append({
        "channel": channel, "signer": signer, "verdict": verdict,
        "comments": list(comments or []), "head": head,
        "signed_iso": utc_now_iso_z(), "lock_sha256": current,
    })
    fsutil.atomic_write_text(
        signs_path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 预注册 LOCK")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2d1_prereg_dir()) / "S2D1-PREREG.json"))
    ap.add_argument("--out", default=str(
        Path(rsi_s2d1_prereg_dir()) / "S2D1-PREREG-LOCK.json"))
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args(argv)
    if args.verify:
        res = verify_lock(Path(args.out))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 3
    lock = build_lock(prereg_path=Path(args.prereg), out_path=Path(args.out))
    print(json.dumps({"out": args.out, "version": lock["version"],
                      "rules_sha256": lock["rules_sha256"],
                      "engine_head": lock["engine_head"],
                      "lock_sha256": lock_sha(Path(args.out))},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())


def valid_lock_signs(signs_doc: "dict[str, Any] | None", lock_sha: str,
                     engine_head: "str | None") -> "list[dict[str, Any]]":
    """每通道以最新签为准：A/B 两通道最新签均为 APPROVE*、绑 lock_sha 与 engine_head。

    同通道先 REJECT 后 APPROVE 时只有 APPROVE 生效；APPROVE 后再 REJECT 则失效。"""
    if not isinstance(signs_doc, dict):
        return []
    latest: "dict[str, dict[str, Any]]" = {}
    for s in signs_doc.get("signs") or []:
        if not isinstance(s, dict):
            continue
        if s.get("lock_sha256") != lock_sha:
            continue
        ch = s.get("channel")
        if ch not in ("A", "B"):
            continue
        latest[ch] = s
    ok = []
    for ch in ("A", "B"):
        s = latest.get(ch)
        if (s and str(s.get("verdict", "")).startswith("APPROVE")
                and s.get("head") == engine_head):
            ok.append(s)
    return ok
