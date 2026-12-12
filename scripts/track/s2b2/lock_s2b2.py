#!/usr/bin/env python3
"""S2-B2 阶段 3：R2-B2-BASELINE-LOCK（双签、冻结 D 集/隐藏变体/规格）。

build: 收集 d_set.json / hidden_variants.json / 验证面与效率冻结 / 升级目标条 / 引擎 SHA → lock.json（含 sha）。
verify: 逐件 sha 对账 + 引擎 SHA 为当前 HEAD 或其后代 + 预检 ok。ready_for_paid 在 design 签后置。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b2_baseline_prereg_dir, rsi_s2b2_stage_evidence_dir)
from scripts.track.s2b2 import question_specs as QS  # noqa: E402
from scripts.track.s2b2 import upgrade_specs as UG  # noqa: E402

SCHEMA = "simpraxis.rsi_s2b2.lock.v1"


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _git(*a) -> str:
    return subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True).stdout.strip()


def _rules_bundle() -> dict:
    # F1：目标条**含 op/threshold/unit** 冻结（只存 key 名会被改阈值绕过 verify）；
    # F4：verification_freeze 去掉 hidden_variant（答案键不入可读 lock；带值仅封存件+sha）。
    vf = {q: {k: v for k, v in d.items() if k != "hidden_variant"}
          for q, d in QS.verification_freeze().items()}

    def _crit(cs):
        return [{"key": c.key, "op": c.op, "threshold": c.threshold, "unit": c.unit}
                for c in cs]
    ug = {q: {"criteria": _crit(s.criteria), "robustness": _crit(s.robustness_criteria)}
          for q, s in UG.UPGRADE_SPECS.items()}
    return {"verification_freeze": vf, "efficiency_freeze": QS.efficiency_freeze(),
            "upgrade_goals": ug, "q11_rubric": UG.Q11_RUBRIC}


def build(*, ready_for_paid: bool = False) -> dict:
    bd = rsi_s2b2_baseline_prereg_dir()
    dset = bd / "d_set.json"
    hv = bd / "hidden_variants.json"
    rules = _rules_bundle()
    rules_b = json.dumps(rules, ensure_ascii=False, sort_keys=True).encode()
    doc = {
        "schema": SCHEMA, "created_at_iso": utc_now_iso_z(),
        "engine_sha": _git("rev-parse", "HEAD"),
        "d_set_sha256": _sha_bytes(dset.read_bytes()) if dset.is_file() else "MISSING",
        "hidden_variants_sha256": _sha_bytes(hv.read_bytes()) if hv.is_file() else "MISSING",
        "rules_bundle_sha256": _sha_bytes(rules_b),
        "rules_bundle": rules,
        "dual_trial": True, "n": 6,
        "baseline_judge": "goal_achieved(mode=baseline)+_host_recomputed",
        "kb_sign_gate": "baseline 前须用户签收 KB 双链包（硬前提）",
        "ready_for_paid": bool(ready_for_paid),
    }
    doc["sha256"] = _sha_bytes(json.dumps(doc, ensure_ascii=False, sort_keys=True).encode())
    return doc


def verify(lock_path: Path | None = None) -> "list[str]":
    lock_path = lock_path or (rsi_s2b2_baseline_prereg_dir() / "lock.json")
    if not lock_path.is_file():
        return [f"缺 {lock_path}"]
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    p = []
    bd = rsi_s2b2_baseline_prereg_dir()
    for name, key in (("d_set.json", "d_set_sha256"), ("hidden_variants.json", "hidden_variants_sha256")):
        f = bd / name
        if not f.is_file():
            p.append(f"缺 {name}"); continue
        if _sha_bytes(f.read_bytes()) != lock.get(key):
            p.append(f"{name} sha 与 lock 不符（漂移）")
    rules_b = json.dumps(_rules_bundle(), ensure_ascii=False, sort_keys=True).encode()
    if _sha_bytes(rules_b) != lock.get("rules_bundle_sha256"):
        p.append("rules_bundle 漂移（验证面/效率/目标条变了）")
    # 引擎 SHA 须为当前 HEAD 或其后代
    head = _git("rev-parse", "HEAD")
    anc = subprocess.run(["git", "-C", str(REPO), "merge-base", "--is-ancestor",
                          lock.get("engine_sha", "x"), head]).returncode == 0
    if not anc:
        p.append(f"engine_sha {lock.get('engine_sha','?')[:8]} 非当前 HEAD {head[:8]} 祖先")
    # 预检须 ok
    pc = rsi_s2b2_stage_evidence_dir() / "precheck.json"
    if not (pc.is_file() and json.loads(pc.read_text(encoding="utf-8")).get("ok")):
        p.append("四闸预检未 ok")
    else:
        # F9：precheck 须绑定同一 d_set sha（防 stale precheck 对别的 d_set 通过）
        pcd = json.loads(pc.read_text(encoding="utf-8"))
        if pcd.get("d_set_sha256") and pcd["d_set_sha256"] != lock.get("d_set_sha256"):
            p.append("precheck 绑定的 d_set sha 与 lock 不符（stale precheck）")
    return p


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2-B2 LOCK")
    ap.add_argument("cmd", choices=("build", "verify"))
    ap.add_argument("--ready-for-paid", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "build":
        doc = build(ready_for_paid=args.ready_for_paid)
        out = rsi_s2b2_baseline_prereg_dir() / "lock.json"
        out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            out.chmod(0o600)   # F4：lock 含 rubric 等宿主键，0600 不可世界读
        except OSError:
            pass
        print(f"wrote {out} sha256={doc['sha256'][:16]}… ready_for_paid={doc['ready_for_paid']}")
        return 0
    problems = verify()
    print(json.dumps({"ok": not problems, "problems": problems}, ensure_ascii=False))
    return 0 if not problems else 2


if __name__ == "__main__":
    raise SystemExit(main())
