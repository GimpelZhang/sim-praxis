#!/usr/bin/env python3
"""S2i R2''-BASELINE-LOCK（预注册 + 冻结锚点 + 双签；计划 §3.2 / AC-02/AC-08）。

产出（落 ``$DATA_ROOT/rsi_s2i/prereg/baseline/``）：
- ``d_set.json``：D'' 集（可见；任务规格 + 参数 + 合同）
- ``h_set.json``（0600 封存）：每项变体参数 + 参照期望 metric（隐藏真值面）
- ``rules_bundle.json``：规则束（冻结模块 sha 锚点 / d_set+h_set sha / 隔离两域口径 /
  停止规则 / headroom 规则 / 准入四项锚点 / 预算）
- ``lock.json``：``rules_sha256`` + 签名（executor 自签；reviewer 待 design）

准入四项（AC-02）落冻结面：s2i_admission.py 的 sha 入 frozen_module_anchors；batch_id
修根、blocked 余量、写盘守卫、生成器 sha 钉在 rules_bundle 的 admission_controls 段显式声明。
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

from orchestrator.common.runtime_paths import rsi_s2i_baseline_prereg_dir  # noqa: E402
from scripts.track.s2i import dset  # noqa: E402
from scripts.track.s2i.items import ref_physics as R  # noqa: E402

SCHEMA_RULES = "simpraxis.rsi_s2i.baseline_rules.v1"
SCHEMA_LOCK = "simpraxis.rsi_s2i.baseline_lock.v1"

#: 冻结模块（相对仓库根；sha256 入证据）。仪器 + 隔离 + 准入 + 共享引擎 + 付费执行器
#: + 判据函数（reviewer 两通道 2026-12-03 指出 rev1 漏了执行器/判据函数，rev2 补入）。
FROZEN_MODULES = (
    "scripts/track/s2i/items/ref_physics.py",
    "scripts/track/s2i/dset.py",
    "scripts/track/s2i/precheck.py",
    "scripts/track/s2i/harness.py",
    "scripts/track/s2i/eng_net.py",
    "scripts/track/s2i/egress_filter_proxy.py",
    "scripts/track/s2i/run_live.py",
    "scripts/track/s2i/lock_s2i.py",
    "orchestrator/track/s2i_admission.py",
    "orchestrator/track/r2_evidence.py",
    "orchestrator/track/engineering_loop.py",
    "orchestrator/track/session_runner.py",
    "orchestrator/track/acceptance.py",
    "orchestrator/track/touchpoints.py",
)

#: 四闸预检件（须 hash 绑进 rules_bundle 并在 verify 复算；两通道 rev1 指出未绑）。
GATE_ARTIFACTS = (
    "evidence/dprime/precheck.json",
    "evidence/dprime/accept_dryrun.json",
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _sha_file(p: Path) -> str:
    return _sha_bytes(p.read_bytes())


def _canon(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _frozen_anchors() -> dict:
    out = {}
    for rel in FROZEN_MODULES:
        p = REPO / rel
        out[rel] = _sha_file(p)
    return out


def _expected(task: dict, params: dict) -> float:
    fn = R.KINDS[task["kind"]]
    res = fn(mass=params.get("mass", 0.05), g=params.get("gravity", 9.81),
             k=params.get("k", 50.0), length=params.get("length", 0.5),
             angle_deg=params.get("angle_deg", 20.0), vx=params.get("vx", 3.0),
             vz=params.get("vz", 4.0), kc_solref=params.get("kc_solref", 0.02),
             c=params.get("c", 0.05))
    return round(float(res[task["metric"]]), 6)


def _data_path(rel: str) -> Path:
    from orchestrator.common.runtime_paths import rsi_s2i_root
    return rsi_s2i_root() / rel


def _gate_artifact_shas() -> dict:
    out = {}
    for rel in GATE_ARTIFACTS:
        p = _data_path(rel)
        if p.is_file():
            out[rel] = _sha_file(p)
    return out


def build(rev: int = 1) -> dict:
    from orchestrator.track import s2i_admission as ADM
    base = rsi_s2i_baseline_prereg_dir()
    gen = REPO / "scripts/track/s2i/items/ref_physics.py"
    # d_set（可见）
    d_doc = {"schema": "simpraxis.rsi_s2i.d_set.v1",
             "tasks": [{k: v for k, v in t.items()} for t in dset.DSET]}
    d_path = base / "d_set.json"
    d_path.write_text(json.dumps(d_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    # h_set（封存 0600）：变体参数 + 期望 metric（stamp 生成器 + 写盘守卫锚定判据）
    h_doc = {"schema": "simpraxis.rsi_s2i.h_set.v1", "tasks": {}}
    for t in dset.DSET:
        h_doc["tasks"][t["id"]] = {
            "variant_params": dict(t["variant_params"]),
            "expected_official": _expected(t, t["official_params"]),
            "expected_variant": _expected(t, t["variant_params"]),
        }
    # 准入项②：参照件 stamp（生成器 sha + 参数 sha）
    h_doc = ADM.stamp_reference(h_doc, generator_path=gen,
                                params={"frozen_sha_of": "ref_physics.py",
                                        "tasks": dset.DSET_IDS})
    h_path = base / "h_set.json"
    # 准入项①（H2）：判据写盘守卫——anchored_keys=["tasks"]，翻转即拒。
    ADM.write_criteria_guarded(h_path, h_doc,
                               anchor_path=base / ".criteria_anchor.json",
                               anchored_keys=["tasks"])
    os.chmod(h_path, 0o600)
    d_set_sha = _sha_file(d_path)
    h_set_sha = _sha_file(h_path)
    # rules_bundle
    rules = {
        "schema": SCHEMA_RULES, "rev": rev, "frozen_at_utc": _now(),
        "d_set_sha256": d_set_sha, "h_set_sha256": h_set_sha, "h_set_count": len(dset.DSET),
        "frozen_module_anchors": _frozen_anchors(),
        "gate_artifacts_sha256": _gate_artifact_shas(),
        "budget": {"hard_cap_gateway": 100, "session_cap": 260,
                   "task_caps": {1: 4, 2: 8, 3: 4, 4: 48, 5: 0, 6: 12, 7: 40}},
        "isolation": {
            "domain": "engineering_mujoco",
            "network": "internal(simpraxis-s2i-eng)+egress_filter_proxy(allow-public/deny-private)",
            "note": ("工程域=网络可用(外网)+宿主本机服务封锁(私网/环回/元数据 403)+逐会话外联审计；"
                     "问答域=内核级白名单隔离。两域口径差异如实声明，判词 scope 据此窄化。"),
        },
        "admission_controls": {
            "study_write_guard": ("s2i_admission.write_criteria_guarded——已挂 lock_s2i.build "
                                  "写 h_set（anchored_keys=['tasks']，翻转即拒）+ run_live 写 loop_result"),
            "reference_generator_sha": ("s2i_admission.stamp_reference/verify_reference_stamp——已挂 "
                                        "lock_s2i.build 给 h_set 盖生成器 sha + run_live 读验"),
            "batch_id_rootfix": ("s2i_admission.make_batch_id——已挂 run_live 每任务 batch 标签"
                                 "构造处断言 [A-Za-z0-9_-]"),
            "blocked_margin": ("s2i_admission.plan_blocked_margin——已挂 run_live 批次预算规划"
                               "（13 行/轮预留）"),
        },
        "stop_rules": [
            "供应商连 3 停滞 → BLOCKED_SUPPLIER",
            "≥2 任务因供应商停滞 → 停基线",
            "单任务修复帽 2",
            "判据零漂移（d_set/h_set/容差 LOCK 后冻结不动）",
            "重跑纪律：读数一经双审判过不重跑取优",
            "硬停：LOCK 终签后最后一次全量预检红项 → BLOCKED_INSTRUMENT 报用户",
        ],
        "headroom_rule": {
            "order": ["D''<5 / h_set 未封存 / 预检不全 / 仪器缺陷 → BLOCKED",
                      "首过率<1→HEADROOM(主指标=首过率)",
                      "全首过且(≥2可避免重试 或 ≥2成本>1.5×中位)→HEADROOM(主指标=成本)",
                      "否则 SATURATED_NO_HEADROOM"],
            "cost_unit": "input+output+review tokens（R2 系；UNKNOWN 不阻塞首过率轴）",
            "scope": "「MuJoCo 工程搭建域」——不冒充跨平台工程域",
        },
        "required_nc": {"note": "每任务隐藏变体参数重跑 actor 入口，未泛化即拒"},
    }
    r_path = base / "rules_bundle.json"
    r_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    rules_sha = _sha_bytes(_canon(rules))
    # lock（executor 自签；reviewer 待 design）
    lock = {
        "schema": SCHEMA_LOCK, "rev": rev, "frozen_at_utc": rules["frozen_at_utc"],
        "rules_sha256": rules_sha,
        "signatures": [{"role": "executor", "rules_sha256": rules_sha,
                        "signed_at_utc": _now(), "signer": "s2i-executor"}],
    }
    (base / "lock.json").write_text(
        json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    return {"rules_sha256": rules_sha, "d_set_sha256": d_set_sha,
            "h_set_sha256": h_set_sha, "base": str(base), "rev": rev}


def verify() -> dict:
    base = rsi_s2i_baseline_prereg_dir()
    problems = []
    rules = json.loads((base / "rules_bundle.json").read_text(encoding="utf-8"))
    lock = json.loads((base / "lock.json").read_text(encoding="utf-8"))
    # rules_sha 复算
    rules_sha = _sha_bytes(_canon(rules))
    if rules_sha != lock.get("rules_sha256"):
        problems.append(f"rules_sha256 不符：{rules_sha} vs {lock.get('rules_sha256')}")
    # 冻结模块锚点复算
    for rel, want in (rules.get("frozen_module_anchors") or {}).items():
        got = _sha_file(REPO / rel)
        if got != want:
            problems.append(f"冻结模块漂移：{rel} {got} != {want}")
    # d_set/h_set sha 复算
    if _sha_file(base / "d_set.json") != rules.get("d_set_sha256"):
        problems.append("d_set 漂移")
    if _sha_file(base / "h_set.json") != rules.get("h_set_sha256"):
        problems.append("h_set 漂移")
    # h_set 权限 0600
    if oct((base / "h_set.json").stat().st_mode & 0o777) != "0o600":
        problems.append("h_set 权限非 0600")
    # 准入项②：h_set 生成器 stamp 复算
    from orchestrator.track import s2i_admission as ADM
    gen = REPO / "scripts/track/s2i/items/ref_physics.py"
    try:
        ADM.verify_reference_stamp(
            json.loads((base / "h_set.json").read_text(encoding="utf-8")),
            generator_path=gen)
    except ADM.ReferenceStampError as exc:
        problems.append(f"h_set 生成器 stamp 不符：{exc}")
    # 准入项①：判据锚点与 h_set tasks 一致（防静默翻转）
    anchor = base / ".criteria_anchor.json"
    if not anchor.is_file():
        problems.append("缺判据锚点 .criteria_anchor.json（写盘守卫未挂）")
    else:
        av = (json.loads(anchor.read_text(encoding="utf-8")).get("values") or {}).get("tasks")
        hv = json.loads((base / "h_set.json").read_text(encoding="utf-8")).get("tasks")
        if av != hv:
            problems.append("判据锚点与 h_set tasks 不一致（真值翻转）")
    # 四闸预检件 hash 绑定复算
    for rel, want in (rules.get("gate_artifacts_sha256") or {}).items():
        p = _data_path(rel)
        if not p.is_file():
            problems.append(f"闸件缺失：{rel}")
        elif _sha_file(p) != want:
            problems.append(f"闸件漂移：{rel}")
    # 签名：至少 executor + 绑定 rules_sha
    roles = {s.get("role") for s in lock.get("signatures") or []}
    if "executor" not in roles:
        problems.append("缺 executor 签")
    if not any(s.get("rules_sha256") == rules_sha for s in lock.get("signatures") or []):
        problems.append("无签名绑定当前 rules_sha256")
    reviewer_signed = "reviewer" in roles
    return {"problems": problems, "rules_sha256": rules_sha,
            "reviewer_signed": reviewer_signed,
            "signers": sorted(roles),
            "ready_for_paid": bool(not problems and reviewer_signed)}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2i R2''-BASELINE-LOCK")
    ap.add_argument("cmd", choices=("build", "verify"))
    ap.add_argument("--rev", type=int, default=1)
    args = ap.parse_args(argv)
    if args.cmd == "build":
        print(json.dumps(build(rev=args.rev), ensure_ascii=False))
        return 0
    res = verify()
    print(json.dumps(res, ensure_ascii=False))
    return 0 if not res["problems"] else 2


if __name__ == "__main__":
    sys.exit(main())
