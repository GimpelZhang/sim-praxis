"""S2d R2：预测签名试验前锁定（时间戳派生锁）。

在**任何确认集会话开始之前**锁定候选预测签名：读 r2/candidate/candidate_validated.json，
写 r2/prediction_lock.json（frozen_at_utc + diff_sha256 + 预测签名 + sha256）。
若 confirm/trial 下已有任何真实 trial 目录（说明会话已开始），拒绝锁定（fail-closed）。

用法：python scripts/s2d/lock_prediction.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.fsutil import ensure_private_dir
from orchestrator.common.runtime_paths import rsi_s2d_evidence_root


def _sha(doc) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def main() -> int:
    ev = rsi_s2d_evidence_root()
    cand = ev / "r2" / "candidate" / "candidate_validated.json"
    if not cand.is_file():
        print("缺 candidate_validated.json（先跑 propose_s2d）"); return 2
    trials = ev / "confirm" / "trial"
    started = [p.name for p in trials.glob("*") if not p.name.endswith(".attempt-")
               and (p / "runs").exists()] if trials.is_dir() else []
    real = [n for n in started if ".attempt-" not in n]
    # fake/纯崩溃目录无 runs；真实确认会话一旦开始就会有 runs/，据此拒锁。
    if real:
        print(f"拒绝锁定：确认集会话已开始（trial={real[:3]}）——预测锁必须早于付费运行")
        return 3
    validated = json.loads(cand.read_text())
    lock = {"schema": "simpraxis.s2d.prediction_lock.v1",
            "frozen_at_utc": utc_now_iso_z(),
            "candidate_diff_sha256": validated.get("diff_sha256"),
            "prediction_signature": validated.get("prediction_signature"),
            "mechanism_hypothesis": validated.get("mechanism_hypothesis"),
            "lock_sha256": ""}
    lock["lock_sha256"] = _sha({k: v for k, v in lock.items() if k != "lock_sha256"})
    out = ensure_private_dir(ev / "r2", mode=0o700) / "prediction_lock.json"
    out.write_text(json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True))
    print(f"预测签名已锁：{out}")
    print(f"  diff_sha256={lock['candidate_diff_sha256'][:16]}… lock={lock['lock_sha256'][:16]}…")
    print(f"  signature={lock['prediction_signature']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
