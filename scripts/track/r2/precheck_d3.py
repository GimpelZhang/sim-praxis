#!/usr/bin/env python3
"""D3 预检：Genesis 摩擦 DR 新实例（剂量响应 + 外推）是否 design_ready。零 LLM。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_r2_calibration_evidence_dir  # noqa: E402
from orchestrator.track import r2_ice_dr_study as S  # noqa: E402
from scripts.track.r2.precheck_common import write_precheck  # noqa: E402


def main(argv: "list[str] | None" = None) -> int:
    del argv
    out = S.full_study()
    root = rsi_r2_calibration_evidence_dir() / "precheck"
    root.mkdir(parents=True, exist_ok=True)
    study_path = root / "D3_study.json"
    study_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    st = out["studies"]
    nc = st["study:negative_control"]
    roles = ["dr_effect", "dr_extrapolation"]
    evidence = {
        "design_ready": bool(out["design_ready"]),
        "negative_control_non_degenerate": bool(nc.get("non_degenerate")),
        "roles_present": roles,
        "dr_effect_verdict": st["study:dr_effect"]["verdict"],
        "extrapolation_verdict": st["study:dr_extrapolation"]["verdict"],
        "nc_verdict": nc["verdict"],
        "independent_rerun": out.get("independent_rerun"),
        "study_path": str(study_path),
    }
    verdict = "PASS" if out["design_ready"] else "FAIL"
    reasons = [] if verdict == "PASS" else ["DESIGN_NOT_READY"]
    path = write_precheck(
        task_id="D3", kind="question", verdict=verdict, evidence=evidence,
        derivation={"kb_source": "kb/track2_questions/01_ice_floor_humanoid_dr（只读技术参考）",
                    "modifications": ("人类足式 3 臂 DR → 最小可测滑行系统；只采样 μ∈[0.4,0.8]，"
                                      "外推未见油污档 μ=0.2；新增 +1% 亚阈 NC 与 +200% 灵敏度锚点"),
                    "new_verification_target": ("摩擦 DR 的剂量-响应与外推误差（新物理/泛化主张），"
                                                "不是旧场景换种子")},
        instance={"id": "D3", "kind": "question",
                  "params": {"mus": list(S._all_mus()), "nb": S.NB,
                             "v0": S.V0, "dt": S.DT,
                             "nc_sub_mu": S.NC_SUB_MU, "sens_mu": S.SENS_MU,
                             "nc_band_rel": S.NC_BAND_REL,
                             "extrap_max_rel_err": S.EXTRAP_MAX_REL_ERR},
                  "expected": {"design_ready": True, "extrapolation_ok": True,
                               "neg_control": "SUPPORTED"}},
        reasons=reasons)
    print(json.dumps({"precheck": str(path), "verdict": verdict},
                     ensure_ascii=False, indent=2))
    return 0 if verdict == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
