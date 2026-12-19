"""知识使用五级记录（T6.3）：命中 / 投递 / 可观测读取 / 实际调用修改 / 独立验证。

证据不足一律记 ``unknown``，不升格：文字塞进 prompt 仅算「投递」；实际使用
要有被调用脚本摘要 + 运行记录或可核的决策差异；独立验证通过也不自动声称
带来因果增益。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError

LEVELS = ("hit", "delivered", "observed_read", "actual_invoked_modified",
          "independently_verified")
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


def _evidence_ok(level: str, evidence: Mapping[str, Any]) -> bool:
    req = _REQUIRED_EVIDENCE[level]
    return all(str(evidence.get(k, "")).strip() for k in req)


class UsageLedger:
    def __init__(self, path: "str | Path"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    def record(self, *, asset_id: str, level: str,
               evidence: Mapping[str, Any],
               ts_iso: str | None = None) -> dict[str, Any]:
        if not asset_id:
            raise ProductError("USAGE_ASSET_EMPTY", "asset_id 非空")
        if not _valid_level(level):
            raise ProductError("USAGE_LEVEL_UNKNOWN", f"未知使用级别：{level!r}")
        ev = dict(evidence or {})
        ok = _evidence_ok(level, ev)
        row = {
            "ts_iso": ts_iso or time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime()),
            "asset_id": asset_id,
            "level": level if ok else "unknown",
            "claimed_level": level,
            "status": "recorded" if ok else "unknown",
            "evidence_ok": ok,
            "evidence_keys": sorted(ev.keys()),
            "evidence": ev if ok else {"note": "证据不足，记 unknown（不升格）"},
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
        unknown = 0
        by_asset: dict[str, list[str]] = {}
        for r in rows:
            if r.get("status") == "unknown":
                unknown += 1
                by_asset.setdefault(r["asset_id"], []).append("unknown")
                continue
            counts[r["level"]] += 1
            by_asset.setdefault(r["asset_id"], []).append(r["level"])
        return {
            "schema": "simpraxis.product.usage_summary.v1",
            "levels": {lv: {"label": _LEVEL_LABEL[lv], "count": counts[lv]}
                       for lv in LEVELS},
            "unknown": unknown,
            "assets": by_asset,
            "note": ("命中/投递/可观测读取/实际调用修改/独立验证分开记；"
                     "文字进入 prompt 仅算投递；独立验证不自动声称因果增益。"),
        }
