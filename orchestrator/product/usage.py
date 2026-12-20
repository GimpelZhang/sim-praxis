"""知识使用五级记录（T6.3）：命中 / 投递 / 可观测读取 / 实际调用修改 / 独立验证。

证据不足一律记 ``unknown``，不升格：文字塞进 prompt 仅算「投递」；实际使用
要有被调用脚本摘要 + 运行记录或可核的决策差异；独立验证通过也不自动声称
带来因果增益。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError

LEVELS = ("hit", "delivered", "observed_read", "actual_invoked_modified",
          "independently_verified")
REUSE_KINDS = ("code", "environment", "fault", "decision")
_PATH_EVIDENCE_KEYS = ("delivery_record", "read_log", "run_record",
                       "verify_report")
_SHA_KEYS = ("prompt_sha256", "file_sha256", "script_sha256",
             "report_sha256")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_LEVEL_LABEL = {
    "hit": "命中", "delivered": "投递", "observed_read": "可观测读取",
    "actual_invoked_modified": "实际调用/修改",
    "independently_verified": "独立验证",
}
_REQUIRED_EVIDENCE = {
    "hit": ("query_id",),
    "delivered": ("delivery_record", "prompt_sha256"),
    "observed_read": ("read_log", "file_sha256"),
    "actual_invoked_modified": ("script_sha256", "run_record"),
    "independently_verified": ("verify_report", "report_sha256"),
}


def _valid_level(level: str) -> bool:
    return level in LEVELS


def _evidence_ok(level: str, evidence: Mapping[str, Any], *,
                 verify_files: bool = False) -> bool:
    req = _REQUIRED_EVIDENCE[level]
    if not all(str(evidence.get(k, "")).strip() for k in req):
        return False
    if not verify_files:
        return True
    for k in req:
        v = str(evidence.get(k, "")).strip()
        if k in _PATH_EVIDENCE_KEYS:
            p = Path(v)
            if not p.is_file() or p.is_symlink():
                return False
        elif k in _SHA_KEYS and not _SHA_RE.match(v):
            return False
    return True


class UsageLedger:
    def __init__(self, path: "str | Path", *, verify_files: bool = False):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.verify_files = bool(verify_files)

    def record(self, *, asset_id: str, level: str,
               evidence: Mapping[str, Any],
               reuse_kind: str | None = None,
               ts_iso: str | None = None) -> dict[str, Any]:
        if not asset_id:
            raise ProductError("USAGE_ASSET_EMPTY", "asset_id 非空")
        if not _valid_level(level):
            raise ProductError("USAGE_LEVEL_UNKNOWN", f"未知使用级别：{level!r}")
        if reuse_kind is not None and reuse_kind not in REUSE_KINDS:
            raise ProductError("USAGE_REUSE_KIND_UNKNOWN",
                               f"未知复用类型：{reuse_kind!r}")
        ev = dict(evidence or {})
        ok = _evidence_ok(level, ev, verify_files=self.verify_files)
        row = {
            "ts_iso": ts_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime()),
            "asset_id": asset_id,
            "level": level if ok else "unknown",
            "claimed_level": level,
            "reuse_kind": reuse_kind,
            "status": "recorded" if ok else "unknown",
            "evidence_ok": ok,
            "evidence_keys": sorted(ev.keys()),
            "evidence": ev if ok else {"note": "证据不足，记 unknown（不升格）"},
        }
        if not ok and self.verify_files:
            row["evidence"] = {"note": "证据引用未指向真实文件/摘要，记 unknown"}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        return row

    def record_decision(self, *, asset_id: str, decision: str,
                        rationale: str, evidence: Mapping[str, Any],
                        reuse_kind: str = "decision",
                        ts_iso: str | None = None) -> dict[str, Any]:
        """无脚本执行证据的决策另记「有依据采纳」或「拒用」，不伪造调用。"""
        if not asset_id:
            raise ProductError("USAGE_ASSET_EMPTY", "asset_id 非空")
        if decision not in ("adopted_with_basis", "rejected"):
            raise ProductError("USAGE_DECISION_INVALID",
                               f"decision 须 adopted_with_basis|rejected：{decision!r}")
        if reuse_kind not in REUSE_KINDS:
            raise ProductError("USAGE_REUSE_KIND_UNKNOWN",
                               f"未知复用类型：{reuse_kind!r}")
        ev = dict(evidence or {})
        ok = bool(str(rationale).strip()) and bool(ev)
        if ok and self.verify_files:
            for k, v in ev.items():
                sv = str(v)
                if k in _PATH_EVIDENCE_KEYS or (
                        isinstance(v, str) and "/" in sv and
                        not _SHA_RE.match(sv)):
                    if not Path(sv).is_file():
                        ok = False
        row = {
            "ts_iso": ts_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime()),
            "asset_id": asset_id,
            "level": "decision_evidence",
            "decision": decision if ok else "unknown",
            "claimed_decision": decision,
            "reuse_kind": reuse_kind,
            "rationale": rationale,
            "status": "recorded" if ok else "unknown",
            "actual_invocation": False,
            "evidence": ev,
            "note": "决策复用不计入实际调用/修改级别；证据不足记 unknown",
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        return row

    def rows(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        return [json.loads(line) for line in
                self.path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def summary(self) -> dict[str, Any]:
        rows = self.rows()
        counts = {lv: 0 for lv in LEVELS}
        reuse_kinds = {k: 0 for k in REUSE_KINDS}
        decisions = {"adopted_with_basis": 0, "rejected": 0}
        unknown = 0
        by_asset: dict[str, list[str]] = {}
        for r in rows:
            if r.get("status") == "unknown":
                unknown += 1
                by_asset.setdefault(r["asset_id"], []).append("unknown")
                continue
            if r.get("level") == "decision_evidence":
                dec = r.get("decision")
                if dec in decisions:
                    decisions[dec] += 1
                if r.get("reuse_kind") in reuse_kinds:
                    reuse_kinds[r["reuse_kind"]] += 1
                by_asset.setdefault(r["asset_id"], []).append(
                    f"decision:{dec}")
                continue
            counts[r["level"]] += 1
            if r.get("reuse_kind") in reuse_kinds:
                reuse_kinds[r["reuse_kind"]] += 1
            by_asset.setdefault(r["asset_id"], []).append(r["level"])
        return {
            "schema": "simpraxis.product.usage_summary.v1",
            "levels": {lv: {"label": _LEVEL_LABEL[lv], "count": counts[lv]}
                       for lv in LEVELS},
            "reuse_kinds": reuse_kinds,
            "decisions": decisions,
            "unknown": unknown,
            "assets": by_asset,
            "note": ("命中/投递/可观测读取/实际调用修改/独立验证分开记；"
                     "文字进入 prompt 仅算投递；独立验证不自动声称因果增益。"),
        }
