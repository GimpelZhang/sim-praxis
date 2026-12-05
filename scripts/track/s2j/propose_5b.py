#!/usr/bin/env python3
"""5b proposer：独立 fresh 会话产出 K1 候选（三件套 + k1_template.py）。

纪律（CAMPAIGN-LOCK）：
* proposer 为**独立 fresh 会话**，维护者不写候选代码；
* 变异面只允许 `k1_template.py` 的 `K1_INSTRUCTIONS` / `K1_FIELD_ORDER`；
  不得改宿主代码/判据/预算/其他阶段；
* 两臂均使用 **rev5 原版 K1 brief（P1 未启用）**；候选必须在同一原条件下
  超出基线 instruction 的 actor 侧模板/字段清单，否则无增量。

本脚本只做：发请求 → 跑 fresh 会话 → 用 AST 静态校验候选（不执行候选代码）
→ 落 `rsi_s2j/candidates/<id>/` 与证据。付费会话 1 个（task6 预算内）。
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    ensure_private_dir, rsi_s2j_campaigns_evidence_dir, rsi_s2j_sessions_dir)
from orchestrator.hk.touchpoints import HeadlessSessionRunner  # noqa: E402
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from scripts.track.s2j import live_actor as LA  # noqa: E402
from scripts.track.s2j import lock_campaign_5b as LOCK  # noqa: E402

ALLOWED_SYMBOLS = ("K1_INSTRUCTIONS", "K1_FIELD_ORDER")


class CandidateError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _extract_constants(source: str) -> dict:
    """AST 静态提取两个常量；拒绝 import/调用/其它顶层语句。"""
    tree = ast.parse(source)
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            continue  # docstring
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in ALLOWED_SYMBOLS:
            try:
                found[node.targets[0].id] = ast.literal_eval(node.value)
            except (ValueError, SyntaxError):
                raise CandidateError("CANDIDATE_NON_LITERAL",
                                     node.targets[0].id) from None
            continue
        raise CandidateError("CANDIDATE_FORBIDDEN_STATEMENT",
                             f"line {getattr(node, 'lineno', '?')}")
    missing = [s for s in ALLOWED_SYMBOLS if s not in found]
    if missing:
        raise CandidateError("CANDIDATE_MISSING_SYMBOL", str(missing))
    if not isinstance(found["K1_INSTRUCTIONS"], str) \
            or not found["K1_INSTRUCTIONS"].strip():
        raise CandidateError("CANDIDATE_INSTRUCTIONS_EMPTY")
    if not isinstance(found["K1_FIELD_ORDER"], list) \
            or not all(isinstance(x, str) for x in found["K1_FIELD_ORDER"]):
        raise CandidateError("CANDIDATE_FIELD_ORDER_INVALID")
    missing_fields = [f for f in LA.K1_REQUIRED_FIELDS
                      if f not in found["K1_FIELD_ORDER"]]
    if missing_fields:
        raise CandidateError("CANDIDATE_FIELD_ORDER_INCOMPLETE",
                             str(missing_fields))
    baseline = LA.S2J_INSTRUCTIONS["propose_plan"]
    if found["K1_INSTRUCTIONS"].strip() == baseline.strip():
        raise CandidateError("CANDIDATE_IDENTICAL_TO_BASELINE")
    if len(found["K1_INSTRUCTIONS"]) < int(len(baseline) * 1.05):
        raise CandidateError("CANDIDATE_TOO_SIMILAR_TO_BASELINE")
    if not any(k in found["K1_INSTRUCTIONS"] for k in ("自检", "逐项", "清单",
                                                       "checklist")):
        raise CandidateError("CANDIDATE_MISSING_SELF_CHECK")
    # 机制必须覆盖 K1 的关键序列化字段（P1 之后仍需 actor 侧强化）。
    text = found["K1_INSTRUCTIONS"]
    for token in ("plan_sha256", "study"):
        if token not in text:
            raise CandidateError("CANDIDATE_MISSING_KEY_FIELD", token)
    return found


def _validate_proposal(doc: dict) -> dict:
    for key in ("mechanism_hypothesis", "prediction_signature",
                "variation_diff", "candidate_files"):
        if key not in doc:
            raise CandidateError("PROPOSAL_MISSING_FIELD", key)
    if not isinstance(doc["mechanism_hypothesis"], str) \
            or len(doc["mechanism_hypothesis"].strip()) < 20:
        raise CandidateError("PROPOSAL_HYPOTHESIS_WEAK")
    if not isinstance(doc["prediction_signature"], dict) \
            or not doc["prediction_signature"]:
        raise CandidateError("PROPOSAL_PREDICTION_MISSING")
    diff = str(doc["variation_diff"])
    forbidden = ("campaigns.py", "run_campaign.py", "live_actor.py",
                 "stage_acceptance.py", "criteria", "budget")
    if any(f in diff for f in forbidden):
        raise CandidateError("DIFF_OUT_OF_SCOPE", diff[:200])
    files = doc["candidate_files"]
    if not isinstance(files, list) or files != ["k1_template.py"]:
        raise CandidateError("CANDIDATE_FILES_INVALID", str(files))
    return doc


PROPOSER_INSTRUCTION = """你是 RSI-S2j 5b 的**独立 proposer**（fresh 会话）。
任务：针对 K1 计划触点的序列化滑失（rev5 中 MS3 首版漏抄顶层 plan_sha256，
其余 4/5 战役首试成功），提出一个**最小、可证伪**的 actor 侧模板/字段清单候选。
硬约束：
1) 只写两个文件：`proposal.json` 与 `k1_template.py`；再写 `response.json`
   {"ok": true, "candidate_files": ["k1_template.py"]}。
