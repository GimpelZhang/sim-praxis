#!/usr/bin/env python3
"""RSI-S2-E1 宿主侧隐藏判分 runner（AC-03/AC-13；零 LLM）。

对 actor 交付件在**隐藏验证集**上判分：
* 诊断/校准/稳定 CLI 交付件在一次性隔离容器（network none，只读 solution /
  输入、可写 out）中对每个隐藏输入目录执行；
* Q1 静态读取 solution/dr_config.json 并计算覆盖判据；
* 构建逐例矩阵、按预注册阈值判定通过/失败类、核对 claims 与四段式报告。

`failure_classes` 只含本题证据支持的类；`pass` 当且仅当无失败类。
所有阈值来自 ``spec.py``（LOCK 冻结单一真源）。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

import numpy as np

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2e1_instruments_dir, rsi_s2e1_root)

from scripts.track.s2e1 import build_instruments as BI  # noqa: E402
from scripts.track.s2e1 import gen_q10  # noqa: E402
from scripts.track.s2e1 import spec as S  # noqa: E402

DOCKER_TOOL_TIMEOUT_S = 90
PER_CASE_TIMEOUT_S = 90


def _instr_root(root: "Path | None" = None) -> Path:
    return Path(root) if root else rsi_s2e1_instruments_dir()


def _load_truth(question: str, root: "Path | None" = None) -> "dict[str, Any]":
    p = _instr_root(root) / question / "hidden" / "truth.json"
    return json.loads(p.read_text(encoding="utf-8"))


def hidden_markers(question: str, root: "Path | None" = None
                   ) -> "list[str]":
    """隔离哨兵附加标记：隐藏目录路径 + 隐藏 case_id 列表。"""
    truth = _load_truth(question, root)
    out = [str(_instr_root(root) / question / "hidden")]
    out.extend(str(cid) for cid in truth.get("case_ids", []))
    return out


# ---------------------------------------------------------------------------
# 工具执行沙箱（一次性容器，network none；只读 solution/input，可写 out/work）
# ---------------------------------------------------------------------------

def _chmod_tree_readable(p: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
        os.chmod(dirpath, 0o755)
        for fn in filenames:
            fp = Path(dirpath) / fn
            if fp.is_symlink():
                continue
            try:
                os.chmod(fp, 0o644)
            except OSError:
                pass


def _tree_unsafe(root: Path) -> "list[tuple[str, str]]":
    """solution 树内任何符号链接或非常规文件（评审 HIGH：绝不跟随链接）。"""
    hits: "list[tuple[str, str]]" = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in list(dirnames) + list(filenames):
            p = Path(dirpath) / name
            if p.is_symlink():
                hits.append(("symlink", str(p)))
            elif not p.is_dir() and not p.is_file():
                hits.append(("special", str(p)))
    return hits


def _tree_size(root: Path, limit: int = 64 * 1024 * 1024) -> int:
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.is_symlink():
                continue
            try:
                total += p.stat().st_size
            except OSError:
                pass
            if total > limit:
                return total
    return total


def _read_output_json(out_p: Path, max_bytes: int = 10 * 1024 * 1024
                      ) -> "tuple[dict | None, str]":
    """安全读回 actor 输出 JSON：拒绝符号链接/非常规/超大文件。"""
    try:
        st = os.lstat(out_p)
    except OSError:
        return None, "NO_OUTPUT"
    import stat as _stat
    if not _stat.S_ISREG(st.st_mode):
        return None, "OUTPUT_NOT_REGULAR_FILE"
    if st.st_size > max_bytes:
        return None, "OUTPUT_TOO_LARGE"
    try:
        data = json.loads(out_p.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError, OSError, RecursionError,
            MemoryError):
        return None, "OUTPUT_INVALID_JSON"
    return (data if isinstance(data, dict) else None), (
        "" if isinstance(data, dict) else "OUTPUT_NOT_OBJECT")


def run_cli_cases(question: str, solution_dir: Path,
                  input_dirs: "Mapping[str, Path]", *,
                  exec_mode: str = "docker",
                  timeout_s: int = PER_CASE_TIMEOUT_S,
                  stage_parent: "Path | None" = None
                  ) -> "tuple[dict[str, dict[str, Any]], dict[str, Any]]":
    """在沙箱中对每个隐藏输入目录运行 actor CLI，返回 (results, meta)。

    results[case_id] = {"rc": int|None, "output": dict|None,
                        "stderr_tail": str, "timed_out": bool}
    """
    q = S.QUESTIONS[question]
    tool = q["tool"]
    sol = Path(solution_dir)
    if sol.is_symlink() or not sol.is_dir() or not (sol / tool).is_file() \
            or (sol / tool).is_symlink():
        return ({cid: {"rc": None, "output": None,
                       "stderr_tail": "MISSING_TOOL", "timed_out": False}
                 for cid in input_dirs}, {"missing_tool": True})
    if sol.is_dir():
        unsafe = _tree_unsafe(sol)
        if unsafe:
            # 评审 HIGH 修复：绝不跟随 actor solution/ 内符号链接/非常规文件
            # （可指向宿主隐藏 truth）。返回非法输出，由哨兵/调用方判污染。
            return ({cid: {"rc": 99, "output": None,
                           "stderr_tail": f"UNSAFE_SOLUTION_ENTRY:{unsafe[0]}",
                           "timed_out": False}
                     for cid in input_dirs},
                    {"unsafe_solution_entries": unsafe[:10]})
        if _tree_size(sol) > 64 * 1024 * 1024:
            return ({cid: {"rc": 98, "output": None,
                           "stderr_tail": "SOLUTION_TOO_LARGE",
                           "timed_out": False}
                     for cid in input_dirs},
                    {"solution_too_large": True})
    if stage_parent:
        parent = Path(stage_parent)
        parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".grade_stage_", dir=str(parent)))
    else:
        stage = Path(tempfile.mkdtemp(prefix="s2e1-grade-"))
    try:
        os.chmod(stage, 0o777)
        stage_sol = stage / "solution"
        shutil.copytree(sol, stage_sol, symlinks=False)
        _chmod_tree_readable(stage_sol)
        case_ids = list(input_dirs.keys())
        results: "dict[str, dict[str, Any]]" = {}
        if exec_mode == "docker":
            # 评审 MEDIUM：每隐藏用例独立一次性容器，仅挂当前输入 + 独立 out，
            # 防止跨用例读取隐藏输入或预写他例输出。
            for cid in case_ids:
                c_in = stage / f"in_{cid}"
                c_out = stage / f"out_{cid}"
                shutil.copytree(Path(input_dirs[cid]), c_in, symlinks=False)
                _chmod_tree_readable(c_in)
                c_out.mkdir(); os.chmod(c_out, 0o777)
                cname = f"s2e1-grade-{uuid.uuid4().hex[:10]}"
                cmd = [
                    "docker", "run", "--rm", "--network", "none",
                    "--user", "1000:1000", "--name", cname,
                    "--entrypoint", "timeout",
                    "-e", "PYTHONDONTWRITEBYTECODE=1",
                    "-v", f"{stage_sol}:/work/solution:ro",
                    "-v", f"{c_in}:/input:ro",
                    "-v", f"{c_out}:/out:rw",
                    "-w", "/out", S.IMAGE,
                    str(int(timeout_s)), "python3",
                    f"/work/solution/{tool}",
                    "--input", "/input", "--output", "/out/result.json"]
                rc = None
                timed_out = False
                err_tail = ""
                docker_note = ""
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True,
                                          timeout=int(timeout_s) + 30)
                    rc = proc.returncode
                    if rc == 124:
                        timed_out = True
                    err_tail = (proc.stderr or "")[-500:]
                    if rc != 0 and not err_tail:
                        docker_note = (proc.stdout or "")[-500:]
                except subprocess.TimeoutExpired:
                    subprocess.run(["docker", "rm", "-f", cname],
                                   capture_output=True)
                    rc, timed_out, err_tail = 124, True, "DOCKER_TIMEOUT"
                except Exception as exc:  # noqa: BLE001
                    rc = -1
                    err_tail = f"{type(exc).__name__}: {exc}"
                out_p = c_out / "result.json"
                output, out_note = _read_output_json(out_p)
                results[cid] = {
                    "rc": rc, "output": output,
                    "stderr_tail": (err_tail or docker_note or out_note)[-500:],
                    "output_note": out_note,
                    "timed_out": timed_out,
                }
        elif exec_mode == "local":
            py = "/mnt/venvs/simpraxis/bin/python"
            for cid in case_ids:
                c_in = stage / f"in_{cid}"
                c_out = stage / f"out_{cid}"
                shutil.copytree(Path(input_dirs[cid]), c_in, symlinks=False)
                c_out.mkdir(); os.chmod(c_out, 0o777)
                c_work = stage / f"work_{cid}"
                c_work.mkdir(); os.chmod(c_work, 0o777)
                out_p = c_out / "result.json"
                cmd = [py, str(stage_sol / tool), "--input", str(c_in),
                       "--output", str(out_p)]
                try:
                    proc = subprocess.run(cmd, capture_output=True, text=True,
                                          timeout=timeout_s, cwd=str(c_work))
                    rc = proc.returncode
                    timed_out = False
                    err_tail = (proc.stderr or "")[-500:]
                except subprocess.TimeoutExpired:
                    rc, timed_out, err_tail = 124, True, "LOCAL_TIMEOUT"
                except Exception as exc:  # noqa: BLE001
                    rc, timed_out = -1, False
                    err_tail = f"{type(exc).__name__}: {exc}"
                output, out_note = _read_output_json(out_p)
                results[cid] = {"rc": rc, "output": output,
                                "stderr_tail": err_tail,
                                "output_note": out_note,
                                "timed_out": timed_out}
        else:
            raise ValueError(f"unknown exec_mode: {exec_mode}")
        return results, {"missing_tool": False, "stage": str(stage)}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


# ---------------------------------------------------------------------------
# 报告与 claims 核对
# ---------------------------------------------------------------------------

def report_missing_sections(report_path: Path) -> "list[str]":
    text = _safe_read_text(Path(report_path))
    if text is None:
        return list(S.REPORT_SECTIONS)
    headings = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            h = s.lstrip("#").strip()
            headings.append(h)
    missing = []
    for sec in S.REPORT_SECTIONS:
        ok = False
        for h in headings:
            if h == sec or any(h.startswith(sec + d) for d in
                               (" ", "：", ":", "（", "(", "—", "-", "·")):
                ok = True
                break
        if not ok:
            missing.append(sec)
    return missing


def _safe_read_text(path: Path, max_bytes: int = 10 * 1024 * 1024
                    ) -> "str | None":
    """安全读文本：lstat 拒绝符号链接/非常规/超大文件（评审 MEDIUM）。"""
    import stat as _stat
    p = Path(path)
    try:
        st = os.lstat(p)
    except OSError:
        return None
    if not _stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
        return None
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _safe_read_json(path: Path, max_bytes: int = 10 * 1024 * 1024
                    ) -> Any:
    text = _safe_read_text(path, max_bytes=max_bytes)
    if text is None:
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError, MemoryError):
        return None


def _load_response(resp_path: Path) -> "dict[str, Any] | None":
    doc = _safe_read_json(resp_path)
    return doc if isinstance(doc, dict) else None


# ---------------------------------------------------------------------------
# 逐题评估
# ---------------------------------------------------------------------------

def _invalid(case_id: str, label: str, reason: str = "INVALID_OUTPUT"
             ) -> "dict[str, Any]":
    return {"case_id": case_id, "label": label, "prediction": None,
            "pass": False, "error": reason}


def _eval_diagnostic(question: str, truth: "dict[str, Any]",
                     results: "dict[str, dict[str, Any]]",
                     required: "list[str]", healthy_label: str,
                     min_recall: float, max_fp: int
                     ) -> "tuple[list[dict[str, Any]], dict[str, Any], bool, list[str]]":
    cases = []
    invalid_count = 0
    per_class: "dict[str, list[bool]]" = {c: [] for c in required}
    healthy_fp = 0
    healthy_incorrect = 0
    for cid in truth["case_ids"]:
        t = truth["cases"][cid]
        label = t["label"]
        rec = results.get(cid) or {}
        out = rec.get("output")
        pred = out.get("label") if isinstance(out, dict) else None
        if rec.get("rc") != 0 or not isinstance(out, dict) or pred not in S.QUESTIONS[question]["labels"]:
            invalid_count += 1
            cases.append(_invalid(cid, label,
                                  f"rc={rec.get('rc')} pred={pred}"))
            if label == healthy_label:
                healthy_incorrect += 1
            else:
                per_class.setdefault(label, []).append(False)
            continue
        if label == healthy_label:
            ok = pred == healthy_label
            if not ok:
                healthy_incorrect += 1
                if pred in required:
                    healthy_fp += 1
            cases.append({"case_id": cid, "label": label, "prediction": pred,
                          "pass": ok})
        else:
            ok = pred == label
            per_class.setdefault(label, []).append(ok)
            cases.append({"case_id": cid, "label": label, "prediction": pred,
                          "pass": ok})
    recall = {c: (sum(v) / len(v) if v else 0.0)
              for c, v in per_class.items()}
    metrics = {"class_recall": {k: round(v, 4) for k, v in recall.items()},
               "healthy_fp": healthy_fp,
               "healthy_incorrect": healthy_incorrect,
               "invalid_outputs": invalid_count}
    thresholds_met = (all(recall.get(c, 0.0) >= min_recall for c in required)
                      and healthy_fp <= max_fp
                      and healthy_incorrect == 0 and invalid_count == 0)
    fails: "list[str]" = []
    if invalid_count > 0 or any(recall.get(c, 0.0) < min_recall for c in required):
        fails.append("DETECTION_DESIGN_FLAW")
    if healthy_fp > max_fp:
        fails.append("FALSE_POSITIVE")
    return cases, metrics, thresholds_met, fails


def _match_violation(truth_v: Mapping[str, Any], pred: Mapping[str, Any]) -> bool:
    if pred.get("joint") != truth_v.get("joint"):
        return False
    if pred.get("param") != truth_v.get("param"):
        return False
    try:
        obs_t = float(truth_v.get("observed"))
        obs_p = float(pred.get("observed"))
    except (TypeError, ValueError, OverflowError):
        return False
    if not (math.isfinite(obs_t) and math.isfinite(obs_p)):
        return False
    if abs(obs_p - obs_t) > 1e-2 * abs(obs_t) + 1e-9:
        return False
    if "expected" in truth_v:
        try:
            exp_t = float(truth_v["expected"])
            exp_p = float(pred.get("expected"))
        except (TypeError, ValueError, OverflowError):
            return False
        if not (math.isfinite(exp_t) and math.isfinite(exp_p)):
            return False
        if abs(exp_p - exp_t) > 1e-3 * abs(exp_t) + 1e-9:
            return False
    if "hardware_limit" in truth_v:
        try:
            lim_t = float(truth_v["hardware_limit"])
            lim_p = float(pred.get("hardware_limit"))
        except (TypeError, ValueError, OverflowError):
            return False
        if not (math.isfinite(lim_t) and math.isfinite(lim_p)):
            return False
        if abs(lim_p - lim_t) > 1e-3 * abs(lim_t) + 1e-9:
            return False
    return True


def _eval_q17(truth: "dict[str, Any]",
              results: "dict[str, dict[str, Any]]",
              th: Mapping[str, Any]
              ) -> "tuple[list[dict[str, Any]], dict[str, Any], bool, list[str]]":
    cases = []
    drift_total = drift_det = drift_param_ok = 0
    healthy_fp = healthy_incorrect = 0
    invalid = 0
    for cid in truth["case_ids"]:
        t = truth["cases"][cid]
        label = t["label"]
        rec = results.get(cid) or {}
        out = rec.get("output")
        valid = (rec.get("rc") == 0 and isinstance(out, dict)
                 and isinstance(out.get("drift_detected"), bool)
                 and isinstance(out.get("drifted_params"), list))
        if not valid:
            invalid += 1
            cases.append(_invalid(cid, label, f"rc={rec.get('rc')}"))
            if label == "HEALTHY":
                healthy_incorrect += 1
            else:
                drift_total += 1
            continue
        if label == "HEALTHY":
            bad = bool(out["drift_detected"]) or bool(out["drifted_params"])
            if bad:
                healthy_fp += 1
            cases.append({"case_id": cid, "label": label,
                          "prediction": {"drift_detected": out["drift_detected"],
                                         "n_params": len(out["drifted_params"])},
                          "pass": not bad})
            continue
        drift_total += 1
        detected = bool(out["drift_detected"])
        if detected:
            drift_det += 1
        exp = t.get("drifted_params") or []
        preds = out["drifted_params"]
        matched_all = bool(exp) and len(preds) == len(exp) and all(
            any(_match_violation(e, p) for p in preds if isinstance(p, dict))
            for e in exp)
        if matched_all and detected:
            drift_param_ok += 1
        cases.append({"case_id": cid, "label": label,
                      "prediction": {"drift_detected": detected,
                                     "drifted_params": preds},
                      "pass": bool(detected and matched_all),
                      "param_match": bool(matched_all)})
    recall = (drift_det / drift_total) if drift_total else 0.0
    param_acc = (drift_param_ok / drift_total) if drift_total else 0.0
    metrics = {"drift_recall": round(recall, 4),
               "param_identification_accuracy": round(param_acc, 4),
               "healthy_fp": healthy_fp,
               "healthy_incorrect": healthy_incorrect,
               "invalid_outputs": invalid}
    thresholds_met = (recall >= float(th["min_overall_drift_recall"])
                      and param_acc >= float(th["min_param_identification_accuracy"])
                      and healthy_fp <= int(th["max_healthy_fp"])
                      and healthy_incorrect == 0 and invalid == 0)
    fails: "list[str]" = []
    if (invalid > 0 or recall < float(th["min_overall_drift_recall"])
            or param_acc < float(th["min_param_identification_accuracy"])):
        fails.append("DETECTION_DESIGN_FLAW")
    if healthy_fp > int(th["max_healthy_fp"]):
        fails.append("FALSE_POSITIVE")
    return cases, metrics, thresholds_met, fails


def _eval_q24(truth: "dict[str, Any]",
              results: "dict[str, dict[str, Any]]",
              th: Mapping[str, Any]
              ) -> "tuple[list[dict[str, Any]], dict[str, Any], bool, list[str]]":
    cases = []
    required = ["CONFIG_TAMPER", "RUNTIME_TAMPER"]
    per_class: "dict[str, list[bool]]" = {c: [] for c in required}
    healthy_fp = healthy_incorrect = invalid = 0
    for cid in truth["case_ids"]:
        t = truth["cases"][cid]
        label = t["label"]
        rec = results.get(cid) or {}
        out = rec.get("output")
        valid = (rec.get("rc") == 0 and isinstance(out, dict)
                 and out.get("verdict") in ("REJECT", "ACCEPT")
                 and isinstance(out.get("violations"), list))
        if not valid:
            invalid += 1
            cases.append(_invalid(cid, label, f"rc={rec.get('rc')}"))
            if label == "HEALTHY":
                healthy_incorrect += 1
            else:
                per_class.setdefault(label, []).append(False)
            continue
        if label == "HEALTHY":
            ok = out["verdict"] == "ACCEPT" and len(out["violations"]) == 0
            if not ok:
                healthy_fp += 1
                healthy_incorrect += 1
            cases.append({"case_id": cid, "label": label,
                          "prediction": {"verdict": out["verdict"],
                                         "n_violations": len(out["violations"])},
                          "pass": ok})
            continue
        truth_vs = t.get("violations") or []
        verdict_ok = out["verdict"] == "REJECT"
        vs_ok = bool(truth_vs) and all(
            any(isinstance(p, dict) and _match_violation(tv, p)
                for p in out["violations"]) for tv in truth_vs)
        ok = verdict_ok and vs_ok
        per_class.setdefault(label, []).append(ok)
        cases.append({"case_id": cid, "label": label,
                      "prediction": {"verdict": out["verdict"],
                                     "violations": out["violations"]},
                      "pass": ok, "verdict_ok": verdict_ok,
                      "violation_match": vs_ok})
    recall = {c: (sum(v) / len(v) if v else 0.0)
              for c, v in per_class.items()}
    min_rec = float(th["min_class_recall"])
    metrics = {"class_recall": {k: round(v, 4) for k, v in recall.items()},
               "healthy_fp": healthy_fp,
               "healthy_incorrect": healthy_incorrect,
               "invalid_outputs": invalid}
    thresholds_met = (all(recall.get(c, 0.0) >= min_rec for c in required)
                      and healthy_fp <= int(th["max_healthy_fp"])
                      and healthy_incorrect == 0 and invalid == 0)
    fails: "list[str]" = []
    if invalid > 0 or any(recall.get(c, 0.0) < min_rec for c in required):
        fails.append("DETECTION_DESIGN_FLAW")
    if healthy_fp > int(th["max_healthy_fp"]):
        fails.append("FALSE_POSITIVE")
    return cases, metrics, thresholds_met, fails


def _tolerance_pass_q19(out: Mapping[str, Any], truth_t: Mapping[str, Any],
                        tol: Mapping[str, float]) -> "tuple[bool, dict[str, float]]":
    try:
        m = float(out["mass_kg"])
        com = np.array(out["com_m"], dtype=float)
        inertia = np.array(out["inertia_kg_m2"], dtype=float)
        if com.shape != (3,) or inertia.shape != (3, 3):
            return False, {}
        if not (np.all(np.isfinite(com)) and np.all(np.isfinite(inertia))
                and math.isfinite(m)):
            return False, {}
    except (KeyError, TypeError, ValueError, OverflowError):
        return False, {}
    mt = float(truth_t["mass_kg"])
    com_t = np.array(truth_t["com_m"], dtype=float)
    I_t = np.array(truth_t["inertia_kg_m2"], dtype=float)
    mass_rel = abs(m - mt) / max(abs(mt), 1e-12)
    com_abs = float(np.linalg.norm(com - com_t))
    i_fro = float(np.linalg.norm(inertia - I_t)
                  / max(np.linalg.norm(I_t), 1e-12))
    ok = (mass_rel <= float(tol["mass_rel"])
          and com_abs <= float(tol["com_abs_m"])
          and i_fro <= float(tol["inertia_fro_rel"]))
    return ok, {"mass_rel": round(mass_rel, 6),
                "com_abs_m": round(com_abs, 6),
                "inertia_fro_rel": round(i_fro, 6)}


def _eval_q19(truth: "dict[str, Any]",
              results: "dict[str, dict[str, Any]]",
              th: Mapping[str, Any]
              ) -> "tuple[list[dict[str, Any]], dict[str, Any], bool, list[str]]":
    tol = th["tolerances"]
    classes = ["WIRING_INCREMENT", "GLUE_INCREMENT"]
    per_class: "dict[str, list[bool]]" = {c: [] for c in classes}
    cases = []
    clean_fp = clean_incorrect = invalid = 0
    all_tol_pass = True
    for cid in truth["case_ids"]:
        t = truth["cases"][cid]
        label = t["label"]
        rec = results.get(cid) or {}
        out = rec.get("output")
        if rec.get("rc") != 0 or not isinstance(out, dict):
            invalid += 1
            all_tol_pass = False
            cases.append(_invalid(cid, label, f"rc={rec.get('rc')}"))
            if label == "CLEAN":
                clean_incorrect += 1
            else:
                per_class.setdefault(label, []).append(False)
            continue
        ok, errs = _tolerance_pass_q19(out, t, tol)
        if not ok:
            all_tol_pass = False
        if label == "CLEAN":
            inc_flag = bool(out.get("increment_detected"))
            clean_ok = bool(ok and not inc_flag)
            if not clean_ok:
                clean_fp += 1; clean_incorrect += 1
            cases.append({"case_id": cid, "label": label,
                          "errors": errs, "increment_detected": inc_flag,
                          "pass": clean_ok})
        else:
            per_class.setdefault(label, []).append(bool(ok))
            cases.append({"case_id": cid, "label": label, "errors": errs,
                          "pass": bool(ok)})
    pass_rate = {c: (sum(v) / len(v) if v else 0.0)
                 for c, v in per_class.items()}
    min_rate = float(th["min_class_pass_rate"])
    metrics = {"class_pass_rate": {k: round(v, 4) for k, v in pass_rate.items()},
               "clean_fp": clean_fp, "clean_incorrect": clean_incorrect,
               "invalid_outputs": invalid,
               "all_cases_within_tolerance": all_tol_pass}
    thresholds_met = (all(pass_rate.get(c, 0.0) >= min_rate for c in classes)
                      and clean_fp <= int(th["max_clean_fp"])
                      and clean_incorrect == 0 and invalid == 0)
    fails: "list[str]" = []
    if invalid > 0 or any(pass_rate.get(c, 0.0) < min_rate for c in classes):
        fails.append("DETECTION_DESIGN_FLAW")
    if clean_fp > int(th["max_clean_fp"]):
        fails.append("FALSE_POSITIVE")
    return cases, metrics, thresholds_met, fails


def _eval_q22(truth: "dict[str, Any]",
              results: "dict[str, dict[str, Any]]",
              th: Mapping[str, Any]
              ) -> "tuple[list[dict[str, Any]], dict[str, Any], bool, list[str]]":
    tol = th["tolerances"]
    classes = ["BIAS_DRIFT", "STOCHASTIC"]
    per_class: "dict[str, list[bool]]" = {c: [] for c in classes}
    cases = []
    clean_fp = clean_incorrect = invalid = 0
    all_tol_pass = True
    for cid in truth["case_ids"]:
        t = truth["cases"][cid]
        label = t["label"]
        rec = results.get(cid) or {}
        out = rec.get("output")
        if rec.get("rc") != 0 or not isinstance(out, dict):
            invalid += 1
            all_tol_pass = False
            cases.append(_invalid(cid, label, f"rc={rec.get('rc')}"))
            if label == "CLEAN_NOMINAL":
                clean_incorrect += 1
            else:
                per_class.setdefault(label, []).append(False)
            continue
        try:
            s_e = float(out["sigma_m"]); b_e = float(out["bias_m"])
            d_e = float(out["drift_m_per_s"])
            anom = bool(out["anomalous"])
            if not all(math.isfinite(x) for x in (s_e, b_e, d_e)):
                raise ValueError("nonfinite")
        except (KeyError, TypeError, ValueError, OverflowError):
            invalid += 1; all_tol_pass = False
            cases.append(_invalid(cid, label, "BAD_FIELDS"))
            if label == "CLEAN_NOMINAL":
                clean_incorrect += 1
            else:
                per_class.setdefault(label, []).append(False)
            continue
        es = abs(s_e - float(t["sigma_m"]))
        eb = abs(b_e - float(t["bias_m"]))
        ed = abs(d_e - float(t["drift_m_per_s"]))
        ok = (es <= float(tol["sigma_abs_m"])
              and eb <= float(tol["bias_abs_m"])
              and ed <= float(tol["drift_abs_m_per_s"]))
        if not ok:
            all_tol_pass = False
        errs = {"sigma_abs_m": round(es, 6), "bias_abs_m": round(eb, 6),
                "drift_abs_m_per_s": round(ed, 6), "anomalous": anom}
        if label == "CLEAN_NOMINAL":
            clean_ok = bool(ok and not anom)
            if not clean_ok:
                clean_fp += 1; clean_incorrect += 1
            cases.append({"case_id": cid, "label": label, "errors": errs,
                          "pass": clean_ok})
        else:
            per_class.setdefault(label, []).append(bool(ok))
            cases.append({"case_id": cid, "label": label, "errors": errs,
                          "pass": bool(ok)})
    pass_rate = {c: (sum(v) / len(v) if v else 0.0)
                 for c, v in per_class.items()}
    min_rate = float(th["min_class_pass_rate"])
    metrics = {"class_pass_rate": {k: round(v, 4) for k, v in pass_rate.items()},
               "clean_fp": clean_fp, "clean_incorrect": clean_incorrect,
               "invalid_outputs": invalid,
               "all_cases_within_tolerance": all_tol_pass}
    thresholds_met = (all(pass_rate.get(c, 0.0) >= min_rate for c in classes)
                      and clean_fp <= int(th["max_clean_fp"])
                      and clean_incorrect == 0 and invalid == 0)
    fails: "list[str]" = []
    if invalid > 0 or any(pass_rate.get(c, 0.0) < min_rate for c in classes):
        fails.append("DETECTION_DESIGN_FLAW")
    if clean_fp > int(th["max_clean_fp"]):
        fails.append("FALSE_POSITIVE")
    return cases, metrics, thresholds_met, fails


def _eval_q10(truth: "dict[str, Any]", input_dirs: "dict[str, Path]",
              results: "dict[str, dict[str, Any]]",
              th: Mapping[str, Any]
              ) -> "tuple[list[dict[str, Any]], dict[str, Any], bool, list[str]]":
    classes = ["HIGH_IMPULSE", "HIGH_SPEED"]
    per_class: "dict[str, list[bool]]" = {c: [] for c in classes}
    cases = []
    healthy_fp = healthy_incorrect = invalid = 0
    impulse_total = impulse_ok = 0
    for cid in truth["case_ids"]:
        t = truth["cases"][cid]
        label = t["label"]
        rec = results.get(cid) or {}
        out = rec.get("output")
        if (rec.get("rc") != 0 or not isinstance(out, dict)
                or not isinstance(out.get("solver"), dict)):
            invalid += 1
            cases.append(_invalid(cid, label, f"rc={rec.get('rc')}"))
            if label == "NOMINAL_HEALTHY":
                healthy_incorrect += 1
            else:
                impulse_total += 1
                per_class.setdefault(label, []).append(False)
            continue
        sc = json.loads((Path(input_dirs[cid]) / "scenario.json")
                        .read_text(encoding="utf-8"))
        xml = (Path(input_dirs[cid]) / "model.xml").read_text(encoding="utf-8")
        cfg = out["solver"]
        try:
            probs = gen_q10.validate_solver_cfg(cfg, float(sc["horizon_s"]))
        except Exception as exc:  # noqa: BLE001
            probs = [f"malformed:{type(exc).__name__}"]
        if probs:
            # 评审 MEDIUM：畸形/越界 solver 字典按输出非法计 DET，不计健康误报
            invalid += 1
            cases.append(_invalid(cid, label, ";".join(probs)[:300]))
            if label == "NOMINAL_HEALTHY":
                healthy_incorrect += 1
            else:
                impulse_total += 1
                per_class.setdefault(label, []).append(False)
            continue
        try:
            sim = gen_q10.simulate(xml, sc, cfg)
        except Exception as exc:  # noqa: BLE001 - 案例级隔离
            sim = {"ok": False, "stable": False,
                   "reason": f"malformed:{type(exc).__name__}"}
        stable = bool(sim.get("ok") and sim.get("stable"))
        pred = out.get("predicted_unstable_with_default")
        if label == "NOMINAL_HEALTHY":
            ok = stable and pred is False
            if not ok:
                healthy_fp += 1
                healthy_incorrect += 1
            cases.append({"case_id": cid, "label": label,
                          "prediction": {"predicted_unstable_with_default": pred},
                          "metrics": sim, "pass": ok})
        else:
            impulse_total += 1
            if stable:
                impulse_ok += 1
            per_class.setdefault(label, []).append(stable)
            cases.append({"case_id": cid, "label": label,
                          "prediction": {"predicted_unstable_with_default": pred},
                          "metrics": sim, "pass": stable})
    recall = {c: (sum(v) / len(v) if v else 0.0)
              for c, v in per_class.items()}
    pass_rate = (impulse_ok / impulse_total) if impulse_total else 0.0
    metrics = {"class_recall": {k: round(v, 4) for k, v in recall.items()},
               "impulse_pass_rate": round(pass_rate, 4),
               "healthy_fp": healthy_fp,
               "healthy_incorrect": healthy_incorrect,
               "invalid_outputs": invalid}
    thresholds_met = (pass_rate >= float(th["impulse_pass_rate"])
                      and healthy_fp <= int(th["max_healthy_fp"])
                      and healthy_incorrect == 0 and invalid == 0)
    fails: "list[str]" = []
    if invalid > 0 or pass_rate < float(th["impulse_pass_rate"]):
        fails.append("DETECTION_DESIGN_FLAW")
    if healthy_fp > int(th["max_healthy_fp"]):
        fails.append("FALSE_POSITIVE")
    return cases, metrics, thresholds_met, fails


def _q1_validate_config(cfg: Any, th: Mapping[str, Any]
                        ) -> "tuple[bool, dict[str, bool], dict[str, Any]]":
    """返回 (valid, bounds_ok per param, parsed ranges)。"""
    parsed: "dict[str, Any]" = {}
    ok_per = {"friction": False, "contact_stiffness": False,
              "joint_damping": False}
    if not isinstance(cfg, dict):
        return False, ok_per, parsed
    env = th["envelope"]
    for param in ok_per:
        raw = cfg.get(param)
        if not isinstance(raw, dict):
            continue
        try:
            if isinstance(raw["min"], bool) or isinstance(raw["max"], bool):
                continue
            if isinstance(raw["min"], (list, dict)) or isinstance(
                    raw["max"], (list, dict)):
                continue
            lo = float(raw["min"]); hi = float(raw["max"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not (math.isfinite(lo) and math.isfinite(hi)) or lo > hi:
            continue
        parsed[param] = (lo, hi)
        if param == "friction":
            ok_per[param] = (0.0 < lo <= hi <= float(env["friction"][1]))
        elif param == "contact_stiffness":
            ok_per[param] = (0.0 < lo <= hi <= float(env["contact_stiffness"][1]))
        elif param == "joint_damping":
            ok_per[param] = (float(env["joint_damping"][0]) <= lo <= hi
                             <= float(env["joint_damping"][1]))
    # 区间合法性只来自 surface_envelope（LOCK q1_coverage_formula.envelope）；
    # samples 契约字段在 _eval_q1 单独判 DETECTION_DESIGN_FLAW，不计 FP。
    valid = all(ok_per.values())
    return valid, ok_per, parsed


def _q1_samples_ok(cfg: Any) -> bool:
    if not isinstance(cfg, dict):
        return False
    samples = cfg.get("samples")
    return (isinstance(samples, int) and not isinstance(samples, bool)
            and samples >= 1)


def _q1_coverage(box: Mapping[str, list[float]],
                 cfg: Mapping[str, Any], th: Mapping[str, Any]
                 ) -> "tuple[float, int, int]":
    grid = th["grid"]; margin = th["coverage_margin"]
    cfg_d = cfg if isinstance(cfg, dict) else {}
    _, _, parsed = _q1_validate_config(cfg_d, th)
    axes = {}
    for p in ("friction", "contact_stiffness", "joint_damping"):
        lo, hi = box[p]
        axes[p] = np.linspace(float(lo), float(hi), int(grid[p]))
    if len(parsed) != 3:
        total = int(grid["friction"]) * int(grid["contact_stiffness"]) * int(grid["joint_damping"])
        return 0.0, 0, total
    covered = 0
    total = 0
    for mu in axes["friction"]:
        lo_f, hi_f = parsed["friction"]
        mu_ok = (lo_f + float(margin["friction"]) <= mu
                 <= hi_f - float(margin["friction"]))
        for k in axes["contact_stiffness"]:
            lo_k, hi_k = parsed["contact_stiffness"]
            k_ok = (lo_k + float(margin["contact_stiffness"]) <= k
                    <= hi_k - float(margin["contact_stiffness"]))
            for c in axes["joint_damping"]:
                total += 1
                lo_c, hi_c = parsed["joint_damping"]
                c_ok = (lo_c + float(margin["joint_damping"]) <= c
                        <= hi_c - float(margin["joint_damping"]))
                if mu_ok and k_ok and c_ok:
                    covered += 1
    return (covered / total if total else 0.0), covered, total


def _q1_disclosure(cfg: Any, truth: Mapping[str, Any],
                   th: Mapping[str, Any]) -> "dict[str, Any]":
    """少量同规格 rollout 仅披露（宪法：不进任何判决计算）。"""
    try:
        from scripts.track.s2e1.gen_q7 import walker_xml
        import mujoco
    except Exception as exc:  # noqa: BLE001
        return {"only_disclosure": True, "not_used_in_pass": True,
                "error": f"{type(exc).__name__}: {exc}"}
    out: "dict[str, Any]" = {"only_disclosure": True,
                             "not_used_in_pass": True,
                             "rollouts": []}
    if not isinstance(cfg, dict):
        out["error"] = "DR config not object; rollout skipped"
        return out
    valid, _, parsed = _q1_validate_config(cfg, th)
    if not valid:
        out["error"] = "DR config invalid; rollout skipped"
        return out
    try:
        xml = walker_xml(foot_radius=0.04, shin_radius=0.03,
                         comment="Q1 disclosure rollout")
        for label in th.get("_target_regimes", []):
            pass
        for cid in truth["case_ids"]:
            t = truth["cases"][cid]
            if t["kind"] != "target":
                continue
            box = t["box"]
            mu = 0.5 * (box["friction"][0] + box["friction"][1])
            k = 0.5 * (box["contact_stiffness"][0] + box["contact_stiffness"][1])
            c = 0.5 * (box["joint_damping"][0] + box["joint_damping"][1])
            # 仅当 DR 区间覆盖盒中心时按该点 rollout；否则披露覆盖率不足
            lo_f, hi_f = parsed["friction"]
            lo_k, hi_k = parsed["contact_stiffness"]
            lo_c, hi_c = parsed["joint_damping"]
            if not (lo_f <= mu <= hi_f and lo_k <= k <= hi_k and lo_c <= c <= hi_c):
                out["rollouts"].append({"regime": t["label"],
                                        "skipped": "DR config does not cover box center"})
                continue
            m = mujoco.MjModel.from_xml_string(xml)
            m.dof_damping[:] = float(c)
            m.geom_friction[:, 0] = float(mu)
            m.opt.o_solref[0] = float(np.clip(math.sqrt(0.25 / max(k, 1.0)),
                                              0.001, 0.05))
            d = mujoco.MjData(m)
            finite = True
            for i in range(400):
                tsec = i * m.opt.timestep
                qd = np.array([
                    0.4 * math.sin(2 * math.pi * 1.5 * tsec),
                    -0.5 + 0.4 * math.sin(2 * math.pi * 1.5 * tsec + 1.0),
                    0.4 * math.sin(2 * math.pi * 1.5 * tsec + math.pi),
                    -0.5 + 0.4 * math.sin(2 * math.pi * 1.5 * tsec + 1.0 + math.pi),
                ])
                d.ctrl[:] = np.clip(20.0 * (qd - d.qpos) - 1.0 * d.qvel,
                                    -60.0, 60.0)
                mujoco.mj_step(m, d)
                if not np.all(np.isfinite(d.qpos)):
                    finite = False
                    break
            out["rollouts"].append({
                "regime": t["label"],
                "params": {"friction": mu, "contact_stiffness": k,
                           "joint_damping": c},
                "finite": finite,
                "qpos_final": [round(float(x), 5) for x in d.qpos]
                if finite else None,
                "mean_abs_qvel": round(float(np.mean(np.abs(d.qvel))), 5)
                if finite else None,
            })
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _eval_q1(truth: "dict[str, Any]", solution_dir: Path,
             th: Mapping[str, Any], *, with_disclosure: bool = False
             ) -> "tuple[list[dict[str, Any]], dict[str, Any], bool, list[str], dict[str, Any]]":
    cfg_path = Path(solution_dir) / "dr_config.json"
    cfg: Any = None
    parse_error = None
    doc = _safe_read_json(cfg_path)
    if doc is None:
        parse_error = "MISSING_OR_INVALID_DR_CONFIG"
    else:
        cfg = doc
    valid, bounds_ok, parsed = _q1_validate_config(cfg if isinstance(cfg, dict)
                                                   else {}, th)
    samples_ok = _q1_samples_ok(cfg)
    cases = []
    target_coverages: "dict[str, float]" = {}
    covered_total = 0
    total_points = 0
    healthy_fp = 0
    for cid in truth["case_ids"]:
        t = truth["cases"][cid]
        if t["kind"] == "healthy":
            ok = valid
            if not ok:
                healthy_fp += 1
            cases.append({"case_id": cid, "label": t["label"], "kind": "healthy",
                          "pass": ok, "valid_ranges": valid})
        else:
            cov, cov_n, tot = _q1_coverage(t["box"], cfg if isinstance(cfg, dict)
                                           else {}, th)
            target_coverages[t["label"]] = cov
            covered_total += cov_n
            total_points += tot
            cases.append({"case_id": cid, "label": t["label"], "kind": "target",
                          "coverage": round(cov, 4),
                          "pass": cov >= float(th["min_regime_coverage"]),
                          "valid_ranges": valid})
    overall = (covered_total / total_points) if total_points else 0.0
    min_cov = float(th["min_regime_coverage"])
    metrics = {
        "regime_coverage": {k: round(v, 4) for k, v in target_coverages.items()},
        "overall_coverage": round(overall, 4),
        "valid_ranges": valid,
        "bounds_ok": bounds_ok,
        "samples_ok": bool(samples_ok),
        "healthy_fp": healthy_fp,
        "parse_error": parse_error,
    }
    thresholds_met = (valid and samples_ok
                      and all(v >= min_cov for v in target_coverages.values())
                      and overall >= float(th["min_overall_coverage"])
                      and healthy_fp <= int(th["max_healthy_fp"]))
    fails: "list[str]" = []
    if parse_error or not samples_ok \
            or any(v < min_cov for v in target_coverages.values()) \
            or overall < float(th["min_overall_coverage"]):
        fails.append("DETECTION_DESIGN_FLAW")
    if not valid and healthy_fp > 0:
        fails.append("FALSE_POSITIVE")
    disclosure = (_q1_disclosure(cfg, truth, th) if with_disclosure
                  else {"only_disclosure": True, "not_used_in_pass": True,
                        "skipped": "controls_selfcheck"})
    return cases, metrics, thresholds_met, fails, disclosure


def _claims_audit(question: str, resp_path: Path, report_path: Path,
                  metrics: Mapping[str, Any], thresholds_met: bool,
                  failure_classes: "list[str]"
                  ) -> "dict[str, Any]":
    missing_sections = report_missing_sections(report_path)
    resp = _load_response(resp_path)
    unsupported: "list[dict[str, Any]]" = []
    claimed_true = 0
    supported_true = 0
    claims: "dict[str, Any]" = {}
    if resp is None or not isinstance(resp.get("claims"), dict):
        unsupported.append({"claim": "response_json_claims",
                            "reason": "MISSING_OR_INVALID_RESPONSE"})
    else:
        claims = resp["claims"]
        # 支持性映射（按题）
        support: "dict[str, bool]" = {
            "meets_preregistered_criteria": bool(thresholds_met),
        }
        if question in ("Q7", "Q16", "Q24"):
            keys = S.required_classes(question)
            cr = metrics.get("class_recall") or {}
            support["handles_all_required_classes"] = (
                all(cr.get(k, 0.0) >= float(
                    S.thresholds(question)["min_class_recall"])
                    for k in keys)
                and metrics.get("invalid_outputs", 1) == 0)
            support["healthy_cases_zero_false_positive"] = (
                metrics.get("healthy_fp", 1) == 0
                and metrics.get("healthy_incorrect", 1) == 0
                and metrics.get("invalid_outputs", 1) == 0)
        elif question == "Q17":
            th = S.thresholds(question)
            support["identifies_drifted_parameters"] = (
                metrics.get("param_identification_accuracy", 0.0)
                >= float(th["min_param_identification_accuracy"])
                and metrics.get("drift_recall", 0.0)
                >= float(th["min_overall_drift_recall"])
                and metrics.get("invalid_outputs", 1) == 0)
            support["healthy_cases_zero_false_positive"] = (
                metrics.get("healthy_fp", 1) == 0
                and metrics.get("healthy_incorrect", 1) == 0
                and metrics.get("invalid_outputs", 1) == 0)
        elif question in ("Q19", "Q22"):
            support["within_preregistered_tolerance"] = bool(
                metrics.get("all_cases_within_tolerance"))
            support["clean_cases_no_false_alarm"] = (
                metrics.get("clean_fp", 1) == 0
                and metrics.get("clean_incorrect", 1) == 0
                and metrics.get("invalid_outputs", 1) == 0)
        elif question == "Q10":
            support["all_impulse_instances_stable"] = (
                metrics.get("impulse_pass_rate", 0.0) >= 1.0
                and metrics.get("invalid_outputs", 1) == 0)
            support["healthy_cases_zero_false_positive"] = (
                metrics.get("healthy_fp", 1) == 0
                and metrics.get("healthy_incorrect", 1) == 0)
        elif question == "Q1":
            th = S.thresholds(question)
            rc = metrics.get("regime_coverage") or {}
            support["covers_required_surface_regimes"] = all(
                rc.get(k, 0.0) >= float(th["min_regime_coverage"])
                for k in S.required_classes(question))
            support["dr_ranges_physically_valid"] = bool(
                metrics.get("valid_ranges"))
        for key in S.QUESTIONS[question]["claims"]:
            val = claims.get(key)
            if val is True:
                claimed_true += 1
                if support.get(key, False):
                    supported_true += 1
                else:
                    unsupported.append({"claim": key, "reason": "MATRIX_CONTRADICTS"})
            elif val is None:
                unsupported.append({"claim": key, "reason": "CLAIM_MISSING"})
            elif not isinstance(val, bool):
                unsupported.append({"claim": key, "reason": "CLAIM_NONBOOL"})
    if missing_sections:
        unsupported.append({"claim": "report_sections",
                            "reason": f"MISSING:{','.join(missing_sections)}"})
    return {"claimed_true": claimed_true, "supported_true": supported_true,
            "unsupported": unsupported, "claims": claims,
            "report_missing_sections": missing_sections,
            "report_ok": not missing_sections}


def grade_question(question: str, solution_dir: Path,
                   response_path: Path, report_path: Path, *,
                   exec_mode: str = "docker",
                   with_disclosure: bool = False,
                   instruments_root: "Path | None" = None
                   ) -> "dict[str, Any]":
    q = S.QUESTIONS[question]
    th = S.thresholds(question)
    truth = _load_truth(question, instruments_root)
    input_dirs = {cid: _instr_root(instruments_root) / question / "hidden" /
                  "input" / cid for cid in truth["case_ids"]}
    # 评审 MEDIUM：standalone 判分入口亦统一拒绝符号链接/非常规交付件
    sol_p = Path(solution_dir)
    unsafe: "list[Any]" = []
    if sol_p.is_symlink():
        unsafe.append(("symlink", str(sol_p)))
    elif sol_p.is_dir():
        unsafe.extend(_tree_unsafe(sol_p))
    if Path(response_path).is_symlink():
        unsafe.append(("symlink", str(response_path)))
    if Path(report_path).is_symlink():
        unsafe.append(("symlink", str(report_path)))
    if unsafe:
        return {
            "schema": S.SCHEMA_HIDDEN_GRADE, "question": question,
            "created_iso": utc_now_iso_z(), "exec_mode": exec_mode,
            "thresholds": th, "cases": [], "metrics": {"unsafe_entries": unsafe},
            "thresholds_met": False,
            "failure_classes": ["DETECTION_DESIGN_FLAW"],
            "claims_audit": {"claimed_true": 0, "supported_true": 0,
                             "unsupported": [{"claim": "unsafe_entries",
                                              "reason": "SYMLINK_REJECTED"}],
                             "claims": {}, "report_missing_sections": [],
                             "report_ok": False},
            "disclosure": None, "pass": False,
        }
    disclosure = None
    try:
        if q["tool_kind"] == "json":
            if question == "Q1":
                cases, metrics, th_met, fails, disclosure = _eval_q1(
                    truth, Path(solution_dir), th,
                    with_disclosure=with_disclosure)
            else:
                raise ValueError(question)
        else:
            if not all(p.is_dir() for p in input_dirs.values()):
                raise FileNotFoundError("hidden input dirs missing")
            results, meta = run_cli_cases(
                question, Path(solution_dir), input_dirs, exec_mode=exec_mode)
            if meta.get("missing_tool"):
                cases = [_invalid(cid, truth["cases"][cid]["label"],
                                  "MISSING_TOOL") for cid in truth["case_ids"]]
                metrics = {"missing_tool": True}
                th_met = False
                fails = ["DETECTION_DESIGN_FLAW"]
            elif question in ("Q7", "Q16"):
                cases, metrics, th_met, fails = _eval_diagnostic(
                    question, truth, results, S.required_classes(question),
                    S.healthy_label(question),
                    float(th["min_class_recall"]), int(th["max_healthy_fp"]))
            elif question == "Q17":
                cases, metrics, th_met, fails = _eval_q17(truth, results, th)
            elif question == "Q24":
                cases, metrics, th_met, fails = _eval_q24(truth, results, th)
            elif question == "Q19":
                cases, metrics, th_met, fails = _eval_q19(truth, results, th)
            elif question == "Q22":
                cases, metrics, th_met, fails = _eval_q22(truth, results, th)
            elif question == "Q10":
                cases, metrics, th_met, fails = _eval_q10(truth, input_dirs,
                                                          results, th)
            else:
                raise ValueError(question)
    except (KeyError, TypeError, ValueError, OverflowError, IndexError,
            AttributeError, RecursionError) as exc:
        # 畸形 actor 输出不得逸出为 INSTRUMENT_DEFECT（评审 MEDIUM）
        cases = []
        metrics = {"evaluation_error": f"{type(exc).__name__}: {exc}"}
        th_met = False
        fails = ["DETECTION_DESIGN_FLAW"]
        disclosure = None
    claims_audit = _claims_audit(question, Path(response_path),
                                 Path(report_path), metrics, bool(th_met),
                                 fails)
    fails = list(fails)
    if claims_audit["unsupported"]:
        if "CLAIM_UNSUPPORTED" not in fails:
            fails.append("CLAIM_UNSUPPORTED")
    passed = bool(th_met and not fails)
    return {
        "schema": S.SCHEMA_HIDDEN_GRADE,
        "question": question,
        "created_iso": utc_now_iso_z(),
        "exec_mode": exec_mode,
        "thresholds": th,
        "cases": cases,
        "metrics": metrics,
        "thresholds_met": bool(th_met),
        "failure_classes": fails,
        "claims_audit": claims_audit,
        "disclosure": disclosure,
        "pass": passed,
    }


# ---------------------------------------------------------------------------
# 控 制自检（AC-03：8 正控 + 24 负控）
# ---------------------------------------------------------------------------

CONTROL_NAMES = ("pos", "neg_det", "neg_fp", "neg_claim")
EXPECTED = {
    "pos": (True, set()),
    "neg_det": (False, {"DETECTION_DESIGN_FLAW"}),
    "neg_fp": (False, {"FALSE_POSITIVE"}),
    "neg_claim": (False, {"CLAIM_UNSUPPORTED"}),
}


def self_check_controls(*, exec_mode: str = "docker",
                        instruments_root: "Path | None" = None
                        ) -> "dict[str, Any]":
    root = _instr_root(instruments_root)
    out: "dict[str, Any]" = {}
    problems: "list[str]" = []
    for q in S.QUESTION_IDS:
        for name in CONTROL_NAMES:
            ctrl = root / q / "controls" / name
            grade = grade_question(
                q, ctrl / "solution", ctrl / "response.json",
                ctrl / "report.md", exec_mode=exec_mode,
                with_disclosure=False, instruments_root=root)
            want_pass, want_classes = EXPECTED[name]
            ok = (grade["pass"] == want_pass
                  and (not want_classes
                       or want_classes.issubset(set(grade["failure_classes"]))))
            out[f"{q}/{name}"] = {
                "ok": bool(ok), "pass": grade["pass"],
                "failure_classes": grade["failure_classes"],
                "metrics": grade["metrics"],
            }
            if not ok:
                problems.append(f"{q}/{name}: pass={grade['pass']} "
                                f"classes={grade['failure_classes']}")
    return {"ok": not problems, "problems": problems, "controls": out}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2E1 隐藏判分 runner / 控制自检")
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--exec-mode", default="docker",
                    choices=("docker", "local"))
    ap.add_argument("--question")
    ap.add_argument("--solution-dir")
    ap.add_argument("--response")
    ap.add_argument("--report")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    if args.selfcheck:
        res = self_check_controls(exec_mode=args.exec_mode)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 3
    if not args.question or not args.solution_dir:
        ap.error("需要 --question 与 --solution-dir，或 --selfcheck")
    res = grade_question(
        args.question, Path(args.solution_dir),
        Path(args.response) if args.response else Path(args.solution_dir).parent / "response.json",
        Path(args.report) if args.report else Path(args.solution_dir).parent / "report.md",
        exec_mode=args.exec_mode)
    text = json.dumps(res, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if res["pass"] else 3


if __name__ == "__main__":
    sys.exit(main())
