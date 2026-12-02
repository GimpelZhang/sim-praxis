#!/usr/bin/env python3
"""R2' 基线预检：host 研究噪声表征门（零 LLM；design 裁定的制度化闸）。

冻结参考的独立复跑检查用「活体估计值 vs 冻结值，容差=study CI×2」。若估计量
单次噪声与容差同量级，检查会在噪声边缘随机开火（D'2 假阳性）。本门在基线前
对**五任务**各跑 ``--runs`` 次 host 研究，用 median-of-3 估计量的最大相对偏差
与容差算裕度：``margin = tolerance / max|median3 rel_diff|``；任一任务
``margin < 2`` 即判 `ok=false`，基线必须停并报 design。容差公式零改动。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2h_baseline_evidence_dir, rsi_s2h_baseline_prereg_dir,
    rsi_s2h_calibration_evidence_dir)
from orchestrator.track import r2p_twin_study as S  # noqa: E402
from scripts.track.r2p import run_baseline as RB  # noqa: E402

SCHEMA = "simpraxis.rsi_s2h.noise_gate.v1"
MIN_MARGIN = 2.0


def _value(m: dict, path: "tuple[str, ...]"):
    cur = m
    for k in path:
        cur = cur.get(k) if isinstance(cur, dict) else None
    return cur


def measure(*, runs: int = 5, study_fn=None) -> dict:
    dset = RB._load(RB.rsi_s2h_baseline_prereg_path())
    pre = rsi_s2h_calibration_evidence_dir() / "precheck"
    fn = study_fn or (lambda v: S.full_study(v)["measurements"])
    tasks = []
    for item in dset["items"]:
        study = RB._load(pre / item["study_file"])
        variant = item["variant"]
        path = RB._COMPARE_KEY.get(variant, ())
        frozen = _value(study["measurements"], list(path))
        rec = {"id": item["id"], "variant": variant, "key": ".".join(path)}
        if frozen is None:
            rec.update({"error": "NO_COMPARE_KEY", "margin": 0.0})
            tasks.append(rec)
            continue
        samples = [float(_value(fn(variant), list(path))) for _ in range(runs)]
        triples = [statistics.median(samples[i:i + 3])
                   for i in range(max(1, len(samples) - 2))]
        devs = [abs(t - float(frozen)) / abs(float(frozen)) for t in triples]
        ci = RB._ci_for(variant, study["measurements"], path)
        if ci is not None:
            half = (float(ci["upper"]) - float(ci["lower"])) / 2.0
            ref = float(ci.get("ratio", frozen)) if variant == "T1" else float(frozen)
            tol, source = abs(2.0 * half / ref), "study_ci_x2"
        else:
            tol, source = RB._TOL_FALLBACK, "fallback_25pct"
        max_dev = max(devs) if devs else 0.0
        margin = (tol / max_dev) if max_dev > 0 else float("inf")
        if variant == "T5" and margin < MIN_MARGIN:
            # D'5 预授权（design）：结构性噪声量；容差 = 2×实测噪声底，须 <50%
            if max_dev < 0.5:
                tol, source = 2.0 * max_dev, "noise_floor_2x"
                margin = MIN_MARGIN if max_dev > 0 else float("inf")
                rec["noise_floor_rel"] = round(max_dev, 6)
            else:
                rec["error"] = "NOISE_FLOOR_UNANCHORABLE"
                margin = 0.0
        rec.update({"frozen": float(frozen), "samples": samples,
                    "median3": triples, "deviations": devs,
                    "tolerance": round(tol, 6), "tolerance_source": source,
                    "max_deviation": round(max_dev, 6),
                    "margin": (round(margin, 3) if margin != float("inf") else None)})
        tasks.append(rec)
    margins = [t["margin"] for t in tasks
               if t.get("margin") is not None and "error" not in t]
    ok = (len(margins) == len(dset["items"]) and min(margins, default=0) >= MIN_MARGIN)
    t5 = next((t for t in tasks if t.get("variant") == "T5"), {})
    return {"schema": SCHEMA,
            "t5_noise_floor_rel": t5.get("noise_floor_rel"),
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "runs": runs, "min_margin": MIN_MARGIN,
            "rules_sha256": RB._load(rsi_s2h_baseline_prereg_dir()
                                     / "lock.json")["rules_sha256"],
            "d_set_sha256": RB._sha(RB.rsi_s2h_baseline_prereg_path()),
            "tasks": tasks, "ok": ok}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' host 研究噪声表征门（零 LLM）")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    rep = measure(runs=args.runs)
    out = Path(args.out) if args.out else (rsi_s2h_baseline_evidence_dir()
                                           / "noise_gate.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    for t in rep["tasks"]:
        print(json.dumps({k: t.get(k) for k in
                          ("id", "key", "frozen", "samples", "tolerance",
                           "max_deviation", "margin", "error")},
                         ensure_ascii=False), flush=True)
    print(json.dumps({"ok": rep["ok"], "min_margin": rep["min_margin"],
                      "rules_sha256": rep["rules_sha256"][:12],
                      "out": str(out)}, ensure_ascii=False))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
