#!/usr/bin/env python3
"""Track 交付件双审（真实网关，2 通道；账 2914 task2）。

用法：python scripts/track/review_item.py --item T1-3|T2-6 [--fake]

包内容：条目任务书 + 交付件摘要（T1：验收证据与 pack 清单；T2：答案报告摘要与
宿主判词）+ 公开证据表；**不含**世界真值/宿主私有面/臂标签。
结果：``first_batch/<item>/review.json``（merged PASS/FAIL，附两通道原文与 token）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_s2e_first_batch_dir  # noqa: E402
from orchestrator.gateway.quota_ledger import (QuotaLedger,  # noqa: E402
                                               RSI_S2E_NAMESPACE,
                                               billing_context, write_approval)
from orchestrator.gateway.router import ModelGateway  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402

BATCH_S2E = "track-first-batch-review"
BATCH_S2F = "s2f-tactile-review"


def _load(p: Path) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _pack_digest(wr: Path) -> dict:
    """交付件正文摘要（文件清单 + README/报告头部），供审查者看实物而非只看摘要。"""
    cands = ([wr / "pack"] + list(wr.glob("pack_staged_layout/**/03_gazebo"))
             + list(wr.glob("pack_staged/track1_tools/03_gazebo"))
             + list(wr.glob("pack_staged")))
    d = next((c for c in cands if c.is_dir() and (c / "manifest.yaml").is_file()), None)
    if d is None:
        return {}
    files = sorted({p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()})
    head = ""
    for name in ("README.md", "report.md"):
        f = d / name
        if f.is_file():
            head = f.read_text(encoding="utf-8", errors="ignore")[:1200]
            break
    return {"dir": str(d), "files": files, "readme_or_report_head": head}


def build_public(item: str, wr: Path) -> "tuple[dict, dict, str]":
    if item in ("T1-3", "T1-2", "T1-5"):
        loop = _load(wr / "loop_result.json") or {}
        pack = _load(wr / "pack_result.json") or {}
        acc = loop.get("acceptance") or {}
        title = ("Gazebo Harmonic 官方入门样例复现包" if item == "T1-3"
                 else ("MuJoCo 接触推动复现包（fresh actor，宿主隐藏变体）"
                       if item == "T1-2" else
                       "RoboCasa 官方厨房任务复现包（fresh actor，宿主隐藏变体）"))
        task = {"task_id": item, "title": title}
        summary = {"deliverable": "复现包（README + 入口 + manifest v1）",
                   "acc_level": acc.get("level"), "acc_verdict": acc.get("verdict"),
                   "acc_detail": acc.get("detail"),
                   "pack_files": pack.get("files"), "manifest_sha": pack.get("manifest_sha"),
                   "pack_contents": _pack_digest(wr),
                   "hidden_variant_note": (
                       ("隐藏变体由宿主自建（块 2.0 m/1.5 kg + 球，x 偏移 5 cm，异世界）；"
                        "按契约只比对 box_z_final（同义物理量）")
                       if item == "T1-3" else
                       (("隐藏变体由宿主自建且不披露：立方体质量 ×2、挡块与目标盒各 +5 cm；"
                         "期望 obj_end_x = wall_x' − cube_half，容差 rel 5%；"
                         "须与固定步数真实步进、宿主独立复跑三者合读")
                        if item == "T1-2" else
                        ("隐藏变体由宿主自建且不披露：split=target（不同厨房场景分布），"
                         "seed=7；期望仍真实步进（sim_time 前进、步数完整），"
                         "须与官方样例、宿主独立复跑三者合读"))),
                   "loop": {k: loop.get(k) for k in
                            ("sessions", "repairs", "assisted", "first_failure")}}
        return task, summary, "engineering"
    loop = _load(wr / "loop_result.json") or {}
    acc = loop.get("acceptance") or {}
    titles = {
        "T2-6": "触觉传感器仿真建模（法向力实证 / 剪切力设计）",
        "T2-3": "软体仿真 pipeline（形变真实性 / 实时性）",
        "T2-4": "千台数字孪生（分布式架构 / 状态同步）",
        "T1-5": "RoboCasa 官方环境复现",
        "T2-5": "厨房倒水：流体动力学（SPH/PBD）引入与刚体耦合",
    }
    task = {"task_id": item, "title": titles.get(item, item)}
    summary = {"deliverable": "答案报告 report.md + 宿主实证 study JSON",
               "acc_level": acc.get("level"), "acc_verdict": acc.get("verdict"),
               "acc_detail": acc.get("detail"),
               "audited_claims": [{k: c.get(k) for k in ("id", "role", "metric", "verdict")}
                                  for c in (loop.get("claims") or [])
                                  if c.get("verdict_source") == "host"],
               "rejected_claims": [{"id": c.get("id"), "role": c.get("role"),
                                    "reason": "not_host_audited"}
                                   for c in (loop.get("claims") or [])
                                   if c.get("verdict_source") != "host"],
               "loop": {k: loop.get(k) for k in
                        ("sessions", "repairs", "assisted", "first_failure")}}
    return task, summary, "question"


def evidence_for(item: str, wr: Path) -> dict:
    ev_path = wr / "review_evidence.json"
    if ev_path.is_file():
        return json.loads(ev_path.read_text(encoding="utf-8"))
    return {"note": "宿主证据表未生成（review_evidence.json 缺失）"}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Track 交付件双审")
    ap.add_argument("--item", required=True,
                    choices=("T1-3", "T1-2", "T2-6", "T2-3", "T1-5", "T2-4", "T2-5"))
    ap.add_argument("--fake", action="store_true", help="零付费（确定性假 reviewer）")
    ap.add_argument("--root", default="", help="证据根覆盖（S2f 用 rsi_s2f/evidence/<item>）")
    ap.add_argument("--namespace", default="s2e",
                    choices=("s2e", "s2f", "s2g", "s2h"))
    ap.add_argument("--batch", default="", help="覆盖批次 id（如仪器修复补审批次）")
    args = ap.parse_args(argv)
    wr = Path(args.root) if args.root else (rsi_s2e_first_batch_dir() / args.item)
    task, summary, kind = build_public(args.item, wr)
    evidence = evidence_for(args.item, wr)
    extra = {}
    if isinstance(evidence, dict):
        for k in ("role_evidence", "environment", "repro_commands"):
            if k in evidence:
                extra[k] = evidence[k]
        re_ = extra.get("role_evidence")
        if isinstance(re_, list):       # 证据文件里是列表 → 包内要映射
            extra["role_evidence"] = {
                str(r.get("role")): {"verdict": r.get("verdict"),
                                     "evidence": r.get("evidence")}
                for r in re_ if isinstance(r, dict) and r.get("role")}
    packs = {ch: RT.build_pack(instance_id=f"{args.item}-review", kind=kind, channel=ch,
                               task=task, public_summary=summary, evidence=evidence,
                               **extra)
             for ch in RT.CHANNELS}
    if args.fake:
        chans = {ch: RT.run_channel(RT.fake_call_factory(packs[ch]), pack=packs[ch],
                                    channel=ch) for ch in RT.CHANNELS}
        merged = RT.merge_channels(instance_id=args.item, channel_a=chans["channel_a"],
                                   channel_b=chans["channel_b"])
    else:
        from orchestrator.gateway.quota_ledger import (RSI_S2F_NAMESPACE,
                                                       RSI_S2G_NAMESPACE,
                                                       billing_context as _bc)
        if args.namespace == "s2h":
            # RSI-S2h：阶段 1 T2-4 双审（段 2 = s2h_twin，帽 8）
            from orchestrator.gateway.quota_ledger import RSI_S2H_NAMESPACE
            ns, batch, task, cap = (RSI_S2H_NAMESPACE,
                                    args.batch or "s2h-twin-review", 2, 8)
            ledger = QuotaLedger.rsi_s2h()
        elif args.namespace == "s2g":
            seg = 2                     # S2g 段 2 = s2g_review（帽 16）
            ns, batch, task, cap = (RSI_S2G_NAMESPACE,
                                    args.batch or "s2g-review", seg, 16)
            ledger = QuotaLedger.rsi_s2g()
        elif args.namespace == "s2f":
            seg = {"T2-6": 1, "T2-3": 2, "T1-5": 3, "T2-4": 4, "T1-2": 6}.get(args.item, 1)
            caps = {1: 8, 2: 4, 3: 8, 4: 4, 6: 8}
            ns, batch, task, cap = (RSI_S2F_NAMESPACE,
                                    args.batch or f"s2f-review-task{seg}", seg,
                                    caps[seg])
            ledger = QuotaLedger.rsi_s2f()
        else:
            ns, batch, task, cap = RSI_S2E_NAMESPACE, (args.batch or BATCH_S2E), 2, 16
            ledger = QuotaLedger.rsi_track()
        try:
            write_approval(batch_id=batch, task=task, stage="coding_debug", approved=cap,
                           beyond_normal=False,
                           note=f"{args.namespace} 交付件双审（自批）", namespace=ns)
        except Exception as exc:                              # noqa: BLE001
            print(f"批准件复用：{exc}")
        gw = ModelGateway(max_attempts=1, ledger=ledger)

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
        with billing_context(task=task, batch_id=batch):
            for ch in ("channel_a", "channel_b"):
                chans[ch] = RT.run_channel(call_factory(packs[ch]), pack=packs[ch],
                                           channel=ch)
        merged = RT.merge_channels(instance_id=args.item, channel_a=chans["channel_a"],
                                   channel_b=chans["channel_b"])
    doc = {"item": args.item, "kind": kind, "merged": merged,
           "pack_shas": {ch: packs[ch]["pack_sha256"] for ch in packs}}
    path = wr / "review.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"item": args.item, "verdict": merged["verdict"],
                      "channel_a": merged.get("channel_a"),
                      "channel_b": merged.get("channel_b"), "path": str(path)},
                     ensure_ascii=False))
    return 0 if merged["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
