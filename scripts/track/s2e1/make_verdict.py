#!/usr/bin/env python3
"""S2-E1 阶段 2：生成判件 ``closeout/s2e1_verdict.json``（§4/AC-12）。

判词由明细重算，不接受手填；输入=分析结果 + 合并归类 + LOCK。判词规则见
LOCK ``verdict_rules``。缺单元/未决分歧/无效读数默认 fail-closed。"""
from __future__ import annotations

import argparse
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
    rsi_s2e1_closeout_dir, rsi_s2e1_prereg_dir, rsi_s2e1_review_dir,
    rsi_s2e1_units_dir)

from scripts.track.s2e1 import analyze_calibration as AC  # noqa: E402
from scripts.track.s2e1 import lock_s2e1 as LK  # noqa: E402
from scripts.track.s2e1 import prereg as PR  # noqa: E402
from scripts.track.s2e1 import spec as S  # noqa: E402

SCHEMA = "simpraxis.rsi_s2e1.verdict.v1"
HARNESS = set(S.HARNESS_REACHABLE_CLASSES)


def _git_head() -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return "UNKNOWN"


def decide(analysis: "dict[str, Any]") -> "dict[str, Any]":
    rows = analysis["per_question_table"]
    if len(rows) != 8:
        raise SystemExit(f"UNITS_INCOMPLETE: {len(rows)} != 8")
    for r in rows:
        if not r.get("result_present") or not r.get("isolation") == "CLEAN":
            raise SystemExit(f"UNIT_INVALID: {r['question_id']} "
                             f"result={r.get('result_present')} iso={r.get('isolation')}")
        if "INSTRUMENT_DEFECT" in (r.get("failure_classes") or []):
            return {"verdict": "INSTRUMENT_DEFECT", "reason": r["question_id"]}
    unadj = analysis["E4"].get("unadjudicated") or []
    if unadj:
        raise SystemExit(f"UNADJUDICATED_DISAGREEMENTS: {unadj}")
    e1 = analysis["E1"]
    if e1["k"] == 8 and analysis["E2"]["all_thresholds_met"]:
        return {"verdict": "CALIBRATED_SATURATED",
                "reason": "E1=8/8 且 E2 全达阈"}
    failing = [r for r in rows if not r["e1_first_pass"]]
    if not failing:
        return {"verdict": "CALIBRATED_SATURATED",
                "reason": "E1=8/8 且 E2 全达阈"}
    model_side = [r for r in failing if "MODEL_SIDE" in (r.get("failure_classes") or [])]
    harness = [r for r in failing
               if HARNESS.intersection(r.get("failure_classes") or [])]
    n_fail = len(failing)
    if model_side and len(model_side) * 2 >= n_fail:
        return {"verdict": "MODEL_SIDE_DOMINATED",
                "reason": f"MODEL_SIDE 失败 {len(model_side)}/{n_fail} 过半"}
    if harness and len(harness) * 2 >= n_fail:
        return {"verdict": "CALIBRATED_HEADROOM",
                "reason": (f"E1={e1['k']}/8<8/8；驾驭层可达失败 {len(harness)}/"
                           f"{n_fail} 主导（DETECTION_DESIGN_FLAW/FALSE_POSITIVE/"
                           "CLAIM_UNSUPPORTED），MODEL_SIDE 非主导")}
    raise SystemExit(
        "NO_VERDICT_RULE_MATCHED: failing="
        + ",".join(f"{r['question_id']}:{r.get('failure_classes')}" for r in failing))


def make(*, prereg_path: Path, units_dir: Path, review_dir: Path,
         lock_path: Path, out_path: Path) -> "dict[str, Any]":
    lv = LK.verify_lock(lock_path)
    if not lv["ok"]:
        raise SystemExit("LOCK_INVALID: " + "; ".join(lv["problems"]))
    prereg = PR.load_prereg(prereg_path)
    pp = PR.validate_prereg(prereg)
    if pp:
        raise SystemExit("PREREG_INVALID: " + "; ".join(pp))
    analysis = AC.analyze(prereg_path=prereg_path, units_dir=units_dir,
                          review_dir=review_dir)
    decision = decide(analysis)
    rows = analysis["per_question_table"]
    verdict = {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "engine_head": _git_head(),
        "lock_sha256": lv["lock_sha256"],
        "plan_path": "/home/vipuser/文档/RSI_S2E1_Plan_detailed.md",
        "verdict": decision["verdict"],
        "verdict_reason": decision["reason"],
        "E1": analysis["E1"],
        "E2": analysis["E2"],
        "E3": analysis["E3"],
        "E4": analysis["E4"],
        "E5": analysis["E5"],
        "power_statement": analysis["power_statement"],
        "per_question_table": rows,
        "classification_disagreements": analysis.get("classification_disagreements"),
        "classification_decisions": analysis.get("classification_decisions"),
        "limitations": LK.RULES["limitations"],
        "constitution": LK.RULES["constitution"],
        "no_flip": LK.RULES["no_flip"],
    }
    fsutil.ensure_private_dir(Path(out_path).parent, mode=0o700)
    fsutil.atomic_write_text(
        Path(out_path), json.dumps(verdict, ensure_ascii=False, indent=2) + "\n",
        mode=0o600)
    return verdict


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2E1 生成判件")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--units-dir", default=str(rsi_s2e1_units_dir()))
    ap.add_argument("--review-dir", default=str(rsi_s2e1_review_dir()))
    ap.add_argument("--lock", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG-LOCK.json"))
    ap.add_argument("--out", default=str(
        Path(rsi_s2e1_closeout_dir()) / "s2e1_verdict.json"))
    args = ap.parse_args(argv)
    v = make(prereg_path=Path(args.prereg), units_dir=Path(args.units_dir),
             review_dir=Path(args.review_dir), lock_path=Path(args.lock),
             out_path=Path(args.out))
    print(json.dumps({"out": args.out, "verdict": v["verdict"],
                      "E1": v["E1"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
