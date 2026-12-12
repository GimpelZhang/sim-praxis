#!/usr/bin/env python3
"""S2-B2 升档轮预注册冻结件（design 2026-12-12 裁定：规格+预注册+双通道+design 签后跑）。

冻结内容：
- 校准抽样 6 题 + 每题验证面/效率三项（question_specs）+ 升档目标条（upgrade_specs）；
- 12h 墙预算 + 4h×3 协议；
- 定档决策规则（§3.1：≥0.8 升档一轮为限 / ≤0.6 建 D 集 / 0.6–0.8 双试跑；仍全过 →
  如实记 INCUMBENT_STRONG 停）；
- **口径双句**（design 裁定 3）：目标达成=R2 测量口径（题面目标+宿主测量协议）；
  产品完成口径未改（答案仍按 实证+如实边界）；
- 引擎 SHA（git HEAD）+ 冻结件 sha256（评审/回执锚）。

冻结后该文件只读；跑升档校准须 design 签（双通道之一）。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2b2_campaign_prereg_dir  # noqa: E402
from scripts.track.s2b2 import calibration as CAL  # noqa: E402
from scripts.track.s2b2 import question_specs as QS  # noqa: E402
from scripts.track.s2b2 import upgrade_specs as UG  # noqa: E402

SCHEMA = "simpraxis.rsi_s2b2.prereg.upgrade_round.v1"


def _git_head() -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return "UNKNOWN"


def build() -> dict:
    qids = list(CAL.CALIBRATION_SAMPLE)
    problems = QS.validate() + UG.validate() + CAL.validate_sample()
    # 抽样题必须都有升档目标规格
    missing = [q for q in qids if q not in UG.UPGRADE_SPECS]
    if missing:
        problems.append(f"抽样题缺升档规格：{missing}")
    doc = {
        "schema": SCHEMA,
        "created_at_iso": utc_now_iso_z(),
        "wave": "upgrade_round_1",
        "mode": "upgrade",
        "engine_sha": _git_head(),
        "questions": qids,
        "sample_roles": dict(CAL.CALIBRATION_SAMPLE),
        "wall_budget": {"total_wall_h": 12, "per_session_h": 4, "max_sessions": 3},
        "decision_rule": {
            "source": "plan §3.1（预注册写死）",
            "bands": {"first_pass_rate>=0.8": "INCUMBENT_STRONG（升档轮一轮为限，停；不再升档）",
                      "first_pass_rate<=0.6": "build_dset_at_this_difficulty",
                      "0.6<rate<0.8": "build_with_dual_trial"},
            "判定口径标注": "自报口径、待基线复算确认（design 七项 1）；自报与基线复算实质矛盾时以复算为准并升级报 design",
        },
        "judge_mode": {
            "calibration": "只判 criteria（自报口径；单位/区间校验为第一道闸）",
            "baseline": "criteria + robustness_criteria 硬门（②层；design 七项 2 结构关闭 C1）",
        },
        # I2 轻修订（design 2026-12-13 批）：纯抽值修正，零目标条/阈值改动
        "i2_amendment": {
            "desc": "I2：judge 抽值修正（_scalarize 从富结构 measurement 抽标量）+ brief 下发"
                    "扁平键 report_flat_required / measurements.goal_metrics。",
            "bar_changed": False,
            "report_flat_keys": {q: [c.key for c in UG.UPGRADE_SPECS[q].criteria]
                                 for q in qids if q in UG.UPGRADE_SPECS},
        },
        "volume_dual_sentence": {
            "measurement": "升档轮目标达成=R2 测量口径：题面声明的科学目标须达成，"
                           "宿主只定义测量协议与阈值（目标从题面自取，不由宿主发明）",
            "product": "不改用户已批的 Track 2 产品完成口径：答案文档仍按「实证+如实边界」产出",
            "self_report": "校准轮按 actor 自报读数判主目标，基线复算为准（design 七项 1）",
        },
        "verification_freeze": QS.verification_freeze(),
        "efficiency_freeze": QS.efficiency_freeze(),
        "upgrade_goals": {q: {
            "goal_quote": UG.UPGRADE_SPECS[q].goal_quote,
            "boundary": UG.UPGRADE_SPECS[q].boundary,
            "criteria": [{"key": c.key, "op": c.op, "threshold": c.threshold,
                          "unit": c.unit, "basis": c.basis}
                         for c in UG.UPGRADE_SPECS[q].criteria],
            "robustness_criteria": [{"key": c.key, "op": c.op, "threshold": c.threshold,
                                     "unit": c.unit, "basis": c.basis}
                                    for c in UG.UPGRADE_SPECS[q].robustness_criteria],
            "measurement_protocol": UG.UPGRADE_SPECS[q].measurement_protocol,
        } for q in qids if q in UG.UPGRADE_SPECS},
        "q11_rubric": UG.Q11_RUBRIC,
        "validation_problems": problems,
    }
    doc["sha256"] = hashlib.sha256(
        json.dumps(doc, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return doc


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="S2-B2 升档轮预注册冻结件")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    doc = build()
    if doc["validation_problems"]:
        print("VALIDATION FAIL:", json.dumps(doc["validation_problems"], ensure_ascii=False))
        return 2
    out = args.out or (rsi_s2b2_campaign_prereg_dir() / "upgrade_round.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out}  sha256={doc['sha256'][:16]}…  n_questions={len(doc['questions'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
