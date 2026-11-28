"""S2d 阶段4：R2 proposer（fresh 会话自提候选）——输入只有基线轨迹，不附人工诊断。

proposer 读 request.json（B 集公开简报 + 每实例读数 + 会话数 + 变异/冻结面）→
在 workspace 根写 mechanism_hypothesis / prediction_signature / 限变异面 diff（
design_toolkit.py + touchpoints.py）→ response.json（三件套候选包）。
宿主只做：运行会话 → 装载 response.json → validate_design_candidate → 归档。

用法：
  python scripts/s2d/propose_s2d.py [--fake] [--session-timeout 1800]
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orchestrator.common.fsutil import ensure_private_dir
from orchestrator.common.runtime_paths import (rsi_s2d_evidence_root,
                                               rsi_s2d_sessions_dir)
from orchestrator.hk import evolution as EV
from orchestrator.hk.touchpoints import (HeadlessActor, HeadlessSessionRunner,
                                         TOUCHPOINT_INSTRUCTIONS)
from orchestrator.rsi_bridge.session_ledger import SessionLedger

from pool_open import build_briefs_b

SESSION_CAP_CONFIRM = 170
_TOUCHPOINT = "propose_candidate"

_INSTRUCTION = """你是 RSI-S2d 研究系统的独立 proposer（System 2 设计触点）。
工作目录 {workspace}。
1) 读取 {workspace}/request.json：B 集公开简报、每实例读数（终态/修复次数/claim）、
   会话数提示、变异面与冻结面清单、候选 schema 与约束。
2) 你的任务：**自主提出一个能改进 SUT 的候选机制**——只转写现象而无机制假设的候选
   不算数。可改进目标：每完成研究会话数（成本）、设计一次过门、双审通过、claim 质量。
3) 在**工作目录根**写两个候选文件：
   - design_toolkit.py（机制实现：纯函数助手，禁网络/禁用 eval/exec/compile/import 钩子）
   - touchpoints.py（必须定义 TOUCHPOINT_INSTRUCTIONS_V2，**用真实触点名作键**，
     至少覆盖 propose_design 与 propose_design_repair；替换后仍须让 actor 输出
     response.json 且含 request.json 的 touchpoint_output_contract 所列 REQUIRED keys；
     若工具箱产物字段名不同，须在指令中给出显式映射；勿把子概念当触点键。）
4) 写 {workspace}/response.json（UTF-8 JSON 对象）：
   {{"schema": "simpraxis.rsi_s2.skill_mutation.v1",
     "mechanism_hypothesis": "<≥12 字机制解释>",
     "prediction_signature": {{"dimensions": {{"cost_sessions": "-|0|+",
        "design_first_pass": "-|0|+", "review_pass": "-|0|+", "claim_quality": "-|0|+"}},
        "primary": "<主预测>"}},
     "files": [{{"path": "orchestrator/hk/design_toolkit.py", "file": "design_toolkit.py"}},
               {{"path": "orchestrator/hk/touchpoints.py", "file": "touchpoints.py"}}]}}
5) 约束：预测签名不得所有维度都是 '+'（须可证伪）；只准改上述两个文件；
   改任何冻结面（design_space/design_gate/design_compiler/design_runner/
   open_tasks/q_callbacks/pool_open/run_baseline/review_s2d/rubric 的 δ）都会被机检拒绝。
