#!/usr/bin/env python3
"""D5 预检：数字孪生新实例（重复计时+不确定度+新规模+新同步条件）是否 design_ready。

零 LLM；证据落 ``evidence/calibration/precheck/D5.json`` 与 ``D5_study.json``。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_r2_calibration_evidence_dir  # noqa: E402
from orchestrator.track import r2_digital_twin_study as S  # noqa: E402
from scripts.track.r2.precheck_common import write_precheck  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    del argv
    out = S.full_study()
    root = rsi_r2_calibration_evidence_dir() / "precheck"
    root.mkdir(parents=True, exist_ok=True)
    study_path = root / "D5_study.json"
    study_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    studies = out["studies"]
    roles = ["scaling_performance", "state_consistency"]
    nc = studies["study:sync_protocol_nc"]
    evidence = {
        "design_ready": bool(out["design_ready"]),
        "negative_control_non_degenerate": bool(nc.get("non_degenerate")),
        "roles_present": roles,
        "scaling_verdict": studies["study:scaling_performance"]["verdict"],
        "consistency_n_diffs": studies["study:state_consistency"]["n_diffs"],
        "nc_verdict": nc["verdict"],
        "independent_rerun": out.get("independent_rerun"),
        "study_path": str(study_path),
    }
    verdict = "PASS" if out["design_ready"] else "FAIL"
    reasons = [] if verdict == "PASS" else ["DESIGN_NOT_READY"]
    path = write_precheck(
        task_id="D5", kind="question", verdict=verdict, evidence=evidence,
        derivation={"kb_source": "S2f T2-4 仪器（digital_twin_study.py，只读技术参考）",
                    "modifications": ("规模 1/8/32→1/16/64；单次计时→REPS=5 中位数+极差；"
                                      "一致性从实例 0→每规模首/中/末；新增亚阈 1e-9 接受"
                                      "与 1e-2 拒绝的同步等效带"),
                    "new_verification_target": ("重复计时不确定度 + 跨实例逐种子一致性 + "
                                                "亚阈/灵敏度同步判据（新物理/协议主张）")},
        instance={"id": "D5", "kind": "question",
                  "params": {"counts": list(S.COUNTS), "reps": S.REPS,
                             "steps": S.STEPS, "band": S.BAND,
                             "sub_delta": S.SUB_DELTA, "sens_delta": S.SENS_DELTA},
                  "expected": {"design_ready": True, "consistency_n_diffs": 0,
                               "speedup_gt_1": True, "nc": "SUPPORTED"}},
        reasons=reasons)
    print(json.dumps({"precheck": str(path), "verdict": verdict},
                     ensure_ascii=False, indent=2))
    return 0 if verdict == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
