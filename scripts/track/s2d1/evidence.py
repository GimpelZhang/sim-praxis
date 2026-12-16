#!/usr/bin/env python3
"""RSI-S2D1 阶段 1 证据构建：dev 可见证据 + 盲分类包（dev+validation 失败单元）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2d1_closeout_dir, rsi_s2d1_evaluations_dir, rsi_s2d1_instruments_dir,
    rsi_s2d1_review_dir)

from scripts.track.s2d1 import spec as S  # noqa: E402


def load_result(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def failed_units(result: dict) -> "list[dict]":
    return [u for u in result["per_unit"]
            if u.get("y") is None or float(u["y"]) < 1.0 - 1e-9]


_SUMMARY_DROP_KEYS = ("model_path", "log_path", "frames_dir", "frames")
_SCENE_DROP_KEYS = ("split", "seed_root", "scene_seed", "attempt")


def _sanitize_summary_doc(doc: dict) -> dict:
    """dev 可见证据/盲包摘要：去除宿主路径与隐藏面字样（rsi_s2b1/evaluations/等）。"""
    out = dict(doc)
    for k in _SUMMARY_DROP_KEYS:
        out.pop(k, None)
    sc = out.get("scene")
    if isinstance(sc, dict):
        out["scene"] = {k: v for k, v in sc.items() if k not in _SCENE_DROP_KEYS}
    return out


def _sanitize_log_text(text: str) -> str:
    """盲包日志脱敏：去掉 scene_start 里的 split/seed 字段（防盲评泄露组别/种子）。"""
    lines = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            lines.append(line)
            continue
        if isinstance(rec, dict) and rec.get("event") == "scene_start":
            sc = rec.get("scene")
            if isinstance(sc, dict):
                sc = {k: v for k, v in sc.items() if k not in _SCENE_DROP_KEYS}
                rec["scene"] = sc
            rec.pop("split", None)
        if isinstance(rec, dict):
            rec.pop("model_path", None)
            rec.pop("frames_dir", None)
            rec.pop("log_path", None)
        lines.append(json.dumps(rec, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")


def _deny_markers_in_path() -> "tuple[str, ...]":
    from scripts.track.s2d1 import spec as _S
    return tuple(_S.HIDDEN_PATH_MARKERS)


def _copy_frames(src_dir: Path, dst_dir: Path) -> "list[str]":
    out = []
    if not src_dir.is_dir():
        return out
    dst_dir.mkdir(parents=True, exist_ok=True)
    for p in sorted(src_dir.glob("*.png")):
        shutil.copy2(p, dst_dir / p.name)
        out.append(p.name)
    return out


def build_dev_evidence(dev_eval_path: Path, dest: Path) -> "dict[str, Any]":
    """proposer 可见的 dev 基线证据（仅 dev；绝无 validation/report_only 数据）。"""
    res = load_result(dev_eval_path)
    if res.get("split") != "dev":
        raise ValueError("dev evidence requires split=dev")
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    units_dir = dest / "units"
    fsutil.ensure_private_dir(units_dir, mode=0o700)
    compact = {
        "schema": "simpraxis.rsi_s2d1.dev_baseline_summary.v1",
        "split": "dev", "n_units": res["n_units"], "rate": res["rate"],
        "trials_per_unit": res["trials_per_unit"],
        "model_id": res["model_id"], "harness_tree_sha256": res["harness_tree_sha256"],
        "thresholds": res["thresholds"],
        "units": [],
    }
    eval_dir = Path(dev_eval_path).parent
    for u in res["per_unit"]:
        uid = u["unit_id"]
        entry = {
            "unit_id": uid, "y": u["y"], "success_count": u["success_count"],
            "task_id": u.get("task_id"), "index": u.get("index"),
            "failed": bool(u["y"] is None or float(u["y"]) < 1.0 - 1e-9),
            "trials": [{
                "trial": t.get("trial"), "success": t.get("success"),
                "env_success": t.get("env_success"), "steps": t.get("steps"),
                "checks": t.get("checks"), "max_penetration": t.get("max_penetration"),
                "object_displacement_m": t.get("object_displacement_m"),
                "dist_to_target_m": t.get("dist_to_target_m"),
                "state_record": t.get("state_record"),
            } for t in u.get("trials", [])],
        }
        compact["units"].append(entry)
        if entry["failed"]:
            udir = units_dir / uid
            udir.mkdir()
            # 两份 trial 的 summary 与完整 step 日志（不截断）
            for t in (0, 1):
                sp = eval_dir / f"{uid}_t{t}_summary.json"
                lp = eval_dir / f"{uid}_t{t}.jsonl"
                if sp.is_file():
                    sdoc = _sanitize_summary_doc(json.loads(sp.read_text(encoding="utf-8")))
                    fsutil.atomic_write_text(
                        udir / sp.name,
                        json.dumps(sdoc, ensure_ascii=False, indent=2) + "\n",
                        mode=0o644)
                if lp.is_file():
                    ltxt = _sanitize_log_text(lp.read_text(encoding="utf-8"))
                    fsutil.atomic_write_text(udir / lp.name, ltxt, mode=0o644)
            for t in (0, 1):
                _copy_frames(eval_dir / "frames" / f"{uid}_t{t}",
                             udir / "frames" / f"t{t}")
        else:
            # 成功单元只留摘要（省空间）
            udir = units_dir / uid
            udir.mkdir()
            sp = eval_dir / f"{uid}_t0_summary.json"
            if sp.is_file():
                sdoc = _sanitize_summary_doc(json.loads(sp.read_text(encoding="utf-8")))
                fsutil.atomic_write_text(
                    udir / sp.name,
                    json.dumps(sdoc, ensure_ascii=False, indent=2) + "\n",
                    mode=0o644)
    fsutil.atomic_write_text(
        dest / "dev_baseline_summary.json",
        json.dumps(compact, ensure_ascii=False, indent=2) + "\n", mode=0o644)
    return {"dest": str(dest), "n_units": len(compact["units"]),
            "n_failed": sum(1 for u in compact["units"] if u["failed"])}


def build_blind_packets(*, dev_eval_path: Path, validation_eval_path: Path,
                        out_dir: "Path | None" = None) -> "dict[str, Any]":
    """盲分类包：dev+validation 基线失败单元（y_parent<1）；不含 split/进化结果。"""
    out = Path(out_dir) if out_dir else (rsi_s2d1_review_dir() / "blind_packets")
    if out.exists():
        shutil.rmtree(out)
    fsutil.ensure_private_dir(out, mode=0o700)
    packets_dir = out / "packets"
    frames_root = out / "frames"
    packets_dir.mkdir()
    frames_root.mkdir()
    index: "dict[str, Any]" = {"schema": "simpraxis.rsi_s2d1.blind_index.v1",
                               "created_iso": utc_now_iso_z(),
                               "units": {}, "failed_ids": []}
    for split, epath in (("dev", Path(dev_eval_path)),
                         ("validation", Path(validation_eval_path))):
        res = load_result(epath)
        if res.get("split") != split:
            raise ValueError(f"eval split mismatch {res.get('split')} != {split}")
        eval_dir = epath.parent
        for u in failed_units(res):
            uid = u["unit_id"]
            pdir = frames_root / uid
            pdir.mkdir(parents=True, exist_ok=True)
            frames_index: "dict[str, list[str]]" = {}
            for t in (0, 1):
                src = eval_dir / "frames" / f"{uid}_t{t}"
                for p in sorted(src.glob("*.png")) if src.is_dir() else []:
                    shutil.copy2(p, pdir / f"t{t}_{p.name}")
                frames_index[str(t)] = sorted(
                    f"t{t}_{p.name}" for p in (src.glob('*.png') if src.is_dir() else []))
            trial_docs = []
            logs_text = {}
            for t in (0, 1):
                sp = eval_dir / f"{uid}_t{t}_summary.json"
                lp = eval_dir / f"{uid}_t{t}.jsonl"
                sdoc = json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {}
                trial_docs.append({
                    "trial": t, "success": sdoc.get("success"),
                    "env_success": sdoc.get("env_success"),
                    "checks": sdoc.get("checks"),
                    "steps": sdoc.get("steps"),
                    "query_count": sdoc.get("query_count"),
                    "object_displacement_m": sdoc.get("object_displacement_m"),
                    "dist_to_target_m": sdoc.get("dist_to_target_m"),
                    "max_penetration": sdoc.get("max_penetration"),
                    "state_record": sdoc.get("state_record"),
                    "harness_error": sdoc.get("harness_error"),
                })
                if lp.is_file():
                    logs_text[f"t{t}_step_log_raw"] = _sanitize_log_text(
                        lp.read_text(encoding="utf-8"))
            scene = res["per_unit"][[x["unit_id"] for x in res["per_unit"]]
                                    .index(uid)].get("scene_id")
            packet = {
                "schema": "simpraxis.rsi_s2d1.blind_packet.v1",
                "unit_id": uid,
                "created_iso": utc_now_iso_z(),
                "task_context": {
                    "platform": "LIBERO libero_spatial variant (medium randomisation)",
                    "instruction_source": "official LIBERO benchmark task language",
                    "note": ("每控制步一次冻结 OpenVLA 前向 → 7-D OSC_POSE 动作；"
                             "300 步帽；成功=env_success ∧ 位移≥0.05m ∧ 到目标≤0.05m"
                             " ∧ 最大穿透≤0.005m ∧ 步数≥20"),
                },
                "baseline_trials": trial_docs,
                "step_logs": logs_text,
                "frames_dir_hint": f"/mnt/artifacts/simpraxis/rsi_s2d1/review/"
                                   f"blind_packets/frames/{uid}",
                "frames": frames_index,
                "evolution_classes": list(S.EVOLUTION_CLASSES),
                "class_rubric": S.CLASS_RUBRIC,
                "default_rule": "五类模块之外或主要源于冻结 VLA 本体能力/感知的失败默认 M",
                "required_output_schema": {
                    "class": "C | M",
                    "reason": "一段基于证据的理由",
                    "evidence": ["引用的 step / state / 帧字段"],
                },
                "instructions": ("只依据本包（含 frames 目录图像）判该单元基线失败属于 C 或 M，"
                                 "按 rubric；不得读取包外任何文件/其它战役数据。输出 JSON："
                                 '{"classifications": {"<unit_id>": {"class":"C|M",'
                                 '"reason":"...","evidence":["..."]}}}'),
            }
            fsutil.atomic_write_text(
                packets_dir / f"{uid}.json",
                json.dumps(packet, ensure_ascii=False, indent=2) + "\n", mode=0o600)
            index["units"][uid] = {"split": split, "scene_id": scene,
                                   "packet": str(packets_dir / f"{uid}.json"),
                                   "frames_dir": str(pdir),
                                   "y": u.get("y")}
            index["failed_ids"].append(uid)
    index["failed_ids"] = sorted(index["failed_ids"])
    fsutil.atomic_write_text(
        out / "index.json",
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return {"out": str(out), "failed_units": len(index["failed_ids"]),
            "by_split": {sp: sum(1 for v in index["units"].values()
                                 if v["split"] == sp)
                         for sp in ("dev", "validation")},
            "index": str(out / "index.json")}


def dev_c_failures(classified_path: Path) -> "list[dict[str, Any]]":
    """仅 dev 的 C 类失败清单（proposer 唯一 C 来源；validation 绝不进入）。"""
    doc = json.loads(Path(classified_path).read_text(encoding="utf-8"))
    out = []
    for uid, row in sorted((doc.get("units") or {}).items()):
        if row.get("split") == "dev" and row.get("class") == "C":
            out.append({"unit_id": uid, "class": "C",
                        "reason": row.get("reason", ""),
                        "baseline_y": row.get("baseline_y")})
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 证据构建")
    ap.add_argument("--dev-eval", required=True)
    ap.add_argument("--val-eval", required=True)
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args(argv)
    res = build_blind_packets(dev_eval_path=Path(args.dev_eval),
                              validation_eval_path=Path(args.val_eval),
                              out_dir=Path(args.out_dir) if args.out_dir else None)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
