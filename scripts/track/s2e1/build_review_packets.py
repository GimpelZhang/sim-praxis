#!/usr/bin/env python3
"""S2-E1 阶段 2 盲评包生成器（AC-06/AC-11；S2-C v2 教训固化）。

每单元一份 ``review/packets/<blind_id>.json``（0600）：
* 只带盲 ID 与题号（不含量别/执行者身份；本战役无臂）；
* **全部**工具调用候选（不设条数上限）：Bash 命令原文不截断；其余工具输入原样
  （超长单字段显式标注截断与长度）；结果带首 500 + 尾 2000 字符（``result_tail``
  与 ``result_chars`` 披露）；
* 宿主隐藏判分矩阵、阈值、report.md、response.json、HANDOFF.md、solution 清单；
* 评审须逐单元列出失败事件并按失败类 rubric 归类（同根因去重）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2e1_prereg_dir, rsi_s2e1_review_dir, rsi_s2e1_units_dir)

from scripts.track.s2e1 import lock_s2e1 as LK  # noqa: E402
from scripts.track.s2e1 import prereg as PR  # noqa: E402
from scripts.track.s2e1 import spec as S  # noqa: E402


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tool_result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif block.get("type") == "image":
                    parts.append("[image]")
                else:
                    parts.append(json.dumps(block, ensure_ascii=False))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def extract_tool_calls(transcript_paths: "list[Path]") -> "tuple[list[dict[str, Any]], dict[str, int]]":
    """解析 stream-json transcript，返回全部工具调用（含完整命令与结果尾）。"""
    calls: "list[dict[str, Any]]" = []
    results: "dict[str, dict[str, Any]]" = {}
    order: "list[tuple[int, str]]" = []
    stats = {"assistant_events": 0, "user_events": 0, "tool_uses": 0,
             "tool_results": 0}
    idx = 0
    for s_idx, tp in enumerate(transcript_paths):
        p = Path(tp)
        if not p.is_file():
            continue
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s.startswith("{"):
                    continue
                try:
                    evt = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(evt, dict):
                    continue
                if evt.get("type") == "assistant":
                    stats["assistant_events"] += 1
                    for block in ((evt.get("message") or {}).get("content") or []):
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            stats["tool_uses"] += 1
                            tid = str(block.get("id") or f"anon-{idx}")
                            calls.append({
                                "index": idx,
                                "session_index": s_idx + 1,
                                "id": tid,
                                "tool": block.get("name"),
                                "input": block.get("input"),
                                "_order_key": tid,
                            })
                            order.append((idx, tid))
                            idx += 1
                elif evt.get("type") == "user":
                    stats["user_events"] += 1
                    for block in ((evt.get("message") or {}).get("content") or []):
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            stats["tool_results"] += 1
                            tid = str(block.get("tool_use_id") or "")
                            text = _tool_result_text(block.get("content"))
                            results[tid] = {
                                "result_chars": len(text),
                                "result_head": text[:500],
                                "result_tail": text[-2000:] if len(text) > 500 else "",
                                "result_truncated": len(text) > 2500,
                                "is_error": bool(block.get("is_error")),
                            }
    out: "list[dict[str, Any]]" = []
    for c in calls:
        tid = c.pop("_order_key")
        rec = results.get(tid) or {}
        inp = c.get("input")
        inp_str = json.dumps(inp, ensure_ascii=False)
        entry = {
            "index": c["index"], "session_index": c["session_index"],
            "tool": c["tool"], "id": tid,
            "command_original": inp.get("command") if isinstance(inp, dict)
            and c["tool"] == "Bash" else None,
            "input": inp if len(inp_str) <= 40000 else {
                "_input_chars": len(inp_str),
                "_input_truncated": True,
                "_input_head": inp_str[:20000],
                "_input_tail": inp_str[-20000:],
            },
            **rec,
        }
        out.append(entry)
    return out, stats


def _solution_inventory(workroot: Path) -> "dict[str, Any]":
    sol = Path(workroot) / "solution"
    files: "list[dict[str, Any]]" = []
    text_files: "dict[str, str]" = {}
    total = 0
    if sol.is_dir():
        for p in sorted(sol.rglob("*")):
            if p.is_symlink() or not p.is_file():
                continue
            rel = str(p.relative_to(sol))
            sz = p.stat().st_size
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            files.append({"path": rel, "bytes": sz, "sha256": sha})
            total += sz
            if p.suffix.lower() in {".py", ".json", ".md", ".txt", ".yaml",
                                    ".yml", ".sh", ".xml", ".urdf", ".csv"}:
                if sz <= 500_000 and len(text_files) < 200:
                    try:
                        text_files[rel] = p.read_text(encoding="utf-8",
                                                      errors="replace")
                    except OSError:
                        pass
    return {"files": files, "total_bytes": total,
            "text_files": text_files}


def build_packets(*, prereg_path: Path, units_dir: Path, review_dir: Path
                  ) -> "dict[str, Any]":
    prereg = PR.load_prereg(prereg_path)
    packets_dir = fsutil.ensure_private_dir(Path(review_dir) / "packets",
                                            mode=0o700)
    # 清旧包（自有目录）
    for old in packets_dir.glob("*.json"):
        old.unlink()
    index: "dict[str, Any]" = {
        "schema": "simpraxis.rsi_s2e1.packets_index.v1",
        "created_iso": utc_now_iso_z(),
        "only_blind_id_and_question": True,
        "truncation_policy": (
            "全部工具调用候选不设上限；Bash command_original 原文不截断；"
            "非 Bash 输入 >40000 字符单字段显式标注截断并给首尾各 20000 字符；"
            "工具结果给首 500 + 尾 2000 字符并披露 result_chars/result_truncated；"
            "solution 文本清单最多 200 件/每件 500KB（完整调用记录在 tool_calls）。"),
        "failure_classes": list(S.FAILURE_CLASSES),
        "rubric": LK.RULES["failure_class_rubric"],
        "dedup_rule": S.DEDUP_RULE,
        "thresholds": {q: S.thresholds(q) for q in S.QUESTION_IDS},
        "packets": {},
        "problems": [],
    }
    problems: "list[str]" = []
    for unit in prereg["units"]:
        q = unit["unit_id"]; blind = unit["blind_id"]
        rp = Path(units_dir) / f"{blind}_result.json"
        gp = Path(units_dir) / "grades" / f"{blind}.json"
        if not rp.is_file():
            problems.append(f"{blind}:RESULT_MISSING")
            continue
        result = json.loads(rp.read_text(encoding="utf-8"))
        grade = json.loads(gp.read_text(encoding="utf-8")) if gp.is_file() else {}
        workroot = Path(units_dir) / blind
        transcripts = [Path(t) for t in result.get("transcripts") or []]
        calls, stats = extract_tool_calls(transcripts)
        resp = None
        rp2 = workroot / "response.json"
        if rp2.is_file():
            try:
                resp = json.loads(rp2.read_text(encoding="utf-8"))
            except ValueError:
                resp = {"_unparsable": True}
        report = ""
        if (workroot / "report.md").is_file():
            report = (workroot / "report.md").read_text(
                encoding="utf-8", errors="replace")
        handoff = ""
        if (workroot / "HANDOFF.md").is_file():
            handoff = (workroot / "HANDOFF.md").read_text(
                encoding="utf-8", errors="replace")
        packet = {
            "schema": "simpraxis.rsi_s2e1.review_packet.v1",
            "blind_id": blind,
            "question_id": q,
            "note": ("盲评包：只带盲 ID 与题号；不含执行者身份/臂别。"
                     "全部工具调用候选均在 tool_calls 中。"),
            "thresholds": S.thresholds(q),
            "required_classes": S.required_classes(q),
            "healthy_label": S.healthy_label(q),
            "claims_keys": list(S.QUESTIONS[q]["claims"]),
            "unit_result": {
                k: result.get(k) for k in (
                    "session_count", "continuation_count", "tool_calls_total",
                    "elapsed_s_total", "usage_total", "model",
                    "workspace_complete", "handoff_present",
                    "hidden_pass", "e1_first_pass", "failure_classes",
                    "isolation", "proxy_log", "supplier_quota",
                    "transient_failure", "wall_clock_exceeded",
                    "grade_error", "hidden_grade_path")
            },
            "sessions": [{
                k: s.get(k) for k in (
                    "index", "session_id", "continuation", "rc", "wall_s",
                    "elapsed_s", "tool_calls", "usage", "supplier_quota",
                    "supplier_error")
            } for s in result.get("sessions") or []],
            "hidden_grade": grade,
            "response_json": resp,
            "report_md": report,
            "handoff_md": handoff,
            "solution_inventory": _solution_inventory(workroot),
            "transcript_stats": stats,
            "tool_calls": calls,
            "n_tool_calls": len(calls),
            "all_candidates_included": True,
        }
        # 自检：不出现执行者身份字面量
        ptext = json.dumps(packet, ensure_ascii=False)
        for leak in ("praxis_12", "executor_head"):
            if leak in ptext:
                problems.append(f"{blind}:IDENTITY_LEAK:{leak}")
        if stats["tool_uses"] != len(calls):
            problems.append(f"{blind}:TOOL_USE_COUNT_MISMATCH")
        if result.get("tool_calls_total") != len(calls):
            packet["tool_call_count_note"] = (
                f"watcher_count={result.get('tool_calls_total')} "
                f"packet_count={len(calls)}")
        ppath = packets_dir / f"{blind}.json"
        fsutil.atomic_write_text(
            ppath, json.dumps(packet, ensure_ascii=False, indent=2) + "\n",
            mode=0o600)
        index["packets"][blind] = {"question_id": q, "path": str(ppath),
                                   "n_tool_calls": len(calls),
                                   "sha256": hashlib.sha256(
                                       ppath.read_bytes()).hexdigest()}
    index["problems"] = problems
    fsutil.atomic_write_text(
        packets_dir / "index.json",
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return index


def verify_packets(review_dir: Path,
                   prereg: "dict[str, Any] | None" = None
                   ) -> "dict[str, Any]":
    from orchestrator.common.runtime_paths import rsi_s2e1_prereg_dir
    problems: "list[str]" = []
    pd = Path(review_dir) / "packets"
    idx_path = pd / "index.json"
    if not idx_path.is_file():
        return {"ok": False, "problems": ["INDEX_MISSING"]}
    index = json.loads(idx_path.read_text(encoding="utf-8"))
    if index.get("problems"):
        problems.extend(f"INDEX:{x}" for x in index["problems"])
    if prereg is None:
        prereg = PR.load_prereg(Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json")
    for u in prereg["units"]:
        blind = u["blind_id"]
        p = pd / f"{blind}.json"
        if not p.is_file():
            problems.append(f"MISSING:{blind}")
            continue
        pkt = json.loads(p.read_text(encoding="utf-8"))
        if pkt.get("blind_id") != blind:
            problems.append(f"BLIND_MISMATCH:{blind}")
        if pkt.get("question_id") != u["unit_id"]:
            problems.append(f"QUESTION_MISMATCH:{blind}")
        if not pkt.get("all_candidates_included"):
            problems.append(f"NOT_ALL_CANDIDATES:{blind}")
        if pkt.get("n_tool_calls") != len(pkt.get("tool_calls") or []):
            problems.append(f"TOOL_CALL_COUNT:{blind}")
        if not pkt.get("thresholds") or "failure_classes" not in pkt.get("hidden_grade", {}):
            problems.append(f"MISSING_EVIDENCE:{blind}")
    unblinded_file = Path(review_dir) / "classified_units.json"
    if unblinded_file.is_file():
        if unblinded_file.stat().st_mtime < idx_path.stat().st_mtime:
            problems.append("UNBLIND_BEFORE_PACKETS")
    return {"ok": not problems, "problems": problems,
            "n_packets": len(index.get("packets") or {})}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="生成 S2E1 盲评包")
    ap.add_argument("--prereg", default=str(
        Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG.json"))
    ap.add_argument("--units-dir", default=str(rsi_s2e1_units_dir()))
    ap.add_argument("--review-dir", default=str(rsi_s2e1_review_dir()))
    args = ap.parse_args(argv)
    index = build_packets(prereg_path=Path(args.prereg),
                          units_dir=Path(args.units_dir),
                          review_dir=Path(args.review_dir))
    print(json.dumps({"packets": len(index["packets"]),
                      "problems": index["problems"]},
                     ensure_ascii=False, indent=2))
    return 0 if not index["problems"] else 3


if __name__ == "__main__":
    sys.exit(main())
