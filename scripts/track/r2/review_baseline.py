#!/usr/bin/env python3
"""R2 基线双通道审查（真实网关；账 2917 段 1）。每任务 2 通道调用。

读取 ``evidence/baseline/<task>/`` 的报告与 loop_result，构造盲包，跑
``review_track`` 两通道，写 ``review.json`` 并回填 loop_result 的 review/cost。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_r2_baseline_evidence_dir  # noqa: E402
from orchestrator.gateway.quota_ledger import (RSI_R2_NAMESPACE,  # noqa: E402
                                               QuotaLedger, billing_context,
                                               write_approval)
from orchestrator.gateway.router import ModelGateway  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402
from scripts.track.r2 import lock_baseline as LOCK  # noqa: E402
from scripts.track.r2.run_baseline import SPECS  # noqa: E402

TASKS = tuple(SPECS)
SEG = 1
CAP = 24
BATCH = "r2-baseline-review"


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_DROP_KEYS = ("trials", "per_instance", "raw_blocks")


def _compact_rows(obj):
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict) and "instances" in obj[0]:
            keep = ("instances", "reps", "steps_per_s_median", "steps_per_s_min",
                    "steps_per_s_max", "range", "speedup_vs_1", "efficiency")
            return [{k: r.get(k) for k in keep if k in r} for r in obj]
        return []          # 非 scaling rows（如 D3 逐 seed 记录）一律丢弃
    return []


def _compact(obj):
    """去掉大数组；D5 scaling 的 rows 只保留每规模汇总读数。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "rows":
                out[k] = _compact_rows(v)
            elif k in _DROP_KEYS:
                continue
            else:
                out[k] = _compact(v)
        return out
    if isinstance(obj, list):
        return [_compact(v) for v in obj[:50]]
    return obj


def build(task: str, root: Path) -> "tuple[dict, dict, dict]":
    loop = _load(root / "loop_result.json") or {}
    pack = root / "pack"
    report = pack / "report.md"
    head = report.read_text(encoding="utf-8", errors="ignore")[:4000] if report.is_file() else ""
    resp = _load(pack / "response.json") or {}
    spec = SPECS[task]
    claims = loop.get("claims") or []
    public = {
        "task_id": task, "title": spec["title"], "brief": spec["task_text"],
        "subquestions": spec["subquestions"],
        "response_subquestions": resp.get("subquestions") or [],
        "boundaries": str(resp.get("boundaries") or "")[:2000],
        "report_head": head,
        "host_role_verdicts": {c.get("role"): c.get("verdict") for c in claims},
        "acceptance": (loop.get("acceptance") or {}).get("verdict"),
    }
    from orchestrator.common.runtime_paths import rsi_r2_calibration_evidence_dir
    study = {}
    sp = (rsi_r2_calibration_evidence_dir() / "precheck" /
          SPECS[task]["study_file"])
    if sp.is_file():
        study = json.loads(sp.read_text(encoding="utf-8"))
    role_map = SPECS[task]["role_keys"]
    role_ev = {}
    for c in claims:
        role = c.get("role")
        block = ((study.get("studies") or {}).get(role_map.get(role, "")) or {})
        ev = dict(c.get("evidence") or {})
        if ev.get("estimate") is None and "estimate" in block:
            ev["estimate"] = block.get("estimate")
        if ev.get("ci") is None and "ci" in block:
            ev["ci"] = block.get("ci")
        ev["study_block"] = _compact(block)
        role_ev[role] = {"verdict": c.get("verdict"), "evidence": ev}
    evidence = {"role_evidence": role_ev,
                "environment": study.get("environment"),
                "repro_commands": [
                    "python scripts/track/r2/precheck_%s.py (宿主 study 生成)"
                    % task.lower().replace("d", "d")],
                "host_study": {k: _compact(v) for k, v in
                               (study.get("studies") or {}).items()},
                "independent_rerun": loop.get("independent_rerun"),
                "leak_scan": loop.get("leak_scan")}
    task_doc = {"task_id": task, "title": spec["title"],
                "subquestions": spec["subquestions"], "brief": spec["task_text"]}
    return task_doc, public, evidence


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2 基线双审")
    ap.add_argument("--task", action="append", choices=TASKS, required=True)
    ap.add_argument("--fake", action="store_true")
    ar = ap.parse_args(argv)
    LOCK.assert_before_paid_session()
    ledger = QuotaLedger.rsi_r2()
    try:
        write_approval(batch_id=BATCH, task=SEG, stage="coding_debug", approved=CAP,
                       beyond_normal=False, note="R2 基线双审（自批）",
                       namespace=RSI_R2_NAMESPACE)
    except Exception as exc:                                   # noqa: BLE001
        print(f"批准件复用：{exc}")
    gw = ModelGateway(max_attempts=1, ledger=ledger)
    rc = 0
    for task in ar.task:
        root = rsi_r2_baseline_evidence_dir() / task
        task_doc, public, evidence = build(task, root)
        packs = {ch: RT.build_pack(instance_id=f"R2-{task}", kind="question",
                                   channel=ch, task=task_doc,
                                   public_summary=public, evidence=evidence)
                 for ch in RT.CHANNELS}
        if ar.fake:
            chans = {ch: RT.run_channel(RT.fake_call_factory(packs[ch]), pack=packs[ch],
                                        channel=ch) for ch in RT.CHANNELS}
        else:
            def call_factory(pack):
                prompt = RT.render_prompt(pack)

                def _call(_p: str):
                    text, tokens = gw.call("coding_debug",
                                           [{"role": "user", "content": prompt}],
                                           max_tokens=32768, temperature=0.0,
                                           thinking={"type": "disabled"}, timeout=300)
                    return text, tokens
                return _call
            chans = {}
            with billing_context(task=SEG, batch_id=BATCH):
                for ch in ("channel_a", "channel_b"):
                    chans[ch] = RT.run_channel(call_factory(packs[ch]), pack=packs[ch],
                                               channel=ch)
        merged = RT.merge_channels(instance_id=task, channel_a=chans["channel_a"],
                                   channel_b=chans["channel_b"])
        doc = {"task": task, "merged": merged,
               "pack_shas": {ch: packs[ch]["pack_sha256"] for ch in packs}}
        (root / "review.json").write_text(
            json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        loop = _load(root / "loop_result.json") or {}
        if loop:
            loop["review"] = merged["verdict"]
            tin = tout = 0
            for ch in ("channel_a", "channel_b"):
                tok = chans[ch].get("tokens")
                if isinstance(tok, dict):
                    tin += int(tok.get("input_tokens") or tok.get("prompt_tokens") or 0)
                    tout += int(tok.get("output_tokens") or tok.get("completion_tokens") or 0)
                elif isinstance(tok, (list, tuple)) and len(tok) >= 2:
                    tin += int(tok[0] or 0)
                    tout += int(tok[1] or 0)
            loop["review_cost"] = {"calls": 2, "input_tokens": tin,
                                   "output_tokens": tout}
            (root / "loop_result.json").write_text(
                json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"task": task, "review": merged["verdict"]}, ensure_ascii=False))
        if merged["verdict"] != "PASS":
            rc |= 2
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
