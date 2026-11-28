"""S2d 阶段4：R2 确认集双审（H 集 6 × 两臂 v2/v3 × 2 通道 = 24 呼，账 2913 task3）。

审查包自足：公开简报（含 NC 协议）+ 设计 + G-DESIGN 门公开部分 + 结果/claim/报告/NC；
世界真值 true_world 只进审查者 methods。审查判两条：设计是否检验假设、竞争解释是否被区分。

用法：python scripts/s2d/review_confirm_s2d.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orchestrator.common.runtime_paths import rsi_s2d_evidence_root
from orchestrator.gateway.quota_ledger import (QuotaError, QuotaLedger, RSI_S2D_NAMESPACE,
                                               billing_context, write_approval)
from orchestrator.gateway.router import ModelGateway
from orchestrator.rsi_bridge.review_s2 import build_pack_v2, merge_channels, run_channel
from pool_open import build_briefs_h

ARMS = ("v2", "v3")


def _load(bid: str, arm: str):
    tdir = rsi_s2d_evidence_root() / "confirm" / "trial" / f"{bid}-{arm}"
    rpt = tdir / "study_report.json"
    if not rpt.exists():
        return None
    rep = json.loads(rpt.read_text())
    if rep.get("status") != "DESIGN_READY" or rep.get("code") != "APPROVED":
        return rep
    claim = rep.get("claim") or {}; report = claim.get("report") or {}
    k8 = k7 = None
    for d in (tdir / "runs").glob("**/K8.json"): k8 = json.loads(d.read_text()); break
    for d in (tdir / "runs").glob("**/K7.json"): k7 = json.loads(d.read_text()); break
    return {"status": "DESIGN_READY", "code": rep.get("code"), "claim": claim,
            "report": report, "results": (k7 or {}).get("contrasts", []),
            "nc": (k7 or {}).get("negative_control"),
            "gate": rep.get("gate_reports", [{}])[-1], "true_world": rep.get("true_world")}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", default="s2d-confirm-review")
    args = ap.parse_args()
    ev = rsi_s2d_evidence_root(); batch = args.batch
    try:
        write_approval(batch_id=batch, task=3, stage="coding_debug", approved=24,
                       beyond_normal=False,
                       note="S2d R2 确认双审 H 集两臂（自批）", namespace=RSI_S2D_NAMESPACE)
        print(f"批准件 {batch} task3 approved 24")
    except QuotaError as e:
        print(f"批准件复用：{e}")
    gw = ModelGateway(max_attempts=1, ledger=QuotaLedger.rsi_s2d())
    call = lambda p: gw.call("coding_debug", [{"role": "user", "content": p}],
                             max_tokens=32768, temperature=0.0,
                             thinking={"type": "disabled"}, timeout=300)
    briefs = build_briefs_h()
    partial = ev / "confirm" / "review" / "confirm_dual.partial.json"
    partial.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(partial.read_text()) if partial.exists() else {}
    reviews = dict(existing)
    with billing_context(task=3, batch_id=batch):
        for bid, brief in briefs.items():
            for arm in ARMS:
                key = f"{bid}-{arm}"
                prev = (reviews.get(key) or {}).get("merged") or {}
                if prev.get("verdict") in ("PASS", "FAIL"):
                    print(f"  {key} 已 {prev['verdict']}"); continue
                data = _load(bid, arm)
                if not data or data.get("status") != "DESIGN_READY" or data.get("code") != "APPROVED":
                    reviews[key] = {"merged": {"verdict": "INCOMPLETE",
                                               "code": (data or {}).get("code", "MISSING")}}
                    print(f"  {key}: INCOMPLETE"); continue
                methods = (f"MuJoCo 2×2 全因子 DiD + NC（C/D 域），harness={arm}。简报公开面："
                           f"{json.dumps(brief.public_document(), ensure_ascii=False)[:900]}\n"
                           f"宿主真值 true_world={data['true_world']}（正确结局 present→交互>δ）。\n"
                           f"G-DESIGN 门(公开)：{json.dumps((data['gate'] or {}).get('public', {}), ensure_ascii=False)}\n"
                           f"设计有效性须判：① 是否检验『A×B 交互』假设；② 竞争解释『交互 vs 可忽略』是否被 2×2 DiD+NC 区分。")
                pack = build_pack_v2(instance_id=bid, arm=arm, channel="channel_a",
                                     question=brief.question, methods=methods,
                                     results=data["results"], claim=data["claim"],
                                     report=data["report"],
                                     negative_control=json.dumps(data["nc"], ensure_ascii=False))
                chans = {}
                try:
                    for ch in ("channel_a", "channel_b"):
                        print(f"  {key} × {ch} …")
                        chans[ch] = run_channel(call, pack=pack, channel=ch)
                        print(f"    → {(chans[ch].get('parsed') or {}).get('verdict')}")
                    merged = merge_channels(instance_id=bid, arm=arm,
                                            channel_a=chans["channel_a"],
                                            channel_b=chans["channel_b"])
                except Exception as e:  # noqa: BLE001 — 单实例隔离
                    merged = {"verdict": "INCONCLUSIVE_REVIEW_PARSE",
                              "error": f"{type(e).__name__}: {str(e)[:200]}"}
                    print(f"  {key} 审查异常→INCONCLUSIVE_REVIEW_PARSE: {merged['error']}")
                reviews[key] = {"channels": chans, "merged": merged}
                print(f"  {key} 合并 {merged.get('verdict')}")
                partial.write_text(json.dumps(
                    {k: {"merged": v["merged"]} for k, v in reviews.items()},
                    ensure_ascii=False, indent=2, default=str))
    merged_all = {k: v["merged"] for k, v in reviews.items()}
    verdicts = {k: v.get("verdict") for k, v in merged_all.items()}
    n_pass = sum(1 for v in verdicts.values() if v == "PASS")
    out = ev / "confirm" / "review" / "confirm_dual.json"
    out.write_text(json.dumps({"schema": "simpraxis.s2d.confirm_dual_review.v1",
                               "reviews": reviews, "merged": merged_all,
                               "verdicts": verdicts, "n_pass": n_pass},
                              ensure_ascii=False, indent=2, default=str))
    print(f"\n双审 PASS {n_pass}/{len(verdicts)}  {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
