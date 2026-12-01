#!/usr/bin/env python3
"""T2-3 软体问答闭环（S2f 预注册）：宿主软体垂坠实证 + 一次 actor 报告 + 验收。

角色：``deformation_validity`` / ``realtime_performance``（S2f LOCK REQUIRED_ROLES）。
证据落 ``rsi_s2f/evidence/T2-3/``，会话账落 2915 会话面；不写 KB、不 push。

前置：S2f LOCK 必须双签（``scripts/track/lock_s2f.py verify`` rc=0），否则拒绝。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (ensure_private_dir,  # noqa: E402
                                               rsi_s2f_evidence_root,
                                               rsi_s2f_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import soft_body_study as S  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from scripts.track import lock_s2f as LOCK  # noqa: E402
from scripts.track.lock_s2f import record_module_anchors  # noqa: E402

ROLES = ("deformation_validity", "realtime_performance")
SESSION_CAP = 10            # S2f §6 段 2 会话帽
TASK_ID = "T2-3"

_OUTPUT_CONTRACT = {
    "format": "response.json",
    "subquestion_ids": {
        "SQ1": "如何搭建兼顾实时性与形变物理真实性的软体仿真 pipeline（引擎/材料模型/参数）",
        "SQ2": "形变真实性如何验证（与宿主实证的对应关系、可接受判据）",
        "SQ3": "实时性如何验证（单步耗时、顶点数、规模化趋势、可外推边界）",
        "SQ4": "柔性物体操作（折衣、捏海绵）如何落地与验收，以及未验证边界",
    },
    "fields": {
        "subquestions": [{"id": "SQ1..SQ4", "answered": "bool",
                          "answer_ref": ("report.md#锚点（**任何情况都必填**："
                                         "answered=true 指向答案节；answered=false "
                                         "指向报告里写该子问边界的那一节）"),
                          "boundary_reason": "本子问边界（answered=false 时必填）"}],
        "claims": [{"role": "<必需角色>", "ref": "report.md#锚点"}],
        "boundaries": "无法实证的边界（全局文本，必填）",
    },
    "claims_note": ("claims 只需按 deformation_validity / realtime_performance 两个角色"
                    "给出 report 锚点作交叉引用；**判词以宿主证据为准**，不得自报结论"),
    "boundaries_note": ("boundaries 是全局字符串且必填；若宿主证据里有任何 INCONCLUSIVE "
                        "的主张，必须在该文本中写出其主张 id"),
    "negative_control_note": ("阴性对照是 +2% 重力的亚阈扰动（下沉差必须落在 5 mm 等效带内）；"
                              "+50% 重力锚点用于证明该等效带不空虚"),
    "rule": ("acceptance 的覆盖判定：answer_ref 为空 → 该子问**一律**按未答处理"
             "（Q_SUBQUESTION_UNANSWERED），无论 answered 真假；answered=false 时还需"
             "非空 boundary_reason。"),
}


def _host_study_payload(out: dict) -> dict:
    return {"scenario": out["scenario"], "studies": out["studies"],
            "environment": out["environment"]}


def _host_claims(out: dict, sha: str) -> "list[dict]":
    rerun = out.get("independent_rerun") or {}
    mapping = {"deformation_validity": "study:deformation_validity",
               "realtime_performance": "study:realtime_performance"}
    claims = []
    for role in ROLES:
        blk = out["studies"][mapping[role]]
        claims.append({
            "id": role, "role": role, "verdict": blk.get("verdict"),
            "verdict_source": "host", "research_ok": True,
            "evidence": {"report_sha256": sha, "study_key": mapping[role],
                         "estimate": blk.get("estimate"), "ci": blk.get("ci"),
                         "independent_rerun": {"ok": bool(rerun.get("ok")),
                                               "n_diffs": rerun.get("n_diffs")}},
        })
    return claims


def _write_review_evidence(root: Path, out: dict, claims: "list[dict]") -> Path:
    studies = out["studies"]
    path = root / "review_evidence.json"
    path.write_text(json.dumps({
        "role_evidence": {cl["role"]: {"verdict": cl["verdict"],
                                       "evidence": cl["evidence"]} for cl in claims},
        "host_studies": studies,
        "readings": {
            "deformation": ("垂坠构型：窄台托软壳，下沉由刚度×重力决定。"
                            f"低载 {studies['study:deformation_validity']['estimate']:.4f} m "
                            f"CI {studies['study:deformation_validity']['ci']}；"
                            f"高载 {studies['study:deformation_validity']['estimate_high']:.4f} m。"
                            f"两水平差 {studies['study:levels_distinguishable']['estimate']:.4f} m"
                            f"（δ=0.005）。"),
            "negative_control": (f"+2% 重力亚阈扰动：{studies['study:negative_control']['estimate']:.6f} m"
                                 f" CI {studies['study:negative_control']['ci']}"
                                 f"（非退化={studies['study:negative_control']['non_degenerate']}）；"
                                 f"+50% 锚点 {studies['study:sensitivity_calibration']['estimate']:.4f} m。"),
            "performance": ("逐步计时中位数；描述性 MEASURED，不冒充实时。"
                            f"median_step_s={studies['study:realtime_performance']['median_step_s']}，"
                            f"顶点数 {studies['study:realtime_performance']['n_vertices']}。"),
        },
        "environment": out["environment"],
        "repro_commands": ["python -m orchestrator.track.soft_body_study --out host/soft_body_study.json"],
        "note": "宿主软体实证（T2-3，垂坠重设计）；不含世界真值/私有面",
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T2-3 软体问答闭环（S2f）")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--regenerate-study", action="store_true")
    ap.add_argument("--rewrite-evidence", action="store_true")
    ap.add_argument("--blocks", type=int, default=S.NB)
    args = ap.parse_args(argv)

    lock = LOCK.verify()
    if not lock["ok"]:
        print(json.dumps({"refused": "S2F_LOCK_NOT_DOUBLE_SIGNED",
                          "problems": lock["problems"]}, ensure_ascii=False))
        return 3

    root = ensure_private_dir(rsi_s2f_evidence_root() / TASK_ID, mode=0o700)
    if args.rewrite_evidence:
        loop = json.loads((root / "loop_result.json").read_text(encoding="utf-8"))
        host = json.loads((root / "host" / "soft_body_study.json").read_text(encoding="utf-8"))
        print(json.dumps({"rewritten": str(_write_review_evidence(root, host,
                                                                  loop.get("claims") or []))}))
        return 0
    if (root / "loop_result.json").is_file() and not args.force:
        print(json.dumps({"skip": "exists"}))
        return 0

    hp = root / "host" / "soft_body_study.json"
    hp.parent.mkdir(parents=True, exist_ok=True)
    if args.regenerate_study or not hp.is_file():
        out = S.full_study(nb=args.blocks)
        hp.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    else:
        out = json.loads(hp.read_text(encoding="utf-8"))
    sha = hashlib.sha256(hp.read_bytes()).hexdigest()
    if not out.get("design_ready"):
        print(json.dumps({"refused": "DESIGN_NOT_READY",
                          "gap": out.get("gap_if_not_ready")}, ensure_ascii=False))
        return 3

    claims = _host_claims(out, sha)
    record_module_anchors([Path(REPO / "orchestrator/track/soft_body_study.py"),
                           Path(REPO / "scripts/track/run_soft.py")],
                          root / "module_anchors.json")

    c = TrackContainer(name="simpraxis-s2f-T2-3", project_root=root).up()
    try:
        led = SessionLedger(rsi_s2f_sessions_dir() / "sessions.jsonl",
                            hard_cap_sessions=SESSION_CAP)
        runner = TrackSessionRunner(container=c, ledger=led)
        sessions_root = root / "sessions"
        idx = 1
        while (sessions_root / f"write_answer-{idx:02d}").exists():
            idx += 1
        session_dir = sessions_root / f"write_answer-{idx:02d}"
        req = {
            "task": {"task_id": TASK_ID,
                     "title": "柔性物体操作：兼顾实时性与形变真实性的软体仿真 pipeline"},
            "phase": "answer",
            "host_role_evidence": claims,
            "host_study": _host_study_payload(out),
            "output_contract": _OUTPUT_CONTRACT,
            "instruction": (
                "写 report.md 回答四个子问（SQ1–SQ4，见 output_contract."
                "subquestion_ids，response.json 必须逐个给出）："
                "SQ1 软体 pipeline（引擎/MjSpec flex 壳、材料参数 young/thickness、"
                "约束类型）如何搭建；SQ2 形变真实性如何验证（引用宿主垂坠实证：低载/高载"
                "下沉、两水平差、亚阈负控、灵敏度锚点）；SQ3 实时性如何验证"
                "（单步耗时中位数、顶点数、规模化趋势——宿主只测了 144 顶点一档，"
                "不得外推）；SQ4 折衣/捏海绵等任务如何落地与验收（宿主未做，写边界）。"
                "**必须引用宿主实证数据**，不得把宿主未测量的量写成实测；"
                "realtime_performance 是描述性 MEASURED，不得宣称实时；"
                "阴性对照是 +2% 重力的亚阈扰动，+50% 锚点只用于证明等效带不空虚。"
                "同时写 response.json 按 output_contract 逐子问给 answer_ref。"),
            "required_roles": list(ROLES),
        }
        res = runner.run(touchpoint="write_answer", session_dir=session_dir,
                         request=req)
        resp = res.get("response") or {}
        pack = root / "pack"
        pack.mkdir(exist_ok=True)
        for n in ("report.md", "response.json"):
            src = session_dir / n
            if src.is_file():
                shutil.copy2(src, pack / n)
        ev = A.question_evidence(task_id=TASK_ID,
                                 subquestions=resp.get("subquestions") or [],
                                 claims=claims,
                                 boundaries=str(resp.get("boundaries") or ""))
        ncblk = out["studies"]["study:negative_control"]
        ev["negative_control"] = {
            "verdict": ncblk["verdict"], "ci": ncblk["ci"],
            "evidence_control": "+2% gravity subthreshold",
        }
        v = A.accept_question(ev, require_negative_control=True,
                              required_claim_roles=ROLES)
        loop = {"task_id": TASK_ID, "state": "DONE" if v.accepted else "FAILED",
                "sessions": 1, "repairs": 0, "assisted": False,
                "first_failure": None if v.accepted else v.reasons[0],
                "claims": claims, "acceptance": v.to_dict()}
        (root / "loop_result.json").write_text(
            json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _write_review_evidence(root, out, claims)
        print(json.dumps({"state": loop["state"], "reasons": list(v.reasons)},
                         ensure_ascii=False))
        return 0 if v.accepted else 2
    finally:
        c.down()


if __name__ == "__main__":
    raise SystemExit(main())
