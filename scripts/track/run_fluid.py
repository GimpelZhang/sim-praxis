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
    "subquestion_ids": {
        "SQ1": "如何引入流体动力学（SPH/PBD 选择、粒子与步长参数、稳定性与守恒处理）",
        "SQ2": "如何与刚体动力学高效耦合（力/冲量、时间步同步、接触处理、性能边界）",
        "SQ3": "性能与效率（实时比、粒子规模、可外推边界）",
        "SQ4": "厨房倒水任务如何落地与验收（部署形态、验收判据、未验证边界）",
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
    "claims_note": ("claims 只需按 fluid_dynamics / rigid_fluid_coupling / "
                    "coupling_efficiency 三个角色给出 report 锚点作交叉引用；"
                    "**判词以宿主证据为准**，不得自报结论"),
    "boundaries_note": ("boundaries 是全局字符串且必填；若宿主证据里有任何 "
                        "INCONCLUSIVE 的主张，必须在该文本中写出其主张 id"),
    "negative_control_note": ("阴性对照只取亚阈扰动（+5% 高度）；无流体场景是 "
                              "manipulation check（结构性零、CI=[0,0]），"
                              "只能写「位移由流体引起」，不得当等效证据"),
    "rule": ("acceptance 的覆盖判定：answer_ref 为空 → 该子问**一律**按未答处理"
             "（Q_SUBQUESTION_UNANSWERED），无论 answered 真假；answered=false 时还需"
             "非空 boundary_reason。因此未回答的子问也必须给 answer_ref，指向报告里讨论"
             "该子问边界的那一节。"),
}