2) `k1_template.py` 只能包含 docstring 与两个顶层赋值：
   K1_INSTRUCTIONS = "<完整 K1 指令字符串>"
   K1_FIELD_ORDER = ["conditions", "n_block", ...]  # 字段清单
   不得 import、调用函数或写其它语句。
3) 变异面只允许这两个常量；不得改宿主代码/判据/预算/其他阶段。
4) 两臂均使用 rev5 原版 K1 brief（P1 未启用）；你的候选必须在同一原条件下
   **比基线 instruction 更强**（例如强制逐字段复述/自检清单/结构化模板），
   不能依赖宿主 brief 已修复。机制假设要写清为什么能减少序列化遗漏。
5) proposal.json 必须含：mechanism_hypothesis（≥20 字）、prediction_signature
   （对象，例如 {"k1_first_failure_count": 0, "other_stage_first_failure_count": 0,
   "final_done_count": 5}）、variation_diff（只描述 k1_template.py 的 diff 摘要）、
   candidate_files=["k1_template.py"]。
只读写当前工作目录内的文件；不要访问其它目录/凭据；不要 push。"""


def run_proposer(*, timeout_s: int = 1500, max_turns: int = 40) -> dict:
    v = LOCK.verify()
    if not v.get("ready_for_paid"):
        raise CandidateError("LOCK_NOT_READY", str(v))
    cid = f"k1-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:6]}"
    root = ensure_private_dir(rsi_s2j_campaigns_evidence_dir() / "5b" / cid,
                              mode=0o700)
    ws = ensure_private_dir(root / "proposer", mode=0o700)
    request = {
        "schema": "simpraxis.rsi_s2j.proposer_request.v1",
        "candidate_id": cid,
        "baseline": {
            "verdict": "HEADROOM_AVAILABLE", "first_pass": "4/5",
            "k1_first_failure": "MS3：首版漏抄顶层 plan_sha256（散文 freeze_criteria 内抄对值）",
            "other_stage_first_failure": 0,
        },
        "current_k1_instruction": LA.S2J_INSTRUCTIONS["propose_plan"],
        "variation_surface": {
            "allowed_file": "k1_template.py",
            "allowed_symbols": list(ALLOWED_SYMBOLS),
            "must_not_change": ["宿主代码", "判据", "预算", "其他阶段模板"],
        },
        "confound": ("两臂均使用 rev5 原版 K1 brief；P1（宿主 brief 补 plan_sha256/"
                     "study）未启用、仅作 post-5b 备用。候选必须在同一原条件下比基线 "
                     "instruction 更强，不能依赖宿主 brief 已修复"),
    }
    (ws / "request.json").write_text(json.dumps(request, ensure_ascii=False,
                                                indent=2) + "\n", encoding="utf-8")
    ledger = SessionLedger(rsi_s2j_sessions_dir() / "sessions.jsonl",
                           hard_cap_sessions=294)
    runner = HeadlessSessionRunner(
        sessions_root=root / "sessions", ledger=ledger, timeout_s=timeout_s,
        max_turns=max_turns, instructions={"propose_candidate": PROPOSER_INSTRUCTION})
    rec = runner.run(touchpoint="propose_candidate", workspace=ws,
                     request=request, host_label="s2j-5b-proposer")
    # 读取候选
    try:
        proposal = json.loads((ws / "proposal.json").read_text(encoding="utf-8"))
        source = (ws / "k1_template.py").read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise CandidateError("CANDIDATE_FILES_MISSING", str(exc)) from None
    proposal = _validate_proposal(proposal)
    consts = _extract_constants(source)
    out = ensure_private_dir(rsi_s2j_campaigns_evidence_dir() / "5b" / cid
                             / "candidate", mode=0o700)
    (out / "proposal.json").write_text(
        json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "k1_template.py").write_text(source, encoding="utf-8")
    result = {
        "schema": "simpraxis.rsi_s2j.proposer_result.v1",
        "candidate_id": cid, "validated": True,
        "mechanism_hypothesis": proposal["mechanism_hypothesis"],
        "prediction_signature": proposal["prediction_signature"],
        "variation_diff": proposal["variation_diff"],
        "k1_instruction_chars": len(consts["K1_INSTRUCTIONS"]),
        "k1_field_order": consts["K1_FIELD_ORDER"],
        "session": {"session_id": rec.claude_session_id, "model": rec.model,
                    "usage": dict(rec.usage), "elapsed_s": rec.elapsed_s},
        "candidate_dir": str(out),
    }
    (root / "proposer_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="5b proposer（fresh 会话）")
    ap.add_argument("--timeout", type=int, default=1500)
    ap.add_argument("--max-turns", type=int, default=40)
    args = ap.parse_args(argv)
    try:
        res = run_proposer(timeout_s=args.timeout, max_turns=args.max_turns)
    except CandidateError as exc:
        print(json.dumps({"error": exc.code, "detail": exc.detail},
                         ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
