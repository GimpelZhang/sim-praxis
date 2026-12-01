#!/usr/bin/env python3
"""D8 预检：流体 √H 前沿标度新实例是否 design_ready。零 LLM。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_r2_calibration_evidence_dir  # noqa: E402
from orchestrator.track import r2_fluid_scaling_study as S  # noqa: E402
from scripts.track.r2.precheck_common import write_precheck  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    import hashlib
    ap = argparse.ArgumentParser()
    ap.add_argument("--study", default="", help="复用已有 study JSON（不重跑仿真）")
    args = ap.parse_args(argv)
    if args.study:
        raw = Path(args.study).read_bytes()
        out = json.loads(raw)
        study_sha = hashlib.sha256(raw).hexdigest()
    else:
        out = S.full_study()
        study_sha = None
    root = rsi_r2_calibration_evidence_dir() / "precheck"
    root.mkdir(parents=True, exist_ok=True)
    study_path = root / "D8_study.json"
    study_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    study_sha = study_sha or hashlib.sha256(study_path.read_bytes()).hexdigest()
    st = out["studies"]
    nc = st["study:negative_control"]
    evidence = {
        "design_ready": bool(out["design_ready"]),
        "negative_control_non_degenerate": bool(nc.get("non_degenerate")),
        "roles_present": ["fluid_dynamics", "front_scaling"],
        "scaling_verdict": st["study:front_scaling"]["verdict"],
        "nc_verdict": nc["verdict"],
        "independent_rerun": out.get("independent_rerun"),
        "study_path": str(study_path), "study_sha256": study_sha,
    }
    verdict = "PASS" if out["design_ready"] else "FAIL"
    reasons = [] if verdict == "PASS" else ["DESIGN_NOT_READY"]
    path = write_precheck(
        task_id="D8", kind="question", verdict=verdict, evidence=evidence,
        derivation={"kb_source": "S2g fluid_study（只读技术参考）",
                    "modifications": ("移除刚性桨与耦合目标；改为前沿速度的 √H 标度律；"
                                      "新增 +1% 亚阈 NC 与 +50% 灵敏度锚点"),
                    "new_verification_target": ("溃坝前沿推进对液柱高度的 √2 标度律"
                                                "（新定量物理主张），不继承 S2g 耦合目标")},
        instance={"id": "D8", "kind": "question",
                  "params": {"heights": [S.H_LOW, S.H_HIGH, S.H_SUB, S.H_SENS],
                             "nb": S.NB, "frames": S.FRAMES,
                             "substeps": S.SUBSTEPS, "dt": S.DT,
                             "ratio_min": S.RATIO_MIN,
                             "speed_band_rel": S.SPEED_BAND_REL},
                  "expected": {"design_ready": True,
                               "ratio_min": S.RATIO_MIN,
                               "neg_control": "SUPPORTED"}},
        reasons=reasons)
    print(json.dumps({"precheck": str(path), "verdict": verdict},
                     ensure_ascii=False, indent=2))
    return 0 if verdict == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
