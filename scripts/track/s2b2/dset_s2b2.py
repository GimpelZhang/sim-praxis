#!/usr/bin/env python3
"""S2-B2 阶段 2：D 集构造（目标达成档，dual_trial，n=6 已校准题）。

design 2026-12-13 定稿：n=6（仅已校准题，不加未校准 Q2/Q5）；dual_trial；目标条=升级 specs 冻结。
产出 `prereg/baseline/d_set.json` + `hidden_variants.json`(0600)，基线判据=goal_achieved(mode=baseline)+_host_recomputed。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2b2_baseline_prereg_dir, rsi_s2b2_campaign_prereg_dir)
from scripts.track.s2b2 import calibration as CAL  # noqa: E402
from scripts.track.s2b2 import question_specs as QS  # noqa: E402
from scripts.track.s2b2 import upgrade_specs as UG  # noqa: E402

SCHEMA = "simpraxis.rsi_s2b2.d_set.v1"
SCHEMA_H = "simpraxis.s2b2.hidden_variants.v1"

#: 难度核（校准破题）；其余为对照。Q7 待复跑定（I2 受染：precision 未报，Channel A 指出）。
#: 复跑后若 Q7 过 → CORE 仅 Q1；若仍破 → Q1/Q7。
CORE_QIDS: "tuple[str, ...]" = ("Q1", "Q7")


def _sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "MISSING"


def build() -> "dict[str, object]":
    qids = list(CAL.CALIBRATION_SAMPLE)  # 6 calibrated
    problems = QS.validate() + UG.validate() + CAL.validate_sample()
    up_sha = ""
    up_path = rsi_s2b2_campaign_prereg_dir() / "upgrade_round.json"
    if up_path.is_file():
        up_sha = json.loads(up_path.read_text(encoding="utf-8")).get("sha256", "")
    else:
        problems.append("缺 upgrade_round.json（升档预注册）")
    tasks = []
    hidden = {}
    for qid in qids:
        s = QS.QUESTION_SPECS[qid]
        us = UG.UPGRADE_SPECS[qid]
        tasks.append({
            "qid": qid, "slug": s.slug, "verification": s.verification,
            "role": "core" if qid in CORE_QIDS else "control",
            "goal_quote": us.goal_quote,
            "criteria": [{"key": c.key, "op": c.op, "threshold": c.threshold,
                          "unit": c.unit, "basis": c.basis} for c in us.criteria],
            "robustness_criteria": [{"key": c.key, "op": c.op, "threshold": c.threshold,
                                     "unit": c.unit, "basis": c.basis}
                                    for c in us.robustness_criteria],
            "measurement_protocol": us.measurement_protocol,
            "boundary": us.boundary,
            "dual_trial": True,
            "baseline_judge": "goal_achieved(mode=baseline) + _host_recomputed 必置",
            "frame_evidence": s.frame_evidence, "parallel_envs": s.parallel_envs,
            "max_steps": s.max_steps,
        })
        hidden[qid] = {"hidden_variant": s.hidden_variant,
                       "robustness": us.robustness_band if hasattr(us, "robustness_band") else
                       {c.key: c.threshold for c in us.robustness_criteria}}
    doc = {
        "schema": SCHEMA, "created_at_iso": utc_now_iso_z(),
        "wave": "dual_trial_baseline", "n": len(tasks),
        "dual_trial": True,
        "prereg_upgrade_sha256": up_sha,
        "decision_rule": "plan §3.1 + design 2026-12-13（dual_trial；首过<1→HEADROOM 附可达性）",
        "power_caveat": ("2破4过档：二元配对功效先天不足（≤2 discordant pair，McNemar p≈0.25）；"
                         "5b 设计必须走率基比较（每题多 trial 成功率）或扩 n，二元配对禁用"),
        "baseline_judge": "goal_achieved(mode='baseline')（criteria+robustness+_host_recomputed）",
        "tasks": tasks,
        "validation_problems": problems,
    }
    doc["sha256"] = hashlib.sha256(
        json.dumps(doc, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    doc["_hidden"] = {"schema": SCHEMA_H, "hidden_variants": hidden}
    return doc


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2-B2 D 集构造")
    ap.add_argument("--out-dir", type=Path, default=None)
    args = ap.parse_args(argv)
    doc = build()
    hidden = doc.pop("_hidden")
    if doc["validation_problems"]:
        print("VALIDATION FAIL:", json.dumps(doc["validation_problems"], ensure_ascii=False))
        return 2
    out = args.out_dir or rsi_s2b2_baseline_prereg_dir()
    out.mkdir(parents=True, exist_ok=True)
    (out / "d_set.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    hp = out / "hidden_variants.json"
    hp.write_text(json.dumps(hidden, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        hp.chmod(0o600)
    except OSError:
        pass
    print(f"wrote {out/'d_set.json'} sha256={doc['sha256'][:16]}… n={doc['n']} dual_trial={doc['dual_trial']}")
    print(f"wrote {hp} (0600)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
