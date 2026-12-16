#!/usr/bin/env python3
"""RSI-S2D1 战役编排辅助（轮次准备/选择/收尾/判件/环境检查）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2d1_closeout_dir, rsi_s2d1_evaluations_dir, rsi_s2d1_prereg_dir,
    rsi_s2d1_review_dir, rsi_s2d1_rounds_dir, rsi_s2d1_sentinel_dir,
    rsi_s2d1_sessions_dir)

from scripts.track.s2d1 import analyze as AN  # noqa: E402
from scripts.track.s2d1 import classify as CL  # noqa: E402
from scripts.track.s2d1 import evidence as EV  # noqa: E402
from scripts.track.s2d1 import proposer as PP  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _copy_harness(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    for name in S.MUTABLE_FILES:
        shutil.copy2(Path(src) / name, dst / name)
    if (Path(src) / "extra").is_dir():
        (dst / "extra").mkdir()
        for p in sorted((Path(src) / "extra").glob("*.py")):
            shutil.copy2(p, dst / "extra" / p.name)


def prep_round(*, round_id: str, parent_harness: Path, dev_eval_path: Path,
               classified_path: Path, history_path: "Path | None" = None) -> dict:
    rd = rsi_s2d1_rounds_dir() / round_id
    fsutil.ensure_private_dir(rd, mode=0o700)
    _copy_harness(parent_harness, rd / "parent" / "harness")
    ev_dir = Path(dev_eval_path).parent / "evidence_dev"
    if not (ev_dir / "dev_baseline_summary.json").is_file():
        EV.build_dev_evidence(Path(dev_eval_path), ev_dir)
    history = []
    hp = Path(history_path) if history_path else (rsi_s2d1_rounds_dir() / "history.json")
    if hp.is_file():
        history = json.loads(hp.read_text(encoding="utf-8"))
    gate = AN.stage1_gate(baseline_val_eval_path=Path(
        rsi_s2d1_evaluations_dir() / "baseline_val" / "eval_result.json"),
        classified_path=Path(classified_path))
    if gate["problems"]:
        raise SystemExit("STAGE1_GATE_INVALID: " + "; ".join(gate["problems"]))
    if gate["model_side_dominated"]:
        fsutil.atomic_write_text(
            rsi_s2d1_rounds_dir() / "stage1_gate.json",
            json.dumps(gate, ensure_ascii=False, indent=2) + "\n", mode=0o600)
        raise SystemExit(
            f"MODEL_SIDE_DOMINATED_STAGE1_GATE: validation C={gate['c_count']} < "
            f"{S.MODEL_SIDE_MIN_C}; evolution rounds must not run")
    fsutil.atomic_write_text(
        rsi_s2d1_rounds_dir() / "stage1_gate.json",
        json.dumps(gate, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    dev_c = EV.dev_c_failures(Path(classified_path))
    ws = PP.prepare_workspace(round_id=round_id, parent_harness=parent_harness,
                              dev_evidence_dir=ev_dir, dev_c_failures=dev_c,
                              history=history, round_dir=rd)
    meta = {"round_id": round_id, "created_iso": utc_now_iso_z(),
            "parent_harness": str(parent_harness),
            "parent_harness_tree_sha256": PP.harness_tree_sha(parent_harness),
            "dev_c_failures": len(dev_c), "workspace": ws["work"],
            "ev_dir": str(ev_dir)}
    fsutil.atomic_write_text(
        rd / "round_meta.json",
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return meta


def select_round(*, round_id: str, parent_eval: Path, child_eval: Path,
                 classified_path: Path) -> dict:
    rd = rsi_s2d1_rounds_dir() / round_id
    shadow_path = rd / "shadow" / "shadow_gate.json"
    if not shadow_path.is_file():
        raise SystemExit(f"shadow gate missing: {shadow_path}")
    meta = json.loads((rd / "round_meta.json").read_text(encoding="utf-8"))
    exp_parent = meta.get("parent_harness_tree_sha256")
    exp_child = None
    cand_h = rd / "proposer" / "work" / "harness"
    if cand_h.is_dir():
        exp_child = PP.harness_tree_sha(cand_h)
    doc = AN.select_round(round_id=round_id, parent_eval_path=Path(parent_eval),
                          child_eval_path=Path(child_eval),
                          shadow_path=shadow_path,
                          classified_path=Path(classified_path),
                          expected_parent_sha=exp_parent,
                          expected_child_sha=exp_child)
    fsutil.atomic_write_text(
        rd / "selection.json",
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def finalize_round(*, round_id: str,
                   sentinel_baseline_path: Path) -> dict:
    rd = rsi_s2d1_rounds_dir() / round_id
    meta = json.loads((rd / "round_meta.json").read_text(encoding="utf-8"))
    sel = json.loads((rd / "selection.json").read_text(encoding="utf-8"))
    pr_path = rd / "proposer_run.json"
    pr = json.loads(pr_path.read_text(encoding="utf-8")) if pr_path.is_file() else {}
    iso = (pr.get("isolation") or {}).get("verdict")
    val = pr.get("validation") or {}
    props = (val.get("proposal") or {})
    mech = props.get("mechanism_classes")
    cache_problems = list(sel.get("problems") or [])
    if iso != "CLEAN":
        cache_problems.append(f"PROPOSER_ISOLATION:{iso}")
    if val.get("ok") and iso == "CLEAN" and not cache_problems:
        work_h = rd / "proposer" / "work" / "harness"
        cand = rd / "candidate" / "harness"
        _copy_harness(work_h, cand)
    candidate_valid = bool(val.get("ok")) and iso == "CLEAN" and not cache_problems
    pending = bool(sel.get("gate_ok_pending_sentinel")) and candidate_valid
    sentinel_ok_after = None
    regression_voided = False
    inherited_final = False
    details: "dict[str, Any]" = {}
    if pending:
        base = json.loads(Path(sentinel_baseline_path).read_text(encoding="utf-8"))
        ok_all = True
        for chain in ("maniskill_closedloop", "mujoco_closedloop"):
            rp = rsi_s2d1_sentinel_dir() / chain / "runs" / f"round_{round_id}.json"
            if not rp.is_file():
                ok_all = False
                details[chain] = {"missing": str(rp)}
                continue
            rr = json.loads(rp.read_text(encoding="utf-8"))
            b_rec = base.get(chain) or {}
            b_rate = b_rec.get("rate")
            c_ok = (rr.get("rc") == 0 and int(rr.get("n", 0)) == 20
                    and b_rec.get("rc") == 0 and int(b_rec.get("n", 0)) == 20
                    and b_rate is not None and float(rr.get("rate", -1.0)) >= float(b_rate) - 1e-9)
            ok_all = ok_all and c_ok
            details[chain] = {"rate": rr.get("rate"), "baseline": b_rate,
                              "rc": rr.get("rc"), "n": rr.get("n"), "ok": c_ok,
                              "run_file": str(rp)}
        sentinel_ok_after = ok_all
        sel["sentinel_details"] = details
        if ok_all:
            inherited_final = True
        else:
            regression_voided = True
    elif sel.get("gate_ok_pending_sentinel") and not candidate_valid:
        cache_problems.append("PENDING_WITHOUT_VALID_CANDIDATE")
    doc = {
        "round_id": round_id,
        "finished_iso": utc_now_iso_z(),
        "parent_harness": meta["parent_harness"],
        "candidate_valid": candidate_valid,
        "mechanism_classes": mech,
        "proposal": props,
        "shadow_passed": sel.get("shadow_passed"),
        "selection": sel,
        "cache_problems": cache_problems,
        "sentinel_ok_after": sentinel_ok_after,
        "inherited_final": inherited_final,
        "regression_voided": regression_voided,
        "invalid_contaminated": iso != "CLEAN",
        "candidate_harness": (str(rd / "candidate" / "harness")
                              if (rd / "candidate" / "harness").is_dir() else None),
        "proposer_sessions": pr.get("session_count"),
        "proposer_elapsed_s": pr.get("elapsed_s"),
        "proposer_isolation": iso,
        "proposer_usage": [s.get("usage") for s in (pr.get("sessions") or [])],
    }
    fsutil.atomic_write_text(
        rd / "round.json", json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        mode=0o600)
    state_p = rsi_s2d1_rounds_dir() / "state.json"
    state = json.loads(state_p.read_text(encoding="utf-8")) if state_p.is_file() else {
        "current_parent_harness": meta["parent_harness"], "rounds": []}
    if inherited_final:
        cand = rd / "candidate" / "harness"
        if cand.is_dir():
            acc = rd / "accepted" / "harness"
            _copy_harness(cand, acc)
            state["current_parent_harness"] = str(acc)
    state["rounds"] = [r for r in state.get("rounds", [])
                       if r.get("round_id") != round_id]
    state["rounds"].append({
        "round_id": round_id, "inherited": inherited_final,
        "regression_voided": regression_voided,
        "shadow_passed": bool(sel.get("shadow_passed")),
        "mechanism_classes": mech,
        "summary": (props.get("summary") or "")[:400],
    })
    fsutil.atomic_write_text(
        state_p, json.dumps(state, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    hist = [{"round_id": r["round_id"], "inherited": r["inherited"],
             "shadow_passed": r["shadow_passed"],
             "mechanism_classes": r["mechanism_classes"],
             "summary": r["summary"]} for r in state["rounds"]]
    fsutil.atomic_write_text(
        rsi_s2d1_rounds_dir() / "history.json",
        json.dumps(hist, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def record_sentinel_baseline(tags: "dict[str, str] | None" = None) -> dict:
    tags = tags or {"maniskill_closedloop": "baseline",
                    "mujoco_closedloop": "baseline",
                    "isaaclab_pick": "baseline"}
    out: "dict[str, Any]" = {"created_iso": utc_now_iso_z()}
    for chain, tag in tags.items():
        sub = "isaaclab" if chain == "isaaclab_pick" else chain
        p = rsi_s2d1_sentinel_dir() / sub / "runs" / f"{tag}.json"
        if not p.is_file():
            raise SystemExit(f"missing sentinel baseline: {p}")
        out[chain] = json.loads(p.read_text(encoding="utf-8"))
    fsutil.atomic_write_text(
        rsi_s2d1_sentinel_dir() / "baseline.json",
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return out


def make_verdict_cmd(**kw) -> dict:
    doc = AN.make_verdict(**kw)
    closeout = rsi_s2d1_closeout_dir()
    fsutil.atomic_write_text(
        closeout / "s2d1_verdict.json",
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    fsutil.atomic_write_text(closeout / "report.md", AN.render_report(doc), mode=0o600)
    # H_k 规范产物契约
    hk_src = Path(kw.get("hk_harness_dir") or "")
    if hk_src.is_dir():
        dst = closeout / "Hk_CANONICAL"
        if dst.exists():
            shutil.rmtree(dst)
        _copy_harness(hk_src, dst)
        files = {}
        for p in sorted(dst.rglob("*")):
            if p.is_file():
                files[str(p.relative_to(dst))] = _sha(p)
        contract = {
            "schema": "simpraxis.rsi_s2d1.hk_contract.v1",
            "created_iso": utc_now_iso_z(),
            "verdict": doc["verdict"],
            "harness_tree_sha256": PP.harness_tree_sha(dst),
            "files": files,
            "mutable_surface": list(S.MUTABLE_FILES),
            "mechanism_classes": list(S.EVOLUTION_CLASSES),
            "interface": S.HARNESS_INTERFACE_NOTE,
            "accumulation_unit": ("可执行模块（harness/ 五类模块 + params.json）——"
                                  "积累单位=代码与契约，非散文（R3 约束）"),
        }
        fsutil.atomic_write_text(
            closeout / "Hk_CONTRACT.json",
            json.dumps(contract, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def write_env_check() -> dict:
    def _containers():
        try:
            out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                                 capture_output=True, text=True, timeout=30).stdout
            return [x for x in out.splitlines() if x.strip()]
        except Exception:  # noqa: BLE001
            return []
    def _gpu():
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=30).stdout
            return sum(int(x.strip()) for x in out.splitlines() if x.strip())
        except Exception:  # noqa: BLE001
            return None
    try:
        free = shutil.disk_usage("/mnt").free
    except OSError:
        free = None
    doc = {
        "created_iso": utc_now_iso_z(),
        "containers": _containers(),
        "gpu_used_mib": _gpu(),
        "disk_free_bytes": free,
        "origin_has_head": None,
    }
    try:
        out = subprocess.run(["git", "-C", str(REPO), "branch", "-r", "--contains", "HEAD"],
                             capture_output=True, text=True).stdout
        doc["origin_has_head"] = any(x.strip().startswith("origin/") for x in out.splitlines())
        doc["head"] = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"],
                                     capture_output=True, text=True).stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    fsutil.atomic_write_text(
        rsi_s2d1_closeout_dir() / "env_check.json",
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    return doc


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 campaign helpers")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prep-round")
    p.add_argument("--round", required=True)
    p.add_argument("--parent-harness", required=True)
    p.add_argument("--dev-eval", required=True)
    p.add_argument("--classified", required=True)
    s = sub.add_parser("select-round")
    s.add_argument("--round", required=True)
    s.add_argument("--parent-eval", required=True)
    s.add_argument("--child-eval", required=True)
    s.add_argument("--classified", required=True)
    f = sub.add_parser("finalize-round")
    f.add_argument("--round", required=True)
    f.add_argument("--sentinel-baseline", default=str(rsi_s2d1_sentinel_dir() / "baseline.json"))
    g = sub.add_parser("stage1-gate")
    g.add_argument("--baseline-val-eval", default=str(
        rsi_s2d1_evaluations_dir() / "baseline_val" / "eval_result.json"))
    g.add_argument("--classified", default=str(
        rsi_s2d1_review_dir() / "classified_units.json"))
    sub.add_parser("record-sentinel-baseline")
    sub.add_parser("env-check")
    args = ap.parse_args(argv)
    if args.cmd == "prep-round":
        res = prep_round(round_id=args.round, parent_harness=Path(args.parent_harness),
                         dev_eval_path=Path(args.dev_eval),
                         classified_path=Path(args.classified))
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.cmd == "select-round":
        res = select_round(round_id=args.round, parent_eval=Path(args.parent_eval),
                           child_eval=Path(args.child_eval),
                           classified_path=Path(args.classified))
        if res.get("problems") or not res.get("gate"):
            print(json.dumps({"round_id": args.round,
                              "problems": res.get("problems"),
                              "gate_ok_pending_sentinel": False},
                             ensure_ascii=False, indent=2))
            return 3
        print(json.dumps({"round_id": args.round,
                          "shadow_passed": res["shadow_passed"],
                          "gate": {k: res["gate"][k] for k in (
                              "p_one_sided", "net_flip", "rate_parent", "rate_child",
                              "improved_units", "worsened_units", "inherit")},
                          "e2": {k: res["e2"][k] for k in (
                              "net_flip_c", "net_flip_m", "signature_holds")},
                          "gate_ok_pending_sentinel": res["gate_ok_pending_sentinel"]},
                         ensure_ascii=False, indent=2))
    elif args.cmd == "finalize-round":
        res = finalize_round(round_id=args.round,
                             sentinel_baseline_path=Path(args.sentinel_baseline))
        print(json.dumps({k: res[k] for k in (
            "round_id", "candidate_valid", "inherited_final", "regression_voided",
            "sentinel_ok_after", "mechanism_classes", "cache_problems")},
            ensure_ascii=False, indent=2))
    elif args.cmd == "stage1-gate":
        gate = AN.stage1_gate(baseline_val_eval_path=Path(args.baseline_val_eval),
                              classified_path=Path(args.classified))
        fsutil.atomic_write_text(
            rsi_s2d1_rounds_dir() / "stage1_gate.json",
            json.dumps(gate, ensure_ascii=False, indent=2) + "\n", mode=0o600)
        print(json.dumps(gate, ensure_ascii=False, indent=2))
    elif args.cmd == "record-sentinel-baseline":
        res = record_sentinel_baseline()
        print(json.dumps({k: (v.get("rate") if isinstance(v, dict) else v)
                          for k, v in res.items()}, ensure_ascii=False, indent=2))
    elif args.cmd == "env-check":
        print(json.dumps(write_env_check(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
