#!/usr/bin/env python3
"""T2-5 流体问答闭环（S2g 独立预注册）：宿主参考正控 + 一次 actor 答案报告 + 验收。

角色：``fluid_dynamics`` / ``rigid_fluid_coupling`` / ``coupling_efficiency``。
证据落 ``rsi_s2g/evidence/T2-5/``，会话账落 2916 会话面；不写 KB、不 push。

前置：**S2g LOCK 必须已双签**（``scripts/track/lock_s2g.py verify`` rc=0）——
本脚本在开容器前先验签，未双签直接拒绝（fail-closed）。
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
                                               rsi_s2g_evidence_root,
                                               rsi_s2g_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from orchestrator.track import fluid_study as F  # noqa: E402
from orchestrator.track.session_runner import (TrackContainer,  # noqa: E402
                                               TrackSessionRunner)
from scripts.track import lock_s2g as LOCK  # noqa: E402
from scripts.track.lock_s2f import record_module_anchors  # noqa: E402

ROLES = ("fluid_dynamics", "rigid_fluid_coupling", "coupling_efficiency")
SESSION_CAP = 48
TASK_ID = "T2-5"

_OUTPUT_CONTRACT = {
    "format": "response.json",
    "fields": {
        "subquestions": [{"id": "SQ1..SQ4", "answered": "bool",
                          "answer_ref": "report.md#锚点（answered=true 必填）",
                          "boundary_reason": "本子问边界（answered=false 必填）"}],
        "claims": [{"role": "<必需角色>", "ref": "report.md#锚点"}],
        "boundaries": "无法实证的边界（必须写）",
    },
    "rule": "answer_ref / boundary_reason 必须指向**本子问**；空串或缺失按未答处理",
}


def _host_claims(out: dict, sha: str) -> "list[dict]":
    rerun = out.get("independent_rerun") or {}
    mapping = {
        "fluid_dynamics": "study:fluid_dynamics",
        "rigid_fluid_coupling": "study:rigid_fluid_coupling",
        "coupling_efficiency": "study:performance",
    }
    claims = []
    for role in ROLES:
        key = mapping[role]
        blk = out["studies"][key]
        claims.append({
            "id": role, "role": role, "verdict": blk.get("verdict"),
            "verdict_source": "host", "research_ok": True,
            "evidence": {"report_sha256": sha, "study_key": key,
                         "estimate": blk.get("estimate"),
                         "ci": blk.get("ci"),
                         "independent_rerun": {"ok": bool(rerun.get("ok")),
                                               "n_diffs": rerun.get("n_diffs")}},
        })
    return claims


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T2-5 流体问答闭环（S2g）")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--regenerate-study", action="store_true",
                    help="重跑宿主参考正控（默认复用已有 fluid_study.json）")
    args = ap.parse_args(argv)

    lock = LOCK.verify()
    if not lock["ok"]:
        print(json.dumps({"refused": "S2G_LOCK_NOT_DOUBLE_SIGNED",
                          "problems": lock["problems"]}, ensure_ascii=False))
        return 3

    root = ensure_private_dir(rsi_s2g_evidence_root() / TASK_ID, mode=0o700)
    if (root / "loop_result.json").is_file() and not args.force:
        print(json.dumps({"skip": "exists"}))
        return 0

    hp = root / "host" / "fluid_study.json"
    hp.parent.mkdir(parents=True, exist_ok=True)
    if args.regenerate_study or not hp.is_file():
        out = F.full_study()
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
    record_module_anchors([Path(REPO / "orchestrator/track/fluid_study.py"),
                           Path(REPO / "scripts/track/run_fluid.py")],
                          root / "module_anchors.json")

    c = TrackContainer(name="simpraxis-s2g-T2-5", project_root=root).up()
    try:
        led = SessionLedger(rsi_s2g_sessions_dir() / "sessions.jsonl",
                            hard_cap_sessions=SESSION_CAP)
        runner = TrackSessionRunner(container=c, ledger=led)
        req = {
            "task": {"task_id": TASK_ID,
                     "title": "厨房倒水：仿真中引入流体动力学（SPH/PBD）并与刚体动力学高效耦合"},
            "phase": "answer",
            "host_role_evidence": claims,
            "host_study": {
                "scenario": out["scenario"],
                "studies": {k: {kk: vv for kk, vv in v.items()
                                if kk in ("metric", "estimate", "ci", "verdict",
                                          "delta", "per_level", "median_realtime_ratio",
                                          "median_steps_per_s", "n_particles")}
                            for k, v in out["studies"].items()},
                "environment": out["environment"],
            },
            "output_contract": _OUTPUT_CONTRACT,
            "instruction": (
                "写 report.md 回答题面：①如何在仿真中引入流体动力学（SPH 或 PBD）——"
                "说明求解器选择、粒子/步长参数、稳定性与守恒处理；②如何与机器人刚体动力学"
                "高效耦合——说明耦合方式（双向力/冲量）、时间步同步、接触处理与性能边界；"
                "③厨房倒水任务如何落地与验收。**必须引用宿主实证数据**（前沿推进、"
                "刚体耦合位移、两路对照与灵敏度锚点、实时比），不得把宿主未测量的量写成实测；"
                "宿主实测场景是「溃坝液柱+刚性桨」的**流体-刚体耦合最小实证**，"
                "不是人形机器人厨房倒水全任务——后者必须写成边界；"
                "coupling_efficiency 是描述性 MEASURED（报中位数/粒子数/机型/计时口径），"
                "宿主实测实时比 <1（慢于实时），不得宣称实时或高效。同时写 response.json 按 "
                "output_contract 逐子问给 answer_ref 或 boundary_reason。"),
            "required_roles": list(ROLES),
        }
        res = runner.run(touchpoint="write_answer",
                         session_dir=root / "sessions" / "write_answer-01", request=req)
        resp = res.get("response") or {}
        pack = root / "pack"
        pack.mkdir(exist_ok=True)
        for n in ("report.md", "response.json"):
            s = root / "sessions" / "write_answer-01" / n
            if s.is_file():
                shutil.copy2(s, pack / n)
        ev = A.question_evidence(task_id=TASK_ID,
                                 subquestions=resp.get("subquestions") or [],
                                 claims=claims,
                                 boundaries=str(resp.get("boundaries") or ""))
        # 负控面：两路对照都必须 SUPPORTED 才算 NC 成立；CI 取亚阈扰动那条
        # （无流体那条是零点恒等、CI 退化，只作「有流体才有位移」的存在性对照）
        ncblk = out["studies"]["study:negative_control"]
        nc_ok = all(ncblk[k]["verdict"] == "SUPPORTED"
                    for k in ("no_fluid", "subthreshold_load_perturbation"))
        ev["negative_control"] = {
            "verdict": "SUPPORTED" if nc_ok else "REFUTED",
            "ci": ncblk["subthreshold_load_perturbation"]["ci"],
            "controls": {"no_fluid": ncblk["no_fluid"]["verdict"],
                         "subthreshold_load_perturbation":
                             ncblk["subthreshold_load_perturbation"]["verdict"]},
        }
        v = A.accept_question(ev, require_negative_control=True,
                              required_claim_roles=ROLES)
        loop = {"task_id": TASK_ID, "state": "DONE" if v.accepted else "FAILED",
                "sessions": 1, "repairs": 0, "assisted": False,
                "first_failure": None if v.accepted else v.reasons[0],
                "claims": claims, "acceptance": v.to_dict()}
        (root / "loop_result.json").write_text(
            json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (root / "review_evidence.json").write_text(json.dumps({
            "role_evidence": {cl["role"]: {"verdict": cl["verdict"],
                                           "evidence": cl["evidence"]} for cl in claims},
            "environment": out["environment"],
            "repro_commands": [
                "python -m orchestrator.track.fluid_study --out host/fluid_study.json",
                "python scripts/track/run_fluid.py --regenerate-study"],
            "note": "宿主参考正控证据（T2-5，S2g 新实例）；不含世界真值/私有面"},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"state": loop["state"], "reasons": list(v.reasons)},
                         ensure_ascii=False))
        return 0 if v.accepted else 2
    finally:
        c.down()


if __name__ == "__main__":
    raise SystemExit(main())
