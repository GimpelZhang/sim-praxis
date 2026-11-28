"""S2d 阶段4：确认集两臂独立复跑（宿主从冻结 K6 重算，零付费、零会话）。

对每个 (H 简报 × 臂) 的 trial：读 runs/{study}_run001/K6.json → host recompute →
与 K7 对比 n_diffs；结果落 confirm/rerun/{bid}-{arm}.json（select_s2d 非劣项消费）。

用法：python scripts/s2d/rerun_confirm.py
"""
from __future__ import annotations

import json
import sys
import importlib.util
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from orchestrator.common.fsutil import ensure_private_dir
from orchestrator.common.runtime_paths import rsi_s2d_evidence_root
from orchestrator.common.clock import utc_now_iso_z

H_IDS = ("H_c_damp_v0b", "H_c_damp_dropb", "H_c_v0_dropb",
         "H_d_freq_dampingb", "H_d_freq_springb", "H_d_damping_springb")
ARMS = ("v2", "v3")
_STUDY = {"H_c": "C_N", "H_d": "D_N"}


def _study_of(bid: str) -> str:
    return "C_N" if bid.startswith("H_c") else "D_N"


def main() -> int:
    mod_path = Path(__file__).resolve().parent.parent / "s1" / "independent_rerun.py"
    spec = importlib.util.spec_from_file_location("s1_independent_rerun", mod_path)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    root = rsi_s2d_evidence_root() / "confirm"
    out_root = ensure_private_dir(root / "rerun", mode=0o700)
    stamp = utc_now_iso_z().replace(":", "").replace("-", "")
    summary = {}
    for bid in H_IDS:
        study = _study_of(bid)
        for arm in ARMS:
            trial = root / "trial" / f"{bid}-{arm}"
            study_dir = trial / "runs" / f"{study}_run001"
            if not (study_dir / "K6.json").is_file():
                row = {"skipped": "NOT_FROZEN", "n_diffs": None,
                       "detail": "未到冻结确认，无确认批可复跑"}
            else:
                try:
                    row = mod.rerun_study(study_dir, study,
                                          out_root / f"{bid}-{arm}", stamp=stamp)
                except Exception as e:  # noqa: BLE001
                    row = {"error": f"{type(e).__name__}: {e}", "n_diffs": None}
            row = {"brief_id": bid, "arm": arm, **row}
            (out_root / f"{bid}-{arm}.json").write_text(
                json.dumps(row, ensure_ascii=False, indent=2, default=str))
            summary[f"{bid}-{arm}"] = {"n_diffs": row.get("n_diffs"),
                                       "contrasts_match_K7": row.get("contrasts_match_K7")}
            print(f"  {bid}-{arm}: n_diffs={row.get('n_diffs')} "
                  f"match={row.get('contrasts_match_K7')}")
    (root / "rerun_summary.json").write_text(
        json.dumps({"schema": "simpraxis.s2d.confirm_rerun_summary.v1",
                    "instances": summary}, ensure_ascii=False, indent=2, default=str))
    ok = all(v["n_diffs"] == 0 for v in summary.values())
    print(f"\n复跑 n_diffs==0 全过：{ok}  汇总 {root / 'rerun_summary.json'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
