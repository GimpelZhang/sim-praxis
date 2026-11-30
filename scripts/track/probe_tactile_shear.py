#!/usr/bin/env python3
"""T2-6 零 LLM 参考正控：触觉剪切实证是否 DESIGN_READY。

顺序（任一不过即 DESIGN_NOT_READY，不付费）：
1. 静态法向合计 ≈ m·g（相对误差 <1%）；
2. 两个水平力水平（0.30/0.90 N）下切向实测误差 ≤0.05 N，且两水平可区分；
3. 空间分布：左置 vs 右置的左侧份额差 >0.20；
4. NC：法向 +0.5% 亚阈（<1%）、剪切 0.03 N 时比值 <0.15 且 CI 非退化；
5. 独立复跑 n_diffs=0。

输出 ``studies/tactile_shear_reference.json``（含全部原始向量摘要与判词）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import ensure_private_dir, rsi_s2f_studies_dir  # noqa: E402
from orchestrator.track import tactile_shear_study as T  # noqa: E402


def main() -> int:
    study = T.full_study()
    s = study["studies"]
    checks = {
        "normal_ok": s["study:normal_force"]["verdict"] == "SUPPORTED",
        "shear_low_ok": s["study:shear_force"]["verdict"] == "SUPPORTED",
        "shear_high_ok": s["study:shear_force"].get("verdict_high") == "SUPPORTED",
        "levels_distinguishable": bool(
            s["study:shear_force"].get("levels_distinguishable")),
        "spatial_ok": s["study:spatial_distribution"]["verdict"] == "SUPPORTED",
        "nc_normal_ok": s["study:negative_control"]["normal_mass_0.5pct"]["verdict"]
        == "SUPPORTED",
        "nc_shear_ok": s["study:negative_control"]["shear_small_force_0.03n"]["verdict"]
        == "SUPPORTED",
        "nc_shear_nondegenerate": bool(
            s["study:negative_control"]["shear_small_force_0.03n"].get("non_degenerate")),
        "rerun_ok": bool(study["independent_rerun"]["ok"]),
    }
    ready = all(checks.values())
    doc = {"schema": "simpraxis.rsi_s2f.tactile_reference.v1",
           "design_ready": ready, "checks": checks,
           "studies": {k: {kk: vv for kk, vv in v.items() if kk != "per_block"}
                       for k, v in s.items()},
           "rerun": study["independent_rerun"],
           "raw_sha256": study.get("raw_sha256")}
    out = ensure_private_dir(rsi_s2f_studies_dir(), mode=0o700) / "tactile_shear_reference.json"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2, default=str) + "\n",
                   encoding="utf-8")
    print(json.dumps({"design_ready": ready, "checks": checks, "path": str(out)},
                     ensure_ascii=False))
    return 0 if ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
