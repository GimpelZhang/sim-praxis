#!/usr/bin/env python3
"""T2-3 软体参考正控（零 LLM）：两个实体参数水平可区分才算 DESIGN_READY。

不通过 → ``DESIGN_NOT_READY``，**不进付费**（计划 §5）；证据落
``rsi_s2f/studies/soft_body_reference.json``，作为首失败点。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import ensure_private_dir, rsi_s2f_studies_dir  # noqa: E402
from orchestrator.track import soft_body_study as S  # noqa: E402


def main() -> int:
    out = S.full_study()
    checks = {
        "deformation_ok": out["deformation_validity"]["verdict"] == "SUPPORTED",
        "coupling_ok": out["pipeline_coupling"]["verdict"] == "SUPPORTED",
        "performance_ok": out["realtime_performance"]["verdict"] == "SUPPORTED",
        "levels_distinguishable": bool(out["load_levels_distinguishable"]["ok"]),
        "rerun_ok": bool(out["independent_rerun"]["ok"]),
    }
    ready = all(checks.values())
    doc = {"schema": "simpraxis.rsi_s2f.soft_reference.v1",
           "design_ready": ready, "checks": checks, "study": out,
           "first_failure": None if ready else "LOAD_LEVELS_NOT_DISTINGUISHABLE"}
    path = ensure_private_dir(rsi_s2f_studies_dir(), mode=0o700) / "soft_body_reference.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"design_ready": ready, "checks": checks, "path": str(path)},
                     ensure_ascii=False))
    return 0 if ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
