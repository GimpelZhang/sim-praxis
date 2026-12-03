#!/usr/bin/env python3
"""R2' 基线预检：host 研究噪声/偏置表征门（零 LLM；design 2026-12-03 裁定）。

旧统计量（max-of-三元组 × N=5）是极值统计量，两轮闸可同机翻转（D'3 4.27→1.72），
不能当门用。本版按通道 B 设计：
  * 保留 median-of-3 作为**测量/复跑估计量**；
  * 每任务采 N≥10 次 host 研究，分解 **bias=(median−frozen)/frozen** 与
    **dispersion=1.4826·MAD/|frozen|**（另报 IQR）；
  * **预注册假阳性目标** ALPHA=0.05：所有 C(N,3) 个 median-of-3 三元组中超出
    容差的比例必须 ≤ ALPHA；
  * 判定（design 2026-12-03 裁 X）：**fp_triples ≤ alpha=0.05 是唯一 pass 主判据**，
    margin=tol/max|median3-frozen| 仅作安全性描述、不参与 pass/fail；单侧偏置
    （符号检验 p≤0.01 或幅度判据）→ `recalibrate`；FP 不达标且噪声底<50% 且
    **有效容差 max(CI,2×噪声底) 下 fp_triples≤alpha** → `pass_noise_floor`
    （tolerance_source=noise_floor_2x，逐任务进 LOCK；`2×噪声底≥max|偏差|` 仅为
    描述性 margin，不进 AND——design 2026-12-03 裁）；否则 `improve_precision`。
  * 容差公式本身不动（CI×2 / 25% 回落）；噪声底规则只替换**该任务**的复跑容差；
    登记噪声底 = 总量测噪声 sqrt(max 批内离散² + 批间漂移²)（noise_floors.json）。
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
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

SCHEMA = "simpraxis.rsi_s2h.noise_gate.v2"
MIN_RUNS = 10
MIN_MARGIN = 2.0
ALPHA = 0.05          # 预注册假阳性目标（median-of-3 三元组越容差比例上限）
NOISE_FLOOR_CAP = 0.5


def _value(m: dict, path: "tuple[str, ...]"):
    cur = m
    for k in path:
        cur = cur.get(k) if isinstance(cur, dict) else None
    return cur


def _tolerance(variant: str, m: dict, path: "tuple[str, ...]",
               frozen: float) -> "tuple[float, str]":
    ci = RB._ci_for(variant, m, path)
    if ci is not None:
        half = (float(ci["upper"]) - float(ci["lower"])) / 2.0
        ref = float(ci.get("ratio", frozen)) if variant == "T1" else float(frozen)
        return abs(2.0 * half / ref), "study_ci_x2"
    return RB._TOL_FALLBACK, "fallback_25pct"


def _git_head() -> str:
    import subprocess
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


def _evaluate(item: dict, study: dict, variant: str,
              samples: "list[float]", reps: "int | None" = None,
              registered_floor: "dict | None" = None
              ) -> "tuple[dict, dict | None]":
    path = RB._COMPARE_KEY.get(variant, ())
    rec = {"id": item["id"], "variant": variant, "key": ".".join(path),
           "reps": (int(reps) if reps is not None else int(S.REPS))}
    if not path:
        rec.update({"error": "NO_COMPARE_KEY", "decision": "fail"})
        return rec, None
    frozen = _value(study["measurements"], list(path))
    if frozen is None:
        rec.update({"error": "NO_COMPARE_KEY", "decision": "fail"})
        return rec, None
    frozen = float(frozen)
    if abs(frozen) < 1e-12:
        rec.update({"error": "ZERO_BASELINE", "decision": "fail"})
        return rec, None
    samples = [float(x) for x in samples]
    med = statistics.median(samples)
    bias = (med - frozen) / frozen
    mad = 1.4826 * statistics.median([abs(x - med) for x in samples])
    disp = mad / abs(frozen)
    q = statistics.quantiles(samples, n=4)
    iqr = (q[2] - q[0]) / abs(frozen)
    tol, source = _tolerance(variant, study["measurements"], path, frozen)
    devs = [abs(x - frozen) / abs(frozen) for x in samples]
    fp_single = sum(1 for d in devs if d > tol) / len(devs)
    triples = [statistics.median(t) for t in itertools.combinations(samples, 3)]
    tdevs = [abs(t - frozen) / abs(frozen) for t in triples]
    fp_triples = sum(1 for d in tdevs if d > tol) / len(tdevs)
    max_dev = max(tdevs)
    margin = (tol / max_dev) if max_dev > 0 else 1e9
    same_side = all(x > frozen for x in samples) or all(x < frozen for x in samples)
    # 符号检验（通道 B）：N 个样本全同侧的概率 p=2·(1/2)^N；p<=0.01 即判单侧偏置，
    # 不做 2×disp 幅度阈值（重尾离群会抬高 disp 掩盖偏置）。N=10 → p=0.00195。
    sign_p = 2.0 * (0.5 ** len(samples)) if same_side else 1.0
    bias_driven = bool(same_side and (
        sign_p <= 0.01 or abs(bias) > max(2.0 * disp, 0.5 * tol)))
    rec_sign = round(sign_p, 6)
    floor = disp
    rec.update({
        "frozen": frozen, "samples": samples, "n_runs": len(samples),
        "median": round(med, 6), "bias_rel": round(bias, 6),
        "dispersion_mad_rel": round(disp, 6), "iqr_rel": round(iqr, 6),
        # 评审 A：判据容差与有效容差分开记录（pass_noise_floor 时两者不同）
        "tolerance_ci": round(tol, 6), "tolerance_ci_source": source,
        "fp_rate_single_ci": round(fp_single, 4),
        "fp_rate_triples_ci": round(fp_triples, 4),
        "max_median3_dev": round(max_dev, 6),
        "tolerance": round(tol, 6), "tolerance_source": source,
        "fp_rate_single": round(fp_single, 4),
        "fp_rate_triples": round(fp_triples, 4),
        "margin": round(margin, 3),
        "same_side": same_side, "sign_p": rec_sign,
        "bias_driven": bias_driven,
        "noise_floor_rel": round(floor, 6),
    })
    override = None
    floor_source = "gate_dispersion"
    if registered_floor is not None:
        floor = float(registered_floor["rel"])
        floor_source = str(registered_floor.get("source") or "registered")
        rec["noise_floor_rel"] = round(floor, 6)
    rec["floor_source"] = floor_source
    eff_tol = max(tol, 2.0 * floor)   # 只放宽，不收窄（design 收敛令）
    rec["tolerance_effective_max"] = round(eff_tol, 6)
    eff_fp = sum(1 for d in devs if d > eff_tol) / len(devs)
    eff_tfp = sum(1 for d in tdevs if d > eff_tol) / len(tdevs)
    rec["fp_rate_single_effective"] = round(eff_fp, 4)
    rec["fp_rate_triples_effective"] = round(eff_tfp, 4)
    if bias_driven:
        rec["decision"] = "recalibrate"
    elif (eff_tol > tol + 1e-12 and floor < NOISE_FLOOR_CAP
          and eff_tfp <= ALPHA):
        # 预登记噪声底高于 CI 容差 → 一致性检查分辨率=2×登记噪声底。
        # rev16（design 2026-12-03 裁）：判定量=有效容差下的 FP≤α（裁 X 同款）；
        # 「2×噪声底 ≥ max|median3 偏差|」（margin≥1）仅作描述性记录，不进 AND
        # ——max 随 N 只增不减，拿它当 AND 永不收敛。
        rec["decision"] = "pass_noise_floor"
        rec["tolerance"] = round(eff_tol, 6)
        rec["tolerance_source"] = "noise_floor_2x"
        rec["margin"] = round(eff_tol / max_dev, 3) if max_dev else 1e9
        override = {"source": "noise_floor_2x", "tolerance": round(eff_tol, 6)}
    elif fp_triples <= ALPHA:
        # 裁 X：FP 主判据；margin 仅描述（不再作为 AND 条件）
        rec["decision"] = "pass"
    else:
        # rev16（design 裁）：原第二 pass_noise_floor 分支以「2×噪声底 ≥ max|偏差|」
        # 为 AND 且不查有效 FP——max 随 N 只增不减，此条件与裁 X 相抵；
        # 统一由上面 fp 主判据分支裁决，其余一律 improve_precision（→ 闸 fail）。
        rec["decision"] = "improve_precision"
    rec.setdefault("fp_rate_single_effective", rec["fp_rate_single_ci"])
    rec.setdefault("fp_rate_triples_effective", rec["fp_rate_triples_ci"])
    return rec, override


def _registered_floors() -> dict:
    path = rsi_s2h_baseline_prereg_dir() / "noise_floors.json"
    if path.is_file():
        doc = json.loads(path.read_text(encoding="utf-8"))
        # rev16：登记件为带 provenance 的文档（schema/policy/floors/refused），
        # 判定只消费 variant→{rel,...} 的扁平映射；兼容旧扁平格式。
        if isinstance(doc, dict) and isinstance(doc.get("floors"), dict):
            return doc["floors"]
        return doc
    return {}


def _evaluate_all(samples_by_id: "dict[str, list[float]]",
                  reps_by_id: "dict[str, int] | None" = None) -> dict:
    dset = RB._load(RB.rsi_s2h_baseline_prereg_path())
    floors = _registered_floors()
    pre = rsi_s2h_calibration_evidence_dir() / "precheck"
    tasks, overrides = [], {}
    for item in dset["items"]:
        study = RB._load(pre / item["study_file"])
        rec, ov = _evaluate(item, study, item["variant"],
                            samples_by_id[item["id"]],
                            (reps_by_id or {}).get(item["id"]),
                            floors.get(item["variant"]))
        tasks.append(rec)
        if ov:
            overrides[item["variant"]] = ov
    decisions = [t.get("decision") for t in tasks]
    ok = (all(d in ("pass", "pass_noise_floor") for d in decisions)
          and len(tasks) == len(dset["items"]))
    return {"schema": SCHEMA,
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "runs": min((t.get("n_runs", 0) for t in tasks), default=0),
            "min_runs": MIN_RUNS, "alpha": ALPHA, "min_margin": MIN_MARGIN,
            "git_head": _git_head(),
            "rules_sha256": RB._load(rsi_s2h_baseline_prereg_dir()
                                     / "lock.json")["rules_sha256"],
            "d_set_sha256": RB._sha(RB.rsi_s2h_baseline_prereg_path()),
            "tolerance_overrides": overrides, "tasks": tasks, "ok": ok}


def measure(*, runs: int = MIN_RUNS, study_fn=None) -> dict:
    if runs < MIN_RUNS:
        raise SystemExit(json.dumps({"refused": "RUNS_TOO_FEW", "runs": runs}))
    dset = RB._load(RB.rsi_s2h_baseline_prereg_path())
    fn = study_fn or (lambda v: S.full_study(v)["measurements"])
    samples_by_id, reps_by_id = {}, {}
    for item in dset["items"]:
        path = RB._COMPARE_KEY.get(item["variant"], ())
        samples, reps = [], None
        for _ in range(runs):
            m = fn(item["variant"])
            if reps is None:   # rev16：内部 blocks 随变体不同（T2 硬化=20）
                reps = int((m.get("ci_method") or {}).get("n_blocks") or S.REPS)
            if path:
                v = _value(m, list(path))
                samples.append(float(v) if v is not None else float("nan"))
        samples_by_id[item["id"]] = samples
        reps_by_id[item["id"]] = int(reps or S.REPS)
    return _evaluate_all(samples_by_id, reps_by_id)


def restamp(src: Path) -> dict:
    """用既有样本按**当前**（冻结后）策略重算判定并重绑 rules/d_set（零测量）。

    provenance：记录源闸 path/sha256、样本复用标志与时刻（评审 A/B：不得把
    restamp 当作取新样本；基线 manifest 会绑定本件 sha）。
    """
    src = Path(src)
    raw = src.read_bytes()
    old = json.loads(raw.decode("utf-8"))
    # 归档覆盖前的闸件，保住不可变链（评审 A）
    arch = src.with_name(src.stem + "." + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
                         + ".pre-restamp.json")
    arch.write_bytes(raw)
    samples_by_id = {t["id"]: [float(x) for x in t.get("samples") or []]
                     for t in old.get("tasks") or []}
    reps_by_id = {t["id"]: int(t.get("reps") or S.REPS)
                  for t in old.get("tasks") or []}
    rep = _evaluate_all(samples_by_id, reps_by_id)
    rep["restamp"] = {
        "source_path": str(arch),
        "pre_restamp_original_path": str(src),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "samples_reused": True,
        "at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    return rep


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="R2' host 研究噪声/偏置表征门（零 LLM）")
    ap.add_argument("--runs", type=int, default=MIN_RUNS)
    ap.add_argument("--out", default="")
    ap.add_argument("--restamp", default="",
                    help="用既有闸件的样本按当前策略重算判定（零测量）")
    args = ap.parse_args(argv)
    if args.restamp:
        rep = restamp(Path(args.restamp))
    else:
        if args.runs < MIN_RUNS:
            ap.error(f"--runs 必须 >= {MIN_RUNS}")
        rep = measure(runs=args.runs)
    out = Path(args.out) if args.out else (rsi_s2h_baseline_evidence_dir()
                                           / "noise_gate.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():   # 每次写前归档旧件（不可变链，评审 A/B）
        out.with_name(out.stem + "." + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
                      + ".prev.json").write_bytes(out.read_bytes())
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    # B1：具体 override 落预注册文件，由 LOCK build 冻结进 rules_bundle
    ov_path = rsi_s2h_baseline_prereg_dir() / "tolerance_overrides.json"
    ov_path.write_text(json.dumps(rep.get("tolerance_overrides") or {},
                                  ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
    ov_path.chmod(0o600)
    for t in rep["tasks"]:
        print(json.dumps({k: t.get(k) for k in
                          ("id", "key", "frozen", "median", "bias_rel",
                           "dispersion_mad_rel", "tolerance",
                           "tolerance_source", "fp_rate_triples", "margin",
                           "noise_floor_rel", "decision", "error")},
                         ensure_ascii=False), flush=True)
    print(json.dumps({"ok": rep["ok"], "overrides": rep["tolerance_overrides"],
                      "rules_sha256": rep["rules_sha256"][:12],
                      "out": str(out)}, ensure_ascii=False))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
