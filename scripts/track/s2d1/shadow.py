#!/usr/bin/env python3
"""RSI-S2D1 shadow gate（历史失败回放冒烟）。

固定冒烟集（由 dev 基线评测确定性派生）：
  * 全部 dev 基线失败单元（y<1），至多 5 个（按 unit_id 排序）；
  * 3 个 dev 基线成功单元（按 sha256"{dev_seed}:{unit_id}" 排序取前 3，固定）。
候选在这些单元上跑 1 试；门通过 iff：
  * 无 env_error / harness_error；动作全有限（由 worker 保证）；
  * 3 个已知成功单元全部保持 success（不回归）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2d1_rounds_dir  # noqa: E402

from scripts.track.s2d1 import eval_run as ER  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402


def smoke_set(dev_eval_path: Path) -> "dict[str, Any]":
    res = json.loads(Path(dev_eval_path).read_text(encoding="utf-8"))
    seed = S.SPLITS["dev"]["seed"]
    successes = [u["unit_id"] for u in res["per_unit"]
                 if u.get("y") is not None and float(u["y"]) >= 1.0 - 1e-9]
    failures = [u["unit_id"] for u in res["per_unit"]
                if u.get("y") is None or float(u["y"]) < 1.0 - 1e-9]
    successes.sort(key=lambda u: hashlib.sha256(
        f"{seed}:{u}".encode()).hexdigest())
    failures.sort()
    succ = successes[:3]
    fail = failures[:5]
    return {"success_units": succ, "failure_units": fail,
            "all_units": succ + fail,
            "rule": ("全部 dev 基线失败单元（至多 5，unit_id 排序） + 3 个成功单元"
                     "（sha256(dev_seed:unit_id) 排序前 3）")}


def run_shadow(round_id: str, candidate_harness: Path, dev_eval_path: Path,
               *, out_dir: "Path | None" = None, workers: int = 1) -> "dict[str, Any]":
    ss = smoke_set(dev_eval_path)
    od = Path(out_dir) if out_dir else (rsi_s2d1_rounds_dir() / round_id / "shadow")
    od.mkdir(parents=True, exist_ok=True)
    res = ER.run_eval(harness_dir=candidate_harness, split="dev",
                      run_id=f"{round_id}-shadow", trials=1, workers=workers,
                      units=ss["all_units"], resume=False, out_dir=od / "eval")
    per = {u["unit_id"]: u for u in res["per_unit"]}
    problems = []
    if not res.get("complete"):
        problems.extend(res.get("problems") or ["EVAL_INCOMPLETE"])
    for uid in ss["all_units"]:
        u = per.get(uid)
        if not u:
            problems.append(f"MISSING:{uid}")
            continue
        tr = (u.get("trials") or [{}])[0]
        if tr.get("env_error"):
            problems.append(f"ENV_ERROR:{uid}")
        if tr.get("harness_error"):
            problems.append(f"HARNESS_ERROR:{uid}:{(tr.get('harness_error') or {}).get('code')}")
    for uid in ss["success_units"]:
        u = per.get(uid)
        if not u or not (u.get("trials") or [{}])[0].get("success"):
            problems.append(f"REGRESSION_SMOKE:{uid}")
    doc = {
        "schema": "simpraxis.rsi_s2d1.shadow_gate.v1",
        "round_id": round_id,
        "created_iso": utc_now_iso_z(),
        "candidate": str(candidate_harness),
        "harness_tree_sha256": res.get("harness_tree_sha256"),
        "smoke_set": ss,
        "passed": not problems,
        "problems": problems,
        "eval_result": str(Path(od) / "eval" / "eval_result.json"),
        "per_unit": [{"unit_id": u["unit_id"], "success": (
            (u.get("trials") or [{}])[0].get("success")),
            "harness_error": (u.get("trials") or [{}])[0].get("harness_error"),
            "env_error": (u.get("trials") or [{}])[0].get("env_error")}
            for u in res["per_unit"]],
    }
    fsutil.atomic_write_text(
        Path(od) / "shadow_gate.json",
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 shadow gate")
    ap.add_argument("--round", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--dev-eval", required=True)
    ap.add_argument("--workers", type=int, default=1)
    args = ap.parse_args(argv)
    res = run_shadow(args.round, Path(args.candidate), Path(args.dev_eval),
                     workers=args.workers)
    print(json.dumps({k: res[k] for k in (
        "round_id", "passed", "problems", "harness_tree_sha256")},
        ensure_ascii=False, indent=2))
    return 0 if res["passed"] else 3


if __name__ == "__main__":
    sys.exit(main())
