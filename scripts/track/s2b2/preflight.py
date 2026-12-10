#!/usr/bin/env python3
"""S2-B2 阶段 0 预检（零 LLM）：把 Stage 0 五项落地状态机判成一页证据。

检查项（对应 AC-01/03/04/19/20 与 §3.0 各项）：
  C1 题库同步：仓库 inputs/tracks/track_2_samples.txt = 11 题；
  C2 验证面：question_specs.validate() 全过（强/中分层 + 隐藏变体 + 可答性）；
  C3 效率三项：efficiency_freeze 齐全、并行 1–4、帧模式合法、max_steps 依据在；
  C4 账套 2922：命名空间构造 + caps 合计=硬帽 + 根隔离 + in_sealed_set；
  C5 触点投影：三阶段 brief 无隐藏键泄漏（AC-09 预演）；
  C6 看门狗：watch_campaign.sh 存在且可执行；
  C7 track_2_answer：模板四段完整、路径两处可解析。

输出：``$rsi_s2b2_root/evidence/stage/preflight.json``（机判 ok=true 才可进阶段 1）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from scripts.track.s2b2 import question_specs as QS  # noqa: E402
from scripts.track.s2b2 import briefs as BR  # noqa: E402
from scripts.track.s2b2 import answers as AN  # noqa: E402
from scripts.track.s2b2 import calibration as CAL  # noqa: E402


def _check_questions_file() -> "dict":
    text = (REPO / "inputs" / "tracks" / "track_2_samples.txt").read_text(encoding="utf-8")
    n = len(BR.load_question_text())
    archived = (REPO / "inputs" / "tracks" / "track_2_samples.six_q_archived.txt").is_file()
    return {"ok": n == 11 and archived, "n_questions": n, "six_q_archived": archived}


def _check_ledger() -> "dict":
    from orchestrator.gateway import quota_ledger as QL
    from orchestrator.common import runtime_paths as RP
    ok = (QL.LEDGER_RSI_S2B2 == 2922
          and sum(QL.RSI_S2B2_TASK_CAPS.values()) == QL.RSI_S2B2_HARD_CAP
          and QL.RSI_S2B2_NAMESPACE.in_sealed_set())
    # 根隔离（在 2922 根上）
    RP.assert_rsi_s2b2_roots_isolated()
    return {"ok": ok, "namespace": QL.LEDGER_RSI_S2B2,
            "hard_cap": QL.RSI_S2B2_HARD_CAP,
            "caps": dict(QL.RSI_S2B2_TASK_CAPS)}


def _check_projection() -> "dict":
    leaked = []
    for qid in QS.QUESTION_SPECS:
        for stage in BR.STAGE_KEYS:
            brief = BR.stage_brief(qid=qid, stage=stage)
            try:
                BR.assert_no_hidden_keys(brief)
            except ValueError as e:  # pragma: no cover - 防御
                leaked.append(f"{qid}/{stage}: {e}")
    return {"ok": not leaked, "leaks": leaked,
            "n_briefs": len(QS.QUESTION_SPECS) * len(BR.STAGE_KEYS)}


def _check_watchdog() -> "dict":
    wd = REPO / "scripts" / "track" / "s2b2" / "watch_campaign.sh"
    ok = wd.is_file() and os.access(wd, os.X_OK)
    return {"ok": ok, "path": str(wd), "executable": os.access(wd, os.X_OK)}


def _check_answers() -> "dict":
    tpl = AN.render_template("Q7", "rl_cicd_gait_diagnosis", 1, "题面")
    problems = AN.validate_answer_md(tpl)
    return {"ok": not problems, "template_sections_ok": not problems,
            "human_root": str(AN.human_answers_root())}


def preflight() -> "dict":
    checks = {
        "C1_question_bank": _check_questions_file(),
        "C2_verification_specs": {"ok": QS.validate() == [], "problems": QS.validate()},
        "C3_efficiency": {"ok": bool(QS.efficiency_freeze()), "n": len(QS.efficiency_freeze())},
        "C4_ledger_2922": _check_ledger(),
        "C5_projection": _check_projection(),
        "C6_watchdog": _check_watchdog(),
        "C7_answers": _check_answers(),
        "C8_calibration_sample": {"ok": CAL.validate_sample() == [],
                                  "problems": CAL.validate_sample(),
                                  "sample": CAL.CALIBRATION_SAMPLE},
    }
    ok = all(c["ok"] for c in checks.values())
    return {"schema": "simpraxis.rsi_s2b2.preflight.v1",
            "stage": 0, "ok": ok, "checks": checks}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-B2 阶段 0 预检")
    ap.add_argument("--report", type=Path, default=None,
                    help="缺省写 $rsi_s2b2_root/evidence/stage/preflight.json")
    args = ap.parse_args(argv)
    rep = preflight()
    if args.report is None:
        from orchestrator.common.runtime_paths import rsi_s2b2_stage_evidence_dir
        args.report = rsi_s2b2_stage_evidence_dir() / "preflight.json"
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": rep["ok"],
                      "checks": {k: v["ok"] for k, v in rep["checks"].items()}},
                     ensure_ascii=False, indent=2))
    print("wrote", args.report)
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