def _host_study_payload(out: dict) -> dict:
    """交给 actor 的宿主证据面（I-26：整份 studies 原样，不得用字段白名单投影）。"""
    return {
        "scenario": out["scenario"],
        "studies": out["studies"],
        "reproducibility": out.get("reproducibility"),
        "environment": out["environment"],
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


def _write_review_evidence(root: Path, out: dict, claims: "list[dict]") -> Path:
    """按当前口径重写 review_evidence.json（可由 --rewrite-evidence 单独重算）。"""
    cross = out["studies"].get("study:cross_backend") or {}
    perf = out["studies"].get("study:performance") or {}
    path = root / "review_evidence.json"
    path.write_text(json.dumps({
        "role_evidence": {cl["role"]: {"verdict": cl["verdict"],
                                       "evidence": cl["evidence"]} for cl in claims},
        # 审查者必须看到宿主 studies 的原样结构（I-26 同类风险：只给摘要等于给空证据）
        "host_studies": out["studies"],
        "cross_backend_reading": {
            "robustness_worst_case": (
                "按最坏情况判：任一 seed 的跨后端最大绝对偏移 1.85 mm **小于**"
                "配对差的 δ（5 mm），也小于亚阈对照的余量（2.735 mm）；"
                "配对差 CI 下界到 δ 还有 15.0 mm，单点后端偏差不可能翻转判词；"
                "+50% 灵敏度锚点余量只有 0.47 mm（< 单点后端偏差），"
                "已如实标为临界——其判词一致性由 8 seed 的 CI 保证，不外推到单 seed。"
                "即：鲁棒性来自余量，而不是来自偏移碰巧抵消。"),
            "summary": ("GPU 后端在绝对位移上相对 CPU 有约 1e-4 m 量级的小偏移，"
                        "另有一个单点离群：低载+高载 16 值均值 −2.013e-5 m、"
                        "中位 −1.233e-6 m、min −1.849e-3、max +7.913e-4；"
                        "seed 0 高载单点 −1.849 mm（同 seed 低载仅 +8.8e-8），"
                        "剔除该单点后其余 15 值合计 +1.527 mm、均值 +1.018e-4 m"
                        "——不能称为「非系统偏移」，偏移小且量级约 1e-4 m。"
                        "配对差仍小（GPU−CPU = −3.7e-5 m）是高/低载同 seed 偏移部分抵消"
                        "所致（抵消只是抵消，不是结论成立的条件——见 robustness_worst_case）；"
                        "亚阈 +2.3e-4、灵敏度 +1.1e-4；六判词一致。"
                        "性能量是在 GPU 后端上测的。完整逐 seed 带符号 Δdx 表见分析文件。"),
            "analysis_file": str(root / "host" / "cross_backend_analysis.json"),
            "near_tolerance": cross.get("near_tolerance"),
            "delta_margins": cross.get("delta_margins"),
        },
        "sensitivity_reading": {
            "primary": ("灵敏度主要由两水平主对比支撑：high−low = 21.15 mm，"
                        "δ=5 mm，远超阈值"),
            "anchor": ("+50% 高度锚点为 6.02 mm，仅高出 δ 0.47 mm——"
                       "如实表述为接近阈值的检出、余量小；"
                       "说明这套测量对 5–6 mm 量级效应是临界的"),
        },
        "performance_boundaries": {
            "particles": "只测了 1000 / 2000 粒子；此规模已 <1 实时比，规模上去会更慢，不外推",
            "hardware": ("A800-SXM4-40GB 共用卡；实时比范围 0.174–0.354（约 2×），"
                         "性能数为共享环境下实测；事后补充的利用率采样见 "
                         "gpu_timing_env.json（median 0%、max 63%，短场景突发）"),
            "median_gpu": (perf.get("gpu") or {}).get("median_realtime_ratio"),
            "median_cpu": (perf.get("cpu") or {}).get("median_realtime_ratio"),
        },
        "environment": out["environment"],
        "repro_commands": [
            "python -m orchestrator.track.fluid_study --out host/fluid_study.json",
            "python scripts/track/run_fluid.py --regenerate-study"],
        "note": "宿主参考正控证据（T2-5，S2g 新实例）；不含世界真值/私有面",
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="T2-5 流体问答闭环（S2g）")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--regenerate-study", action="store_true",
                    help="重跑宿主参考正控（默认复用已有 fluid_study.json）")
    ap.add_argument("--rewrite-evidence", action="store_true",
                    help="不跑会话，仅按当前口径重算 review_evidence.json")
    args = ap.parse_args(argv)

    lock = LOCK.verify()
    if not lock["ok"]:
        print(json.dumps({"refused": "S2G_LOCK_NOT_DOUBLE_SIGNED",
                          "problems": lock["problems"]}, ensure_ascii=False))
        return 3

    root = ensure_private_dir(rsi_s2g_evidence_root() / TASK_ID, mode=0o700)
    if args.rewrite_evidence:
        loop = json.loads((root / "loop_result.json").read_text(encoding="utf-8"))
        host = json.loads((root / "host" / "fluid_study.json").read_text(encoding="utf-8"))
        path = _write_review_evidence(root, host, loop.get("claims") or [])
        print(json.dumps({"rewritten": str(path)}, ensure_ascii=False))
        return 0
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
        sessions_root = root / "sessions"
        idx = 1
        while (sessions_root / f"write_answer-{idx:02d}").exists():
            idx += 1
        session_dir = sessions_root / f"write_answer-{idx:02d}"
        req = {
            "task": {"task_id": TASK_ID,
                     "title": "厨房倒水：仿真中引入流体动力学（SPH/PBD）并与刚体动力学高效耦合"},
            "phase": "answer",
            "host_role_evidence": claims,
            # I-26 修复：此前用字段白名单投影，把 cross_backend / negative_control
            # 的嵌套结构整个滤空，actor 误以为「study:negative_control 为空」。
            "host_study": _host_study_payload(out),
            "output_contract": _OUTPUT_CONTRACT,
            "instruction": (
                "写 report.md 回答题面的四个子问（SQ1–SQ4，见 output_contract."
                "subquestion_ids，response.json 必须逐个给出）："
                "SQ1 如何引入流体动力学（SPH/PBD）——求解器选择、粒子/步长参数、稳定性与守恒处理；"
                "SQ2 如何与机器人刚体动力学高效耦合——耦合方式（双向力/冲量）、时间步同步、"
                "接触处理与性能边界；SQ3 性能与效率——实时比、粒子规模、可外推边界；"
                "SQ4 厨房倒水任务如何落地与验收——部署形态、验收判据、未验证边界。"
                "**必须引用宿主实证数据**（前沿推进、"
                "刚体耦合位移、两路对照与灵敏度锚点、实时比），不得把宿主未测量的量写成实测；"
                "宿主实测场景是「溃坝液柱+刚性桨」的**流体-刚体耦合最小实证**，"
                "不是人形机器人厨房倒水全任务——后者必须写成边界；"
                "coupling_efficiency 是描述性 MEASURED（报中位数/范围/粒子数/机型/计时口径），"
                "宿主实测实时比 <1（慢于实时），不得宣称实时或高效；"
                "性能只覆盖 1000/2000 粒子、A800 共用卡（实时比范围 0.174–0.354），"
                "不得外推到真实倒水量级。"
                "阴性对照只以亚阈扰动（+5% 高度，CI 非退化、余量约 2.7 mm）为依据；"
                "无流体场景是 manipulation check（结构性零、CI=[0,0]），"
                "只能写「位移由流体引起」，不得写成等效证据。"
                "灵敏度主要由两水平主对比（21.15 mm）支撑；+50% 锚点 6.02 mm 只高出 δ 0.47 mm，"
                "须写成「接近阈值的检出、余量小」。"
                "同时写 response.json 按 output_contract 逐子问给 answer_ref 或 boundary_reason。"),
            "required_roles": list(ROLES),
        }
        res = runner.run(touchpoint="write_answer",
                         session_dir=session_dir, request=req)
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
        # 负控面（design 2026-12-01 口径）：阴性对照的证据**只取亚阈扰动那条**
        # （CI 非退化、余量约 2.7 mm）。无流体那条是**结构性零**（paddle 无流体就不动），
        # CI 恒为 [0,0]，不得当作等效证据——只登记为 manipulation check
        # （"位移由流体引起，无流体时精确为零"）。
        ncblk = out["studies"]["study:negative_control"]
        sub_nc = ncblk["subthreshold_load_perturbation"]
        nc_ok = sub_nc["verdict"] == "SUPPORTED"
        ev["negative_control"] = {
            "verdict": "SUPPORTED" if nc_ok else "REFUTED",
            "ci": sub_nc["ci"],
            "evidence_control": "subthreshold_load_perturbation",
            "manipulation_check": {
                "name": "no_fluid",
                "result": ncblk["no_fluid"]["estimate"],
                "ci": ncblk["no_fluid"]["ci"],
                "reading": ("结构性零：刚体桨在无流体场景中精确不动；说明位移由流体引起。"
                            "CI=[0,0] 为结构性退化，**不构成等效证据**，不计入阴性对照成立依据"),
                "machine_verdict_in_study_json": ncblk["no_fluid"]["verdict"],
                "note": ("study JSON 里该条的三值 SUPPORTED 只是既有量表对 "
                         "|dx|≤1 mm 的机判，不代表可估的等效结果"),
            },
            "controls": {"subthreshold_load_perturbation": sub_nc["verdict"],
                         "no_fluid_manipulation_check": "EXACT_ZERO"},
        }
        v = A.accept_question(ev, require_negative_control=True,
                              required_claim_roles=ROLES)
        loop = {"task_id": TASK_ID, "state": "DONE" if v.accepted else "FAILED",
                "sessions": 1, "repairs": 0, "assisted": False,
                "first_failure": None if v.accepted else v.reasons[0],
                "claims": claims, "acceptance": v.to_dict()}
        (root / "loop_result.json").write_text(
            json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        cross = out["studies"].get("study:cross_backend") or {}
        perf = out["studies"].get("study:performance") or {}
        (root / "review_evidence.json").write_text(json.dumps({
            "role_evidence": {cl["role"]: {"verdict": cl["verdict"],
                                           "evidence": cl["evidence"]} for cl in claims},
            "cross_backend_reading": {
                "robustness_worst_case": (
                    "按最坏情况判：任一 seed 的跨后端最大绝对偏移 1.85 mm **小于**"
                    "配对差的 δ（5 mm），也小于亚阈对照的余量（2.735 mm）；"
                    "配对差 CI 下界到 δ 还有 15.0 mm，单点后端偏差不可能翻转判词；"
                    "+50% 灵敏度锚点余量只有 0.47 mm（< 单点后端偏差），"
                    "已如实标为临界——其判词一致性由 8 seed 的 CI 保证，不外推到单 seed。"
                    "即：鲁棒性来自余量，而不是来自偏移碰巧抵消。"),
                "summary": ("GPU 后端在绝对位移上相对 CPU 有约 1e-4 m 量级的小偏移，"
                            "另有一个单点离群：低载+高载 16 值均值 −2.013e-5 m、"
                            "中位 −1.233e-6 m、min −1.849e-3、max +7.913e-4；"
                            "seed 0 高载单点 −1.849 mm（同 seed 低载仅 +8.8e-8），"
                            "剔除该单点后其余 15 值合计 +1.527 mm、均值 +1.018e-4 m"
                            "——不能称为「非系统偏移」，只能说偏移小且量级约 1e-4 m。"
                            "配对差仍小（GPU−CPU = −3.7e-5 m）是因为高/低载同 seed 偏移"
                            "部分抵消（抵消只是抵消，不是结论成立的条件——"
                            "见 robustness_worst_case）；亚阈 +2.3e-4、灵敏度 +1.1e-4；六判词一致。"
                            "性能量是在 GPU 后端上测的。完整逐 seed 带符号 Δdx 表见分析文件。"),
                "analysis_file": str(root / "host" / ".." / "cross_backend_analysis.json"),
                "near_tolerance": (cross or {}).get("near_tolerance"),
                "delta_margins": (cross or {}).get("delta_margins"),
            },
            "sensitivity_reading": {
                "primary": ("灵敏度主要由两水平主对比支撑：high−low = 21.15 mm，"
                            "δ=5 mm，远超阈值"),
                "anchor": ("+50% 高度锚点为 6.02 mm，仅高出 δ 0.47 mm——"
                           "如实表述为接近阈值的检出、余量小；"
                           "说明这套测量对 5–6 mm 量级效应是临界的"),
            },
            "performance_boundaries": {
                "particles": "只测了 1000 / 2000 粒子；此规模已 <1 实时比，规模上去会更慢，不外推",
                "hardware": ("A800-SXM4-40GB 共用卡；实时比范围 0.174–0.354（约 2×），"
                             "性能数为共享环境下实测；事后补充的利用率采样见 "
                             "gpu_timing_env.json（median 0%、max 63%，短场景突发）"),
                "median_gpu": (perf.get("gpu") or {}).get("median_realtime_ratio"),
                "median_cpu": (perf.get("cpu") or {}).get("median_realtime_ratio"),
            },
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
