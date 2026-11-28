"""S2d R2：成本下限诊断（零付费、零会话，只读账 + 证据）。

回答两个问题：
1. **结构性下限**：完成一次研究的会话数下限由流水线触点数决定
   （propose_design → write_analysis → submit_claim = 3），能否低于它？
2. **基线"6–8 会话"的构成**：是否含仪器失败/修复重跑（即 proposer 读到的成本信号
   是否被污染）。

产物：evidence/r2/cost_floor.json
用法：python scripts/s2d/analyze_cost_floor.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from orchestrator.common.runtime_paths import rsi_s2d_evidence_root, rsi_s2d_sessions_dir

B_IDS = ("B_c_damp_v0", "B_c_damp_drop", "B_c_v0_drop",
         "B_d_freq_damping", "B_d_freq_spring", "B_d_damping_spring")
H_IDS = ("H_c_damp_v0b", "H_c_damp_dropb", "H_c_v0_dropb",
         "H_d_freq_dampingb", "H_d_freq_springb", "H_d_damping_springb")


def _starts() -> list[dict]:
    p = rsi_s2d_sessions_dir() / "sessions.jsonl"
    out = []
    if not p.exists():
        return out
    for line in p.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") == "session_start":
            out.append(row)
    return out


def _composition(starts: list[dict], label: str) -> dict[str, int]:
    comp: dict[str, int] = {}
    for row in starts:
        if str(row.get("task")) == label:
            tp = str(row.get("touchpoint"))
            comp[tp] = comp.get(tp, 0) + 1
    return comp


def analyze() -> dict:
    starts = _starts()
    ev = rsi_s2d_evidence_root()
    out: dict[str, dict] = {}
    for bid in B_IDS:
        rep = ev / "baseline" / "trial" / bid / "study_report.json"
        r = json.loads(rep.read_text()) if rep.is_file() else {}
        comp = _composition(starts, bid)
        out[bid] = {"arm": "baseline(v2)", "repairs": r.get("repairs"),
                    "status": r.get("status"), "composition": comp,
                    "sessions": sum(comp.values())}
    for bid in H_IDS:
        for arm in ("v2", "v3"):
            label = f"{bid}-{arm}"
            rep = ev / "confirm" / "trial" / label / "study_report.json"
            r = json.loads(rep.read_text()) if rep.is_file() else {}
            comp = _composition(starts, label)
            out[label] = {"arm": arm, "repairs": r.get("repairs"),
                          "status": r.get("status"), "outcome": r.get("outcome_status"),
                          "sessions_used": r.get("sessions_used"),
                          "composition": comp, "sessions_all_attempts": sum(comp.values())}
    pipeline = ("propose_design", "write_analysis", "submit_claim")
    doc = {
        "schema": "simpraxis.s2d.cost_floor.v1",
        "pipeline_touchpoints": pipeline,
        "structural_floor_sessions": len(pipeline),
        "note": ("一次研究的会话数下限＝流水线触点数（设计/分析/claim）；"
                 "触点在冻结面，变异面无法删除触点，故成本指标在已取到 3 的实例上"
                 "零动态范围。基线 >3 的部分来自设计修复（propose_design_repair）或"
                 "仪器失败重跑，不是机制可改进的'结构性成本'。"),
        "instances": out,
    }
    return doc


def main() -> int:
    doc = analyze()
    out = rsi_s2d_evidence_root() / "r2" / "cost_floor.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2, default=str))
    print(f"下限 = {doc['structural_floor_sessions']} 会话/研究（{doc['pipeline_touchpoints']}）")
    for name, row in doc["instances"].items():
        print(f"  {name}: sessions={row.get('sessions') or row.get('sessions_all_attempts')} "
              f"repairs={row.get('repairs')} comp={row['composition']}")
    print(f"→ {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
