"""按需两次查库策略（G4：原离线验收规划器 retire，仅保留 TwoLookupPolicy）。"""
from __future__ import annotations

import hashlib
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError


class TwoLookupPolicy:
    """按需至多两次查库：启动一次 + 真实故障后一次（可追踪，不人为填）。"""

    def __init__(self, kb_search: Callable[[str, str], Mapping[str, Any]]):
        self.kb_search = kb_search
        self.rows: list[dict[str, Any]] = []

    def startup_lookup(self, query: str, *, version: str = "",
                       environment: str = "") -> dict[str, Any]:
        if self.rows:
            raise ProductError("SECOND_LOOKUP_WITHOUT_FAULT",
                               "启动查库只能一次；故障后再查须用 fault_relookup")
        res = dict(self.kb_search(query, "startup") or {})
        row = {"seq": 1, "phase": "startup", "query": query,
               "version": version, "environment": environment,
               "fault_error_digest": None,
               "result_status": res.get("status", "unknown")}
        self.rows.append(row)
        return {**res, "lookup": row}

    def fault_relookup(self, error_text: str, *, fault_id: str,
                       version: str = "") -> dict[str, Any]:
        if not error_text.strip() or not fault_id:
            raise ProductError("FREEFORM_RELOOKUP",
                               "非故障再查：须给真实错误与故障号")
        if len(self.rows) >= 2:
            raise ProductError("LOOKUP_BUDGET_EXCEEDED",
                               "查库至多两次（启动+真实故障），拒绝更多")
        if any(r["phase"] == "after_error" for r in self.rows):
            raise ProductError("SECOND_LOOKUP_WITHOUT_FAULT", "已做过故障再查")
        err_digest = hashlib.sha256(error_text.encode("utf-8")).hexdigest()
        res = dict(self.kb_search(error_text, "after_error") or {})
        row = {"seq": len(self.rows) + 1, "phase": "after_error",
               "query": error_text[:200], "version": version,
               "fault_id": fault_id, "fault_error_digest": err_digest,
               "result_status": res.get("status", "unknown")}
        self.rows.append(row)
        return {**res, "lookup": row}

    def rows_snapshot(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows]
