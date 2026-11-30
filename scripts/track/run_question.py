#!/usr/bin/env python3
"""Track 2 首批执行器：T2-6 触觉传感器（Gate1 → 拆解 → 宿主实证 → 写答案 → Gate2）。

流程按 ``QuestionLoop``（R0–R4）+ 本脚本的宿主回调：

* R0 actor ``decompose_question``：子问清单 + 可检验主张（命题/指标）；
* R1 宿主可登记性：指标必须在 ``minimal_study`` 的实测面
  （``peak_touch_force_n`` / ``steady_force_rel_error``），命题必须合法；
* R2 宿主实证：``orchestrator.track.minimal_study`` 跑 MuJoCo 触觉配对实验
  （32 次 mj_step 运行）并按公开量表判词 + 独立复跑（n_diffs）；
* R3 actor ``write_answer``：按宿主判词写 report.md（不得编造）；
* R4 宿主验收（``accept_question``）→ Gate2 记录 → 交付件落 workroot（不写 KB/push）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_s2e_first_batch_dir  # noqa: E402
from orchestrator.hk.study_gate1_cards import build_goal_card  # noqa: E402
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.rsi_r1 import rubric as R  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import minimal_study as MS  # noqa: E402
from orchestrator.track.engineering_loop import TrackTask  # noqa: E402
from orchestrator.track.question_loop import QuestionLoop  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from scripts.track.run_engineering import EngineeringExecutor  # noqa: E402

QUESTION = (
    "硬件团队计划采购一款新型的高分辨率触觉传感器，要求你在仿真中先验证其对抓取算法的提升。"
    "你如何从零开始在仿真中建模这种触觉反馈（包括法向力和剪切力分布）？")
T2 = {
    "task_id": "T2-6", "slug": "tactile_sensor", "track": 2,
    "title": "触觉传感器仿真建模（法向力实证 / 剪切力设计）",
    "official_sample": QUESTION, "hidden_variant": "宿主配对实验（actor 不可见）",
    "budget_sessions": 20, "max_repairs": 3,
}
REGISTRABLE = {"peak_touch_force_n": "c1_peak_increase",
               "steady_force_rel_error": "c2_steady_equivalent"}
#: 指标 → 证据角色（S2f：证据以 study:<role> 命名，actor id 只作引用）
# 两个指标都是**法向**量（峰值力/稳态相对误差）；剪切角色只由 S2f 的
# tactile_shear_study 提供，legacy 两指标路径不产生 shear_force。
ROLE_BY_METRIC = {"peak_touch_force_n": "normal_force",
                  "steady_force_rel_error": "normal_force"}


class QuestionExecutor(EngineeringExecutor):
    """复用容器/会话/打包骨架；R2 换成本地最小研究。"""

    def __init__(self, *, workroot: Path, session_cap: int = 20) -> None:
        super().__init__(workroot=workroot, session_cap=session_cap, task=T2)
        self.study: "dict[str, Any] | None" = None
        self.study_path = workroot / "host" / "tactile_study.json"

    def touchpoint(self, name: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        req = dict(request)
        if name == "write_answer" and self.study:
            req["host_negative_control"] = self.study.get("negative_control")
        return super().touchpoint(name, req)

    def claim_registrable(self, claim: Mapping[str, Any]) -> "tuple[bool, str]":
        metric = str(claim.get("metric") or "")
        prop = str(claim.get("proposition") or "")
        ok = metric in REGISTRABLE and prop in R.ALL_PROPOSITIONS
        return (ok, metric)

    def research(self, claim: Mapping[str, Any]) -> Mapping[str, Any]:
        if self.study is None:
            self.study = MS.full_study()
            self.study_path.parent.mkdir(parents=True, exist_ok=True)
            self.study_path.write_text(json.dumps(self.study, ensure_ascii=False,
                                                 indent=2, default=str) + "\n",
                                       encoding="utf-8")
        metric = str(claim.get("metric"))
        series = (self.study.get("metric_series") or {}).get(metric)
        if not series:
            return {"ok": False, "reason": "METRIC_UNSUPPORTED"}
        # 宿主按**主张者自己的命题**判词（数据同源、命题自选）——不要求猜中宿主命题
        from decimal import Decimal
        verdict = R.judge_proposition(str(claim.get("proposition")),
                                      Decimal(str(series["delta"])),
                                      Decimal(str(series["ci"][0])),
                                      Decimal(str(series["ci"][1])))
        return {"ok": True, "verdict": verdict, "verdict_source": "host",
                "study_key": f"study:{ROLE_BY_METRIC.get(metric, metric)}",
                "evidence": {"report_sha256": hashlib.sha256(
                    self.study_path.read_bytes()).hexdigest(),
                    "study_metric": metric,
                    "estimate": series["estimate"], "ci": series["ci"],
                    "delta": series["delta"],
                    "independent_rerun": self.study["independent_rerun"]}}

    def answer_evidence(self, hypothesis: Mapping[str, Any]) -> Mapping[str, Any]:
        assert self.last_session_dir is not None
        resp_path = self.last_session_dir / "response.json"
        resp = json.loads(resp_path.read_text(encoding="utf-8")) if resp_path.is_file() else {}
        claims = []
        for row in hypothesis.get("claims", []):
            # 只有宿主审计通过的主张才进验收面；被剔除/不可登记的主张如实归边界
            if not row.get("research_ok") or row.get("verdict_source") != "host":
                continue
            claims.append({"id": row["id"], "role": row.get("role", ""),
                           "verdict": row["verdict"],
                           "verdict_source": row["verdict_source"],
                           "evidence": row["evidence"]})
        ev = A.question_evidence(
            task_id="T2-6", subquestions=resp.get("subquestions") or [],
            claims=claims, boundaries=str(resp.get("boundaries") or ""))
        if self.study:
            ev["negative_control"] = self.study.get("negative_control") or {}
        return ev


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Track 2 首批执行器（T2-6 触觉）")
    ap.add_argument("--workroot", default="")
    ap.add_argument("--session-cap", type=int, default=20)
    args = ap.parse_args(argv)
    workroot = Path(args.workroot) if args.workroot else \
        (rsi_s2e_first_batch_dir() / "T2-6")
    workroot.mkdir(parents=True, exist_ok=True)
    ex = QuestionExecutor(workroot=workroot, session_cap=args.session_cap)
    ex.container.up()
    try:
        card = build_goal_card(
            title=f"S2e 首批 T2-6：{T2['title']}",
            stages=[{"stage_id": "T2-6", "goal": QUESTION,
                     "budget": f"≤{T2['budget_sessions']} 工作会话",
                     "depends_on": [],
                     "stop_rules": "验收不过 2 次修复即诚实结案；剪切力如实写边界"}],
            notes=["法向力：宿主配对实验实证；剪切力：设计 + 边界", "交付件不写 KB/push"])
        ex.gate(phase="gate1", payload=card)
        loop = QuestionLoop(ex.task, touchpoint=ex.touchpoint,
                            claim_registrable_fn=ex.claim_registrable,
                            research_fn=ex.research,
                            evidence_fn=ex.answer_evidence,
                            accept_fn=lambda e, **kw: A.accept_question(
                                e, require_negative_control=True, **kw))
        result = loop.run()
        if ex.study is not None:
            (workroot / "host" / "tactile_study.json").write_text(
                json.dumps(ex.study, ensure_ascii=False, indent=2, default=str) + "\n",
                encoding="utf-8")
            (workroot / "review_evidence.json").write_text(json.dumps({
                # 只发布「指标序列 + 阴性对照 + 样本量」；**不发布**宿主 study 的
                # claim 名（与 actor 主张 id 同名会被误读为矛盾）。
                "metric_series": ex.study.get("metric_series"),
                "negative_control": ex.study.get("negative_control"),
                "n_blocks": 8,
                "environment": {"engine": "mujoco 3.15.0", "model": "touch site on rigid pad"},
                "independent_rerun": ex.study["independent_rerun"],
                "note": "宿主实证证据（T2）；无私有真值面"}, ensure_ascii=False,
                indent=2) + "\n", encoding="utf-8")
        (workroot / "loop_result.json").write_text(
            json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        if result.state == "DONE":
            assert ex.last_session_dir is not None
            pack = workroot / "pack"
            pack.mkdir(exist_ok=True)
            for name in ("report.md", "response.json"):
                src = ex.last_session_dir / name
                if src.is_file():
                    shutil.copy2(src, pack / name)
            if ex.study_path.is_file():
                shutil.copy2(ex.study_path, pack / "tactile_study.json")
            ex.gate(phase="gate2", payload={"acceptance": result.acceptance,
                                            "pack": str(pack)})
        summary = {"state": result.state, "sessions": result.sessions,
                   "repairs": result.repairs, "assisted": result.assisted,
                   "first_failure": result.first_failure,
                   "acceptance": result.acceptance, "workroot": str(workroot)}
        (workroot / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False))
        return 0 if result.state == "DONE" else 2
    finally:
        ex.container.down()


if __name__ == "__main__":
    raise SystemExit(main())
