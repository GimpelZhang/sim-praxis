#!/usr/bin/env python3
"""E3 机制忠实盲评：构建盲评包（不含读数）与合并双通道评分。"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2r1_instruments_dir, rsi_s2r1_review_dir  # noqa: E402

REPRO = Path("/mnt/assets/simpraxis/rsi_s2r1/real2worlds2real-repro")
CODE_PATHS = [
    "train_act/point_act_cvae.py", "train_act/train.py",
    "train_act/il/act_policy.py", "train_act/il/point_features.py",
    "train_act/il/pointnext_encoder.py",
    "dp_dp3", "bodex_curobo", "repro",
]


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def build_packet(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for rel in CODE_PATHS:
        p = REPRO / rel
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts and not f.name.endswith((".pyc", ".pt", ".npz")):
                    files.append(f)
        elif p.is_file():
            files.append(p)
    entries = []
    pkg = out / "code"
    if pkg.exists():
        shutil.rmtree(pkg)
    for f in files:
        rel = f.relative_to(REPRO)
        if rel.parts[0] == "repro" and any(k in f.name for k in ("experiment", "worker", "playbook")):
            pass
        dst = pkg / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
        entries.append({"relpath": str(rel), "sha256": _sha(dst), "bytes": dst.stat().st_size})
    checklist = json.loads((rsi_s2r1_instruments_dir() / "blind_review_checklist.json").read_text(encoding="utf-8"))
    doc = {
        "schema": "simpraxis.s2r1.blind_packet.v1",
        "created_at_iso": utc_now_iso_z(),
        "blind_to_results": True,
        "notice": "本包只含代码与命令原文，不含任何训练读数/成功率/结果 JSON；请仅按代码与论文方法对照打分。",
        "reproduction_repo": str(REPRO),
        "commands": [
            "python repro/act_experiment.py  (A3-1: act_prep -> train -> station Policy)",
            "python repro/dp_experiment.py   (A3-2: DP/DP3 + DAgger)",
            "python repro/bodex_experiment.py (A3-3: BODex/cuRobo/ENPIRE preflight)",
        ],
        "files": entries,
        "checklist_items": checklist.get("items", []),
        "scoring_schema": {
            "channel": "A or B",
            "scores": {"<item id>": {"pass": 1, "note": "代码行/证据"}},
            "high_findings": [],
            "summary": "..."
        },
    }
    (out / "packet.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"packet": str(out / "packet.json"), "files": len(entries),
            "checklist_items": len(doc["checklist_items"]), "packet_sha256": _sha(out / "packet.json")}


def merge(channel_a: Path, channel_b: Path, out: Path, adjudication: Path | None = None) -> dict:
    items = [it["id"] for it in json.loads(
        (rsi_s2r1_instruments_dir() / "blind_review_checklist.json").read_text(encoding="utf-8"))["items"]]
    A = json.loads(channel_a.read_text(encoding="utf-8"))
    B = json.loads(channel_b.read_text(encoding="utf-8"))
    adj = json.loads(adjudication.read_text(encoding="utf-8")) if adjudication and adjudication.is_file() else {}
    scores = {}
    disagreements = []
    for item in items:
        a = int(A.get("scores", {}).get(item, {}).get("pass", 0))
        b = int(B.get("scores", {}).get(item, {}).get("pass", 0))
        if a == b:
            final = a
        else:
            key = f"{item}"
            if key in adj:
                final = int(adj[key]); resolved = True
            else:
                final = 0; resolved = False
            disagreements.append({"item": item, "A": a, "B": b, "adjudicated": resolved,
                                  "final": final})
        scores[item] = {"A": a, "B": b, "final": final}
    n = len(items)
    ra = sum(v["A"] for v in scores.values()) / n
    rb = sum(v["B"] for v in scores.values()) / n
    rf = sum(v["final"] for v in scores.values()) / n
    highs = (A.get("high_findings") or []) + (B.get("high_findings") or [])
    unresolved_high = [d for d in disagreements if not d["adjudicated"] and (
        d["A"] == 0 or d["B"] == 0) and any(d["item"] in str(h) for h in highs)]
    e3_pass = ra >= 0.8 and rb >= 0.8 and not unresolved_high
    doc = {"schema": "simpraxis.s2r1.blind_review_merged.v1", "created_at_iso": utc_now_iso_z(),
           "n_items": n, "pass_rates": {"A": ra, "B": rb, "final": rf},
           "scores": scores, "disagreements": disagreements,
           "e3_pass": e3_pass, "e3_criteria": "both channel pass_rate>=0.8 and no HIGH unresolved disagreement",
           "blind_to_results": True}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-packet")
    b.add_argument("--out", default=str(Path(rsi_s2r1_review_dir()) / "blind_packet"))
    m = sub.add_parser("merge")
    m.add_argument("--channel-a", required=True)
    m.add_argument("--channel-b", required=True)
    m.add_argument("--adjudication", default=str(Path(rsi_s2r1_review_dir()) / "blind_adjudication.json"))
    m.add_argument("--out", default=str(Path(rsi_s2r1_review_dir()) / "blind_review_merged.json"))
    args = ap.parse_args(argv)
    if args.cmd == "build-packet":
        print(json.dumps(build_packet(Path(args.out)), ensure_ascii=False))
        return 0
    doc = merge(Path(args.channel_a), Path(args.channel_b), Path(args.out), Path(args.adjudication))
    print(json.dumps({"e3_pass": doc["e3_pass"], "pass_rates": doc["pass_rates"],
                      "disagreements": doc["disagreements"]}, ensure_ascii=False))
    return 0 if doc["e3_pass"] else 2


if __name__ == "__main__":
    sys.exit(main())
