#!/usr/bin/env python3
"""D1 工程交付件双通道审查（账 2917 段 1）。

LOCK 之后新增的模块（不受 FROZEN_MODULES 约束）：其 sha256 写入
``evidence/baseline/D1/module_anchors.json``，改件即新证据。
"""
from __future__ import annotations

import argparse
import hashlib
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
from scripts.track.r2 import run_baseline_d1 as D1  # noqa: E402

SEG = 1
CAP = 24
BATCH = "r2-d1-review"


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def build(root: Path) -> "tuple[dict, dict, dict]":
    loop = _load(root / "loop_result.json") or {}
    ver = loop.get("verification") or {}
    pack = root / "pack"
    readme = (pack / "README.md").read_text(encoding="utf-8", errors="ignore")[:3000] \
        if (pack / "README.md").is_file() else ""
    task = {"task_id": "D1", "title": D1.BRIEF["title"],
            "deliverable": D1.BRIEF["deliverable"],
            "physics": D1.BRIEF["physics"], "robustness": D1.BRIEF["robustness"]}
    public = {"task_id": "D1", "title": D1.BRIEF["title"],
              "task_text": D1.BRIEF["physics"],
              "official": ver.get("official"),
              "hidden": ver.get("hidden"),
              "rerun_diffs": ver.get("rerun_diffs"),
              "fingerprint_mismatches": ver.get("fingerprint_mismatches"),
              "acceptance": loop.get("acceptance"),
              "readme_head": readme}
    env = (ver.get("official") or {}).get("env") or dict(D1.EXPECTED_FP)
    evidence = {"official_sample": (ver.get("official") or {}),
                "hidden_variant": (ver.get("hidden") or {}),
                "independent_rerun": loop.get("independent_rerun"),
                "fingerprint": env,
                "environment": env,
                "repro_commands": [D1.BRIEF["deliverable"]["cli"]],
                "acceptance": loop.get("acceptance"),
                "leak_scan": loop.get("leak_scan")}
    return task, public, evidence


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2 D1 工程双审")
    ap.add_argument("--fake", action="store_true")
    ar = ap.parse_args(argv)
    LOCK.assert_before_paid_session()
    root = rsi_r2_baseline_evidence_dir() / "D1"
    task, public, evidence = build(root)
    packs = {ch: RT.build_pack(instance_id="R2-D1", kind="engineering",
                               channel=ch, task=task, public_summary=public,
                               evidence=evidence)
             for ch in RT.CHANNELS}
    ledger = QuotaLedger.rsi_r2()
    try:
        write_approval(batch_id=BATCH, task=SEG, stage="coding_debug", approved=CAP,
                       beyond_normal=False, note="R2 D1 工程双审（自批）",
                       namespace=RSI_R2_NAMESPACE)
    except Exception as exc:                                   # noqa: BLE001
        print(f"批准件复用：{exc}")
    gw = ModelGateway(max_attempts=1, ledger=ledger)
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
    merged = RT.merge_channels(instance_id="D1", channel_a=chans["channel_a"],
                               channel_b=chans["channel_b"])
    doc = {"task": "D1", "merged": merged,
           "pack_shas": {ch: packs[ch]["pack_sha256"] for ch in packs}}
    (root / "review.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    loop = _load(root / "loop_result.json") or {}
    if loop:
        loop["review"] = merged["verdict"]
        tin = tout = 0
        for ch in ("channel_a", "channel_b"):
            tok = chans[ch].get("tokens")
            if isinstance(tok, (list, tuple)) and len(tok) >= 2:
                tin += int(tok[0] or 0); tout += int(tok[1] or 0)
        loop["review_cost"] = {"calls": 2, "input_tokens": tin, "output_tokens": tout}
        (root / "loop_result.json").write_text(
            json.dumps(loop, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    anchors = {"schema": "simpraxis.rsi_r2.module_anchors.v1",
               "modules": {str(Path(__file__)): hashlib.sha256(
                   Path(__file__).read_bytes()).hexdigest()}}
    (root / "module_anchors.json").write_text(
        json.dumps(anchors, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"task": "D1", "review": merged["verdict"]}, ensure_ascii=False))
    return 0 if merged["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