只读写当前工作目录内的文件；不要访问其它目录或隐藏材料。
"""

_FAKE_CANDIDATE = {
    "schema": EV.CANDIDATE_SCHEMA,
    "mechanism_hypothesis": "设计返回风险来自命题方向与 2×2 单元映射的隐式推理；显式助手降本",
    "prediction_signature": {"dimensions": {"cost_sessions": "-", "design_first_pass": "+",
                                            "review_pass": "0"}, "primary": "cost down"},
    "files": [
        {"path": "orchestrator/hk/design_toolkit.py", "file": "design_toolkit.py"},
        {"path": "orchestrator/hk/touchpoints.py", "file": "touchpoints.py"},
    ],
}
_FAKE_TOOLKIT = '''"""fake design toolkit."""


def cell_map(a, b):
    return {(x, y): f"c_{x}_{y}" for x in a for y in b}
'''
_FAKE_TOUCHPOINTS = '''TOUCHPOINT_INSTRUCTIONS_V2 = {
    "propose_design": "2×2；proposition ∈ {increase_gt, decrease_gt, equivalent}；negative_control base+sham。",
}
'''


def _sessions_per_brief() -> dict[str, int]:
    """每 label 的**本 attempt**会话数（成本轴提示）。

    必须与 select_s2d 同口径：同一 label 的旧 attempt（崩溃/仪器失败重跑）不计入，
    否则 proposer 会把"仪器返工"当成"机制可压缩的结构性成本"（2026-11-28 事故）。
    """
    import datetime as _dt

    p = rsi_s2d_sessions_dir() / "sessions.jsonl"
    if not p.exists():
        return {}
    rows = []
    for line in p.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") == "session_start":
            rows.append(row)

    ev = rsi_s2d_evidence_root()
    trial_dirs = list((ev / "baseline" / "trial").glob("*")) + \
        list((ev / "confirm" / "trial").glob("*"))
    cutoff: dict[str, _dt.datetime] = {}
    for d in trial_dirs:
        name = d.name
        if ".attempt-" not in name or not d.is_dir():
            continue
        label, token = name.rsplit(".attempt-", 1)
        try:
            when = _dt.datetime.strptime(token, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=_dt.timezone.utc)
        except ValueError:
            continue
        if label not in cutoff or when > cutoff[label]:
            cutoff[label] = when

    counts: dict[str, int] = {}
    for row in rows:
        label = str(row.get("task") or "")
        if not label:
            continue
        ts = str(row.get("ts_iso") or "")
        try:
            when = _dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=_dt.timezone.utc)
        except ValueError:
            when = None
        cut = cutoff.get(label)
        if cut is not None and (when is None or when < cut.replace(microsecond=0)):
            continue  # 旧 attempt：不计
        counts[label] = counts.get(label, 0) + 1
    return counts


def _baseline_readings() -> dict:
    ev = rsi_s2d_evidence_root() / "baseline" / "trial"
    out = {}
    for d in sorted(ev.glob("*")):
        rp = d / "study_report.json"
        if not rp.is_file():
            continue
        try:
            rep = json.loads(rp.read_text())
        except ValueError:
            continue
        out[d.name] = {"status": rep.get("status"), "repairs": rep.get("repairs"),
                       "code": rep.get("code"), "outcome": rep.get("outcome_status"),
                       "claim_verdict": rep.get("claim_verdict")}
    return out


def _build_request() -> dict:
    b = build_briefs_b()
    return {
        "schema": "simpraxis.s2d.proposer_request.v1",
        "goal": "提出可改进 SUT（成本/一次过/审查/claim）的设计类机制候选",
        "public_briefs": {bid: br.public_document() for bid, br in b.items()},
        "baseline_readings": _baseline_readings(),
        "sessions_per_brief_hint": _sessions_per_brief(),
        "sessions_hint_caveat": (
            "会话数按**本 attempt** 计（旧崩溃 attempt 已排除）。但基线 B 集当时是原地重跑、"
            "无归档目录，其计数**仍含仪器失败重跑**（如 B_c_damp_v0 的设计会话 4 次中 2 次是崩溃重跑）"
            "——不得把全部差额当作机制可压缩的结构性成本；真实结构下限是"
            " propose_design→write_analysis→submit_claim = 3 会话/研究。"),
        "candidate_schema": EV.CANDIDATE_SCHEMA,
        "mutation_surface": list(EV.DESIGN_MUTATION_SURFACE),
        "mechanism_files_required": list(EV.DESIGN_MECHANISM_FILES),
        "frozen_surface": list(EV.FROZEN_SURFACE) + [
            "orchestrator/hk/design_space.py", "orchestrator/hk/design_gate.py",
            "orchestrator/hk/design_compiler.py", "orchestrator/hk/design_runner.py",
            "scripts/s2d/open_tasks.py", "scripts/s2d/q_callbacks.py",
            "scripts/s2d/pool_open.py", "scripts/s2d/run_baseline.py",
            "scripts/s2d/review_s2d.py", "orchestrator/rsi_r1/rubric.py"],
        "prediction_dimensions": list(EV.DESIGN_PREDICTION_DIMENSIONS),
        "touchpoint_output_contract": {
            "propose_design": list(HeadlessActor.REQUIRED["propose_design"]),
            "propose_design_repair": list(HeadlessActor.REQUIRED["propose_design_repair"]),
        },
        "incumbent_touchpoint_instructions": {
            "propose_design": TOUCHPOINT_INSTRUCTIONS["propose_design"],
            "propose_design_repair": TOUCHPOINT_INSTRUCTIONS["propose_design_repair"],
        },
        "runner_output_contract": (
            "runner 的固定前言要求把结果写成 response.json（UTF-8 JSON 对象）。"
            "你替换 propose_design / propose_design_repair 指令时，必须仍指示 actor 让"
            " response.json 含上列 REQUIRED keys；若你的 design_packet 产物字段名与"
            " REQUIRED keys 不同，须在指令中给出到 response.json 的显式映射。"),
        "note": "只转写现象、无机制假设 ⇒ 不进 R2 口径；越界文件一律被 EvolutionSpec 拒。",
    }


def run_proposer(*, fake: bool, session_timeout: int) -> int:
    root = ensure_private_dir(rsi_s2d_evidence_root() / "r2" / "proposer", mode=0o700)
    request = _build_request()
    (root / "request.json").write_text(
        json.dumps(request, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    if fake:
        (root / "design_toolkit.py").write_text(_FAKE_TOOLKIT)
        (root / "touchpoints.py").write_text(_FAKE_TOUCHPOINTS)
        (root / "response.json").write_text(json.dumps(_FAKE_CANDIDATE, ensure_ascii=False, indent=2))
        transcript_ok = True
    else:
        ledger = SessionLedger(rsi_s2d_sessions_dir() / "sessions.jsonl",
                               hard_cap_sessions=SESSION_CAP_CONFIRM)
        runner = HeadlessSessionRunner(
            sessions_root=rsi_s2d_sessions_dir() / "ws", ledger=ledger,
            instructions={_TOUCHPOINT: _INSTRUCTION.format(workspace=str(root))},
            max_turns=40, timeout_s=session_timeout)
        rec = runner.run(touchpoint=_TOUCHPOINT, workspace=root,
                         request=request, host_label="proposer")
        transcript_ok = rec.returncode == 0
        print(f"proposer 会话 rc={rec.returncode} elapsed={rec.elapsed_s}s {rec.model}")
    raw = json.loads((root / "response.json").read_text())
    try:
        validated = EV.validate_design_candidate(raw, base_dir=root)
    except EV.EvolutionError as exc:
        (root / "candidate_rejected.json").write_text(json.dumps(
            {"code": exc.code, "detail": exc.detail}, ensure_ascii=False, indent=2))
        print(f"候选被 EvolutionSpec 拒：{exc.code} {exc.detail}")
        return 2
    archive = ensure_private_dir(rsi_s2d_evidence_root() / "r2" / "candidate", mode=0o700)
    (archive / "candidate_raw.json").write_text(
        json.dumps(raw, ensure_ascii=False, indent=2, sort_keys=True))
    (archive / "candidate_validated.json").write_text(
        json.dumps(validated, ensure_ascii=False, indent=2, sort_keys=True))
    for name in ("design_toolkit.py", "touchpoints.py"):
        src = root / name
        if src.is_file():
            (archive / name).write_text(src.read_text())
    print(f"候选通过：surface={validated['surface']} "
          f"files={validated['files']} diff_sha256={validated['diff_sha256'][:16]}…")
    print(f"归档 {archive}")
    return 0 if transcript_ok else 3


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--session-timeout", type=int, default=1800)
    args = ap.parse_args()
    return run_proposer(fake=args.fake, session_timeout=args.session_timeout)


if __name__ == "__main__":
    raise SystemExit(main())
