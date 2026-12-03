#!/usr/bin/env python3
"""R2' 基线双审（每任务 2 通道；真网关；账 2918 task=6）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_s2h_baseline_evidence_dir  # noqa: E402
from orchestrator.gateway.quota_ledger import (QuotaLedger,  # noqa: E402
                                               RSI_S2H_NAMESPACE,
                                               billing_context, write_approval)
from orchestrator.gateway.router import ModelGateway  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402


def _load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def _build_packs(task: dict, summary: dict, ev: dict) -> dict:
    """构造双通道 review pack（rev16：environment/repro 走 build_pack 顶层参数）。"""
    return {ch: RT.build_pack(instance_id=f"{task['task_id']}-review", kind="question",
                              channel=ch, task=task, public_summary=summary,
                              evidence=ev,
                              # 裁 (d)：repro/env 进 pack **顶层**参数（rev16 修复：
                              # 原实现只塞 public_summary，顶层恒空——评审 A#1/B M3）
                              environment=(ev.get("environment") or {}),
                              repro_commands=(ev.get("repro_commands") or []),
                              role_evidence={r.get("role"): {"verdict": r.get("verdict"),
                                                             "evidence": r.get("evidence")}
                                             for r in ev.get("role_evidence") or []})
            for ch in RT.CHANNELS}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' 基线双审")
    ap.add_argument("--task", required=True)
    ap.add_argument("--root", default="")
    ap.add_argument("--fake", action="store_true")
    args = ap.parse_args(argv)
    wr = Path(args.root) if args.root else (rsi_s2h_baseline_evidence_dir() / args.task)
    loop = _load(wr / "loop_result.json")
    ev = _load(wr / "review_evidence.json") if (wr / "review_evidence.json").is_file() else {}
    task = {"task_id": loop["task_id"], "title": loop.get("name")}
    summary = {"deliverable": "答案报告 report.md + 宿主 study",
               "acc_level": (loop.get("acceptance") or {}).get("level"),
               "acc_verdict": (loop.get("acceptance") or {}).get("verdict"),
               "audited_claims": [{k: c.get(k) for k in ("id", "role", "verdict")}
                                  for c in loop.get("claims") or []],
               "sessions": loop.get("sessions"), "repairs": loop.get("repairs"),
               "tokens": loop.get("tokens")}
    packs = _build_packs(task, summary, ev)
    if args.fake:
        chans = {ch: RT.run_channel(RT.fake_call_factory(packs[ch]), pack=packs[ch],
                                    channel=ch) for ch in RT.CHANNELS}
        merged = RT.merge_channels(instance_id=args.task, channel_a=chans["channel_a"],
                                   channel_b=chans["channel_b"])
    else:
        batch = f"s2h-baseline-review-{args.task}"
        try:
            write_approval(batch_id=batch, task=6, stage="coding_debug", approved=2,
                           beyond_normal=False, note="R2' 基线双审（自批）",
                           namespace=RSI_S2H_NAMESPACE)
        except Exception as exc:  # noqa: BLE001
            print(f"批准件复用：{exc}")
        gw = ModelGateway(max_attempts=1, ledger=QuotaLedger.rsi_s2h())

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
        with billing_context(task=6, batch_id=batch):
            for ch in ("channel_a", "channel_b"):
                chans[ch] = RT.run_channel(call_factory(packs[ch]), pack=packs[ch],
                                           channel=ch)
        merged = RT.merge_channels(instance_id=args.task, channel_a=chans["channel_a"],
                                   channel_b=chans["channel_b"])
    doc = {"task": args.task, "merged": merged,
           "pack_shas": {ch: packs[ch]["pack_sha256"] for ch in packs}}
    (wr / "review.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
    print(json.dumps({"task": args.task, "verdict": merged["verdict"]},
                     ensure_ascii=False))
    return 0 if merged["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
