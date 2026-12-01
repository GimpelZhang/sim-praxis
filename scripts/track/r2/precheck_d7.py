#!/usr/bin/env python3
"""D7 预检：软体新几何（悬挑宽度）实例是否 design_ready。零 LLM。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_r2_calibration_evidence_dir  # noqa: E402
from orchestrator.track import r2_soft_overhang_study as S  # noqa: E402
from scripts.track.r2.precheck_common import write_precheck  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    del argv
    out = S.full_study()
    root = rsi_r2_calibration_evidence_dir() / "precheck"
    root.mkdir(parents=True, exist_ok=True)
    study_path = root / "D7_study.json"
    study_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    st = out["studies"]
    nc = st["study:negative_control"]
    roles = ["deformation_validity", "overhang_effect", "realtime_performance"]
    evidence = {
        "design_ready": bool(out["design_ready"]),
        "negative_control_non_degenerate": bool(nc.get("non_degenerate")),
        "roles_present": roles,
        "deformation_verdict": st["study:deformation_validity"]["verdict"],
        "overhang_verdict": st["study:overhang_effect"]["verdict"],
        "nc_verdict": nc["verdict"],
        "independent_rerun": out.get("independent_rerun"),
        "study_path": str(study_path),
    }
    verdict = "PASS" if out["design_ready"] else "FAIL"
    reasons = [] if verdict == "PASS" else ["DESIGN_NOT_READY"]
    path = write_precheck(
        task_id="D7", kind="question", verdict=verdict, evidence=evidence,
        derivation={"kb_source": "S2f T2-3 仪器（soft_body_study.py，只读技术参考）",
                    "modifications": ("固定窄台 + 重力两水平 → 固定 1g + 台面半宽两水平"
                                      "（0.02 vs 0.06 m）；新增 +1% 亚阈 NC 与 +200% 灵敏度锚点"),
                    "new_verification_target": ("支撑宽度（悬挑长度）对垂坠的剂量响应"
                                                "（新几何/边界条件主张）")},
        instance={"id": "D7", "kind": "question",
                  "params": {"x_half_levels_m": {"narrow": S.PED_X_NARROW,
                                                 "wide": S.PED_X_WIDE,
                                                 "subthreshold": S.PED_X_SUB,
                                                 "sensitivity": S.PED_X_SENS},
                             "nb": S.NB, "steps": S.STEPS, "young_pa": S.YOUNG,
                             "thickness_m": S.THICKNESS, "count": S.COUNT},
                  "expected": {"design_ready": True, "overhang_diff_gt_m": "0.005",
                               "neg_control": "SUPPORTED"}},
        reasons=reasons)
    print(json.dumps({"precheck": str(path), "verdict": verdict},
                     ensure_ascii=False, indent=2))
    return 0 if verdict == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
