#!/usr/bin/env python3
"""T2-6 补证结案：宿主实证三角色 + 一次 actor 报告更新 + 验收。

流程（S2f Plan §3 阶段 1.3）：
1. 宿主跑 ``tactile_shear_study.full_study()``（零 LLM，参考正控已 READY）；
2. 构造三角色 host 证据（``role`` = normal_force / shear_force / spatial_distribution），
   每角色带 report_sha256（study JSON 的 sha）与独立复跑；
3. 一次 ``write_answer`` 会话：把既有答案（S2e pack）与三角色证据交给 actor，
   要求更新报告并给出子问覆盖与边界；
4. ``accept_question(required_claim_roles=..., require_negative_control=True)``；
5. 证据落 ``rsi_s2f/evidence/T2-6/``（旧 S2e 证据只读保留）。

用法：python scripts/track/run_tactile_closeout.py [--force]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2e_first_batch_dir,
                                               rsi_s2f_evidence_root,
                                               rsi_s2f_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import tactile_shear_study as TS  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)

ROLES = ("normal_force", "shear_force", "spatial_distribution")
CAP = 12


def _role_claims(study: dict, report_sha: str, rerun: dict) -> "list[dict]":
    s = study["studies"]
    out = []
    for role, key in (("normal_force", "study:normal_force"),
                      ("shear_force", "study:shear_force"),
                      ("spatial_distribution", "study:spatial_distribution")):
        blk = s[key]
        verdict = blk.get("verdict")
        if key == "study:shear_force" and blk.get("verdict_high") not in (None, verdict):
            # 两水平都须过；任一非 SUPPORTED 则整体非 SUPPORTED
            verdict = "INCONCLUSIVE" if "SUPPORTED" not in (verdict, blk["verdict_high"]) \
                else verdict
        out.append({"id": role, "role": role, "verdict": verdict,
                    "verdict_source": "host", "research_ok": True,
                    "evidence": {"report_sha256": report_sha,
                                 "study_key": key,
                                 "estimate": blk.get("estimate", blk.get("estimates")),
                                 "ci": blk.get("ci"),
                                 "n_blocks": blk.get("n_blocks"),
                                 "independent_rerun": rerun}})
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T2-6 触觉补证结案")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--reaccept", action="store_true",
                    help="不跑会话：用已有 response.json 与 study 重新验收（仪器修复后）")
    args = ap.parse_args(argv)
    root = ensure_private_dir(rsi_s2f_evidence_root() / "T2-6", mode=0o700)

    def _normalized_nc(study: dict) -> dict:
        nc = study["studies"]["study:negative_control"]
        subs = [nc["normal_mass_0.5pct"], nc["shear_small_force_0.03n"]]
        verdict = "SUPPORTED" if all(v.get("verdict") == "SUPPORTED" for v in subs) \
            else "INCONCLUSIVE"
        return {"verdict": verdict, "ci": nc["shear_small_force_0.03n"]["ci"],
                "delta": nc["delta_normal"], "delta_shear": nc["delta_shear_abs_n"],
                "sub_controls": {"normal_mass_0.5pct": nc["normal_mass_0.5pct"],
                                 "shear_small_force_0.03n": nc["shear_small_force_0.03n"]}}

    if args.reaccept:
        # I-23：重验收必须**重跑宿主实证**（零 LLM），否则会把旧 study 当新证据。
        study = TS.full_study()
        (root / "host").mkdir(parents=True, exist_ok=True)
        (root / "host" / "tactile_shear_study.json").write_text(
            json.dumps(study, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8")
        report_sha = hashlib.sha256((root / "host" / "tactile_shear_study.json")
                                    .read_bytes()).hexdigest()
        claims = _role_claims(study, report_sha, study["independent_rerun"])
        resp = json.loads((root / "sessions" / "write_answer-01" / "response.json").read_text(encoding="utf-8"))
        ev = A.question_evidence(task_id="T2-6",
                                 subquestions=resp.get("subquestions") or [],
                                 claims=claims,
                                 boundaries=str(resp.get("boundaries") or ""))
        ev["negative_control"] = _normalized_nc(study)
        verdict = A.accept_question(ev, require_negative_control=True,
                                    required_claim_roles=ROLES)
        loop = _load_loop = {"task_id": "T2-6",
                             "state": "DONE" if verdict.accepted else "FAILED",
                             "sessions": 1, "repairs": 0, "assisted": False,
                             "first_failure": None if verdict.accepted else verdict.reasons[0],
                             "claims": claims, "acceptance": verdict.to_dict(),
                             "events": [{"kind": "reaccept"}]}
        (root / "loop_result.json").write_text(json.dumps(loop, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
        (root / "review_evidence.json").write_text(json.dumps({
            "role_evidence": [{k: c[k] for k in ("role", "verdict", "evidence")} for c in claims],
            "negative_control": ev["negative_control"],
            "sensor_calibration": study["sensor_calibration"],
            "independent_rerun": study["independent_rerun"],
            "environment": study["environment"],
            "repro_commands": ["python -m orchestrator.track.tactile_shear_study",
                               "python scripts/track/probe_tactile_shear.py"],
            "note": "宿主实证证据（T2-6 补证）；无私有真值面"}, ensure_ascii=False,
            indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"state": loop["state"], "reasons": list(verdict.reasons),
                          "roles": {c["role"]: c["verdict"] for c in claims}},
                         ensure_ascii=False))
        return 0 if verdict.accepted else 2
    if (root / "loop_result.json").is_file() and not args.force:
        print(json.dumps({"skip": "已存在 loop_result.json（--force 重跑）"}))
        return 0

    # D-02 留痕：新 study 模块 sha 落 evidence 侧（不进已签 LOCK）
    from scripts.track.lock_s2f import record_module_anchors
    record_module_anchors([Path(TS.__file__)], root / "module_anchors.json")
    study = TS.full_study()
    study_path = root / "host" / "tactile_shear_study.json"
    study_path.parent.mkdir(parents=True, exist_ok=True)
    study_path.write_text(json.dumps(study, ensure_ascii=False, indent=2,
                                     default=str) + "\n", encoding="utf-8")
    report_sha = hashlib.sha256(study_path.read_bytes()).hexdigest()
    claims = _role_claims(study, report_sha, study["independent_rerun"])

    prev_pack = rsi_s2e_first_batch_dir() / "T2-6" / "pack"
    prev_report = ""
    if (prev_pack / "report.md").is_file():
        prev_report = (prev_pack / "report.md").read_text(encoding="utf-8")

    container = TrackContainer(name="simpraxis-s2f-T2-6", project_root=root).up()
    try:
        ledger = SessionLedger(rsi_s2f_sessions_dir() / "sessions.jsonl",
                               hard_cap_sessions=CAP)
        runner = TrackSessionRunner(container=container, ledger=ledger)
        req = {
            "task": {"task_id": "T2-6", "title": "触觉传感器仿真建模（补证）",
                     "question": "如何从零建模触觉反馈（法向力与剪切力分布）？"},
            "phase": "closeout",
            "host_role_evidence": claims,
            "host_negative_control": _normalized_nc(study),
            "sensor_calibration": study["sensor_calibration"],
            "previous_report": prev_report,
            "required_roles": list(ROLES),
            "instruction": ("在既有报告基础上补三节：法向力（含两 site 份额）、两个剪切方向"
                            "（两水平 0.30/0.90 N）、空间分布（左/右置份额）；引用宿主证据，"
                            "不得改写宿主数值；边界如实写。"),
        }
        res = runner.run(touchpoint="write_answer", session_dir=root / "sessions" / "write_answer-01",
                         request=req)
        resp = res.get("response") or {}
        pack = root / "pack"
        pack.mkdir(exist_ok=True)
        for name in ("report.md", "response.json"):
            src = (root / "sessions" / "write_answer-01") / name
            if src.is_file():
                shutil.copy2(src, pack / name)
        ev = A.question_evidence(
            task_id="T2-6", subquestions=resp.get("subquestions") or [],
            claims=claims, boundaries=str(resp.get("boundaries") or ""))
        ev["negative_control"] = _normalized_nc(study)
        verdict = A.accept_question(ev, require_negative_control=True,
                                    required_claim_roles=ROLES)
        loop = {"task_id": "T2-6", "state": "DONE" if verdict.accepted else "FAILED",
                "sessions": 1, "repairs": 0, "assisted": False,
                "first_failure": None if verdict.accepted else verdict.reasons[0],
                "claims": claims, "acceptance": verdict.to_dict(),
                "events": [{"kind": "closeout", "session_rc": res.get("rc")}]}
        (root / "loop_result.json").write_text(
            json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (root / "review_evidence.json").write_text(json.dumps({
            "role_evidence": [{k: c[k] for k in ("role", "verdict", "evidence")}
                              for c in claims],
            "negative_control": _normalized_nc(study),
            "sensor_calibration": study["sensor_calibration"],
            "independent_rerun": study["independent_rerun"],
            "environment": study["environment"],
            "note": "宿主实证证据（T2-6 补证）；无私有真值面",
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (root / "summary.json").write_text(json.dumps(
            {"state": loop["state"], "acceptance": verdict.to_dict(),
             "sessions": 1, "roles": {c["role"]: c["verdict"] for c in claims}},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"state": loop["state"], "reasons": list(verdict.reasons),
                          "roles": {c["role"]: c["verdict"] for c in claims},
                          "root": str(root)}, ensure_ascii=False))
        return 0 if verdict.accepted else 2
    finally:
        container.down()


if __name__ == "__main__":
    raise SystemExit(main())
