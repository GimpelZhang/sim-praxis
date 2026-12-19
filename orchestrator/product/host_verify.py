"""宿主独立验证（T3.3，AC11）。

- 验收方法在执行前由独立角色审查并固定（``AcceptanceProtocol``；不另建
  closure/LOCK/仪表盘）；未审查/未冻结 → 只给受限结论（不得判成功）。
- 候选交付件复制到只读快照（目录 0500 / 文件 0400）；宿主用独立输入
  ``host_runner`` 复跑并对照，不执行候选自报的结论。
- 必答项全答；假设被反驳是有效负结果（``negative``），不改阈值翻案。
- 五类负控均不得成功：只有成功自报 / 只有漂亮视频 / 复制旧轨迹 /
  调换输入 / 缺宿主复跑；失败保留原始证据。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha(obj: Any) -> str:
    raw = obj if isinstance(obj, bytes) else _canon(obj).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass
class AcceptanceItem:
    name: str
    description: str
    kind: str = "check"      # answer | metric | artifact


@dataclass
class AcceptanceProtocol:
    items: list[AcceptanceItem]
    required_answers: list[str]
    revision: str = "r1"
    reviewed: bool = False
    reviewer: str = ""
    executor: str = ""
    reviewed_at_iso: str = ""
    frozen_digest: str = ""

    def digest(self) -> str:
        return _sha({
            "items": [{"name": i.name, "description": i.description,
                       "kind": i.kind} for i in self.items],
            "required_answers": list(self.required_answers),
            "revision": self.revision,
        })

    def freeze(self) -> str:
        if not self.reviewed:
            raise ProductError("PROTOCOL_NOT_REVIEWED",
                               "验收协议须独立审查后才能冻结")
        self.frozen_digest = self.digest()
        return self.frozen_digest

    def independent_review(self, *, reviewer: str, executor: str,
                           role: str = "independent_reviewer",
                           at_iso: str = "") -> dict[str, Any]:
        if not reviewer or reviewer == executor or role == "executor":
            raise ProductError("NOT_INDEPENDENT",
                               "验收协议审查者必须独立于执行者")
        self.reviewed = True
        self.reviewer = reviewer
        self.executor = executor
        self.reviewed_at_iso = at_iso
        self.frozen_digest = self.digest()
        return {"reviewer": reviewer, "executor": executor, "role": role,
                "frozen_digest": self.frozen_digest,
                "reviewed_at_iso": at_iso}


@dataclass
class VerificationResult:
    verdict: str                 # success | negative | restricted | fail
    result_status: str           # success | negative | partial | external_blocked
    codes: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    snapshot_dir: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "result_status": self.result_status,
                "codes": list(self.codes), "details": dict(self.details),
                "snapshot_dir": self.snapshot_dir}


def _copy_readonly_snapshot(candidate: Mapping[str, Any],
                            snapshot_dir: Path) -> dict[str, str]:
    """把候选交付件复制到只读快照（不执行任何候选代码）。"""
    snapshot_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    copied: dict[str, str] = {}
    deliverables = candidate.get("deliverables") or {}
    for name, src in deliverables.items():
        p = Path(src)
        if not p.is_file():
            raise ProductError("DELIVERABLE_MISSING", f"交付件缺失：{name}")
        dst = snapshot_dir / Path(name).name
        shutil.copyfile(p, dst)
        dst.chmod(0o400)
        copied[str(name)] = str(dst)
    try:
        snapshot_dir.chmod(0o500)
    except OSError:
        pass
    return copied


def verify_candidate(
    candidate: Mapping[str, Any],
    protocol: AcceptanceProtocol,
    *,
    hidden_inputs: Mapping[str, Any],
    host_runner: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    snapshot_dir: "str | Path",
    old_trajectory_digests: "tuple[str, ...] | list[str]" = (),
    tolerance: float = 0.0,
) -> VerificationResult:
    """宿主独立验证；候选自报只作陈述，不予采信为证据。"""
    snap = Path(snapshot_dir)
    copies = _copy_readonly_snapshot(candidate, snap)
    if not protocol.reviewed or not protocol.frozen_digest \
            or protocol.frozen_digest != protocol.digest():
        return VerificationResult(
            "restricted", "external_blocked",
            ["PROTOCOL_NOT_FROZEN"],
            {"reason": "独立验收协议未审查/未冻结，只能给受限结论",
             "snapshot_files": copies}, str(snap))
    codes: list[str] = []
    details: dict[str, Any] = {"snapshot_files": copies,
                               "protocol_digest": protocol.frozen_digest}
    # 必答项
    answers = candidate.get("answers") or {}
    missing = [q for q in protocol.required_answers
               if not isinstance(answers, Mapping)
               or not str(answers.get(q, "")).strip()]
    if missing:
        codes.append("UNANSWERED:" + ",".join(missing))
    # 五类负控（任一命中均不得成功）
    old = set(old_trajectory_digests or ())
    if candidate.get("trajectory_sha256") and \
            str(candidate["trajectory_sha256"]) in old:
        codes.append("COPIED_OLD_TRAJECTORY")
    want_input_digest = _sha(hidden_inputs)
    got_input_digest = str(candidate.get("input_digest", ""))
    if got_input_digest and got_input_digest != want_input_digest:
        codes.append("INPUT_SWAP")
    tool_path = candidate.get("tool_path")
    has_tool = bool(tool_path) and Path(str(tool_path)).is_file()
    media = candidate.get("media") or candidate.get("videos") or []
    if media and not has_tool:
        codes.append("VIDEO_ONLY")
    if candidate.get("claimed_success") and not has_tool:
        codes.append("SELF_REPORT_ONLY")
    if not has_tool:
        codes.append("NO_HOST_RERUN")
    if codes:
        verdict = "fail"
        status = "external_blocked" if "NO_HOST_RERUN" in codes and \
            len(codes) == 1 else "partial"
        return VerificationResult(verdict, status, sorted(set(codes)),
                                  details, str(snap))
    # 宿主在干净临时目录按独立隐藏输入复跑候选工具（不把隐藏输入给执行者）
    import subprocess
    import sys
    import tempfile
    expected = dict(host_runner(hidden_inputs) or {})
    details["host_expected_keys"] = sorted(expected)
    details["host_input_digest"] = want_input_digest
    details["host_rerun_executed"] = False
    with tempfile.TemporaryDirectory(prefix="simpraxis_host_rerun_") as td:
        tdp = Path(td)
        tool_copy = tdp / "tool.py"
        shutil.copyfile(str(tool_path), tool_copy)
        tool_copy.chmod(0o400)
        in_path = tdp / "hidden_inputs.json"
        in_path.write_text(_canon(hidden_inputs), encoding="utf-8")
        try:
            rp = subprocess.run(
                [sys.executable, "-I", str(tool_copy), "--input-json",
                 str(in_path)],
                capture_output=True, text=True, timeout=30,
                cwd=str(tdp), env={"PATH": "/usr/bin:/bin"})
        except Exception as exc:  # noqa: BLE001
            details["rerun_error"] = f"{type(exc).__name__}: {exc}"
            return VerificationResult(
                "fail", "partial", ["HOST_RERUN_FAILED"], details, str(snap))
        if rp.returncode != 0:
            details["rerun_stderr"] = rp.stderr[-500:]
            return VerificationResult(
                "fail", "partial", ["HOST_RERUN_FAILED"], details, str(snap))
        try:
            produced = json.loads(rp.stdout)
        except ValueError:
            details["rerun_stdout"] = rp.stdout[-500:]
            return VerificationResult(
                "fail", "partial", ["HOST_RERUN_INVALID_OUTPUT"], details,
                str(snap))
        if not isinstance(produced, Mapping):
            return VerificationResult(
                "fail", "partial", ["HOST_RERUN_INVALID_OUTPUT"], details,
                str(snap))
        details["host_rerun_executed"] = True
    mismatches: list[str] = []
    for key, exp in expected.items():
        if key not in produced:
            mismatches.append(f"MISSING:{key}")
            continue
        got = produced[key]
        exp_val = exp.get("value") if isinstance(exp, Mapping) else exp
        if isinstance(exp_val, (int, float)) and not isinstance(exp_val, bool) \
                and isinstance(got, (int, float)) and not isinstance(got, bool):
            if abs(float(got) - float(exp_val)) > tolerance:
                mismatches.append(f"DIFF:{key}")
        elif got != exp_val:
            mismatches.append(f"DIFF:{key}")
    details["mismatches"] = mismatches
    if mismatches:
        # 结构全过但假设被反驳 → 有效负结果
        return VerificationResult("negative", "negative",
                                  ["HYPOTHESIS_REFUTED"], details, str(snap))
    return VerificationResult("success", "success", [], details, str(snap))
