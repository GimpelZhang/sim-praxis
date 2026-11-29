"""S2d 阶段1.3：真实形状正控 + 负控（付费前必过；本地物理，零付费）。

正控：每份简报的宿主参考设计（2×2 端点 + NC base + 合法扰动）必须**过六折门**（DESIGN_READY）。
负控：① 退化 NC 设计（扰动越界/≈0）→ 门须拒（DESIGN_NC_INVALID 或 DESIGN_DOES_NOT_ANSWER）；
② 缺 NC 段设计 → 门须拒（DESIGN_DOES_NOT_ANSWER）。
全过才允许进付费（阶段2）。审查双通道 PASS 的付费校准见 review_s2d（阶段2 直前，预算 8）。

用法：python scripts/s2d/positive_controls.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from orchestrator.common.fsutil import atomic_write_text
from orchestrator.hk.design_runner import run_design
from orchestrator.rsi_bridge.physics_service import PhysicsService

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pool_open import build_all_briefs
from q_callbacks import make_callbacks


def _ref_design(brief) -> dict:
    ax = brief.factor_axes
    an, bn = ax[0]["name"], ax[1]["name"]
    xlo, xhi = ax[0]["values"][0], ax[0]["values"][1]
    ylo, yhi = ax[1]["values"][0], ax[1]["values"][1]
    return {"hypothesis": f"{an}×{bn} 交互是否 >δ",
            "metric": brief.metrics[0],
            "conditions": [
                {"id": "c_hh", "factors": {an: xhi, bn: yhi}},
                {"id": "c_hl", "factors": {an: xhi, bn: ylo}},
                {"id": "c_lh", "factors": {an: xlo, bn: yhi}},
                {"id": "c_ll", "factors": {an: xlo, bn: ylo}}],
            "primary_contrast": {"id": "axb", "treatment_high": "c_hh", "treatment_low": "c_hl",
                                 "control_high": "c_lh", "control_low": "c_ll",
                                 "proposition": "decrease_gt"},
            "negative_control": {"base": "c_ll", "sham_perturbation": "0.005"},
            "rationale": "2×2 全因子测 A×B 交互；NC 亚阈扰动 sham_param"}


def _designs_for(brief, *, kind="good") -> dict:
    d = _ref_design(brief)
    if kind == "degenerate_nc":   # sham 无扰动（退化）→ 非退化 False → 门须拒 DESIGN_NC_INVALID
        d["negative_control"] = {"base": "c_ll", "sham_perturbation": "0"}
    elif kind == "missing_nc":     # 缺 NC → fold⑥ 拒 DESIGN_DOES_NOT_ANSWER
        d.pop("negative_control")
    return d


def run_controls() -> dict:
    briefs = build_all_briefs()
    report = {"positive": {}, "negative": {}}
    for bid, brief in briefs.items():
        delta = 0.001 if brief.metrics[0] == "rebound_height_m" else 0.01
        svc = PhysicsService(observations_root=tempfile.mkdtemp() + "/o",
                             evidence_root=tempfile.mkdtemp() + "/e")
        nc, pe = make_callbacks(svc, brief, n_block=2)
        # 正控
        d = _designs_for(brief)
        # S2d 无 regime 世界可比：判别力折由调用方显式 opt-out（结果件记
        # discriminability=skipped_by_caller），不再静默跳过（L2-05）。
        r = run_design(brief, lambda n, c, v, dd=d: dd, nc_check=nc, pilot_effect=pe,
                       delta=delta, allow_missing_discriminability=True)
        report["positive"][bid] = {"status": r.status, "tw": brief.true_world,
                                   "gates": [g["code"] for g in r["gate_reports"]]}
        # 负控：退化 NC + 缺 NC，须被拒（非 DESIGN_READY）
        rn = run_design(brief, lambda n, c, v, dd=_designs_for(brief, kind="degenerate_nc"): dd,
                        nc_check=nc, pilot_effect=pe, delta=delta)
        rm = run_design(brief, lambda n, c, v, dd=_designs_for(brief, kind="missing_nc"): dd,
                        nc_check=nc, pilot_effect=pe, delta=delta)
        report["negative"][bid] = {
            "degenerate_nc_rejected": rn.status != "DESIGN_READY",
            "degenerate_code": rn["gate_reports"][0]["code"] if rn["gate_reports"] else rn["status"],
            "missing_nc_rejected": rm.status != "DESIGN_READY",
            "missing_code": rm["gate_reports"][0]["code"] if rm["gate_reports"] else rm["status"]}
    return report


def main() -> int:
    import json
    rep = run_controls()
    pos_ok = sum(1 for v in rep["positive"].values() if v["status"] == "DESIGN_READY")
    n = len(rep["positive"])
    neg_ok = sum(1 for v in rep["negative"].values()
                 if v["degenerate_nc_rejected"] and v["missing_nc_rejected"])
    print(f"正控（参考设计过六折门）：{pos_ok}/{n} DESIGN_READY")
    for bid, v in rep["positive"].items():
        mark = "✓" if v["status"] == "DESIGN_READY" else "✗"
        print(f"  {mark} {bid} [{v['tw']}] {v['status']} {v['gates']}")
    print(f"负控（退化NC拒 且 缺NC拒）：{neg_ok}/{n}")
    for bid, v in rep["negative"].items():
        print(f"  {bid}: 退化NC拒={v['degenerate_nc_rejected']}({v['degenerate_code']}) "
              f"缺NC拒={v['missing_nc_rejected']}({v['missing_code']})")
    all_ok = pos_ok == n and neg_ok == n
    # L4-09：证据件落 /mnt 也走原子写 + 0600（同 lane 其他证据件口径）。
    out = Path("/mnt/artifacts/simpraxis/s2d_positive_controls.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        out, json.dumps(rep, ensure_ascii=False, indent=2, default=str) + "\n",
        mode=0o600)
    print(f"正控+负控全过：{all_ok}（不进付费除非 True）")
    return 0 if all_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
