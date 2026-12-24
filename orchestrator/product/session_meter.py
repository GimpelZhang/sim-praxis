"""受控会话/触碰点计量（T3.1）：复用 SessionLedger 协议并强制分账。

- 每次真实会话先占额度、起止各写一行（成功/失败/超时/崩溃均经 finish 记）；
  缺 usage 记 ``UNKNOWN``，不补零；会话面与网关面分列，**不能用网关 0 呼
  宣称零成本**（协议价格记 UNKNOWN）。
- 本模块只写显式传入的产品任务状态路径（SessionLedger(path)），不触旧账。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.rsi_bridge.session_ledger import (
    SessionLedger, SessionLedgerError)


class SessionMeter:
    def __init__(self, ledger_path: "str | Path", *,
                 hard_cap_sessions: int = 6):
        self.path = Path(ledger_path)
        self.ledger = SessionLedger(self.path,
                                    hard_cap_sessions=hard_cap_sessions)
        self.gateway_rows: list[dict[str, Any]] = []

    def start_session(self, *, session_id: str, touchpoint: str,
                      model: str = "mock-session",
                      meta: "Mapping[str, Any] | None" = None
                      ) -> dict[str, Any]:
        try:
            return self.ledger.start(session_id=session_id, model=model,
                                     task=touchpoint, touchpoint=touchpoint,
                                     meta=meta)
        except SessionLedgerError as exc:
            raise ProductError(exc.code, exc.detail) from None

    def finish_session(self, *, session_id: str,
                       usage: "Mapping[str, Any] | None",
                       exit_status: str = "OK",
                       elapsed_s: "float | None" = None,
                       meta: "Mapping[str, Any] | None" = None
                       ) -> dict[str, Any]:
        try:
            return self.ledger.finish(session_id=session_id,
                                      usage=usage, exit_status=exit_status,
                                      elapsed_s=elapsed_s, meta=meta)
        except SessionLedgerError as exc:
            raise ProductError(exc.code, exc.detail) from None

    def record_gateway_call(self, row: Mapping[str, Any]) -> None:
        r = dict(row)
        r.setdefault("event", "call")
        self.gateway_rows.append(r)

    def summary(self) -> dict[str, Any]:
        s = self.ledger.summary(gateway_rows=self.gateway_rows)
        s["cost_statement"] = (
            "会话面价格 UNKNOWN（缺 usage 不补零）；网关面实呼 "
            f"{s['gateway_face'].get('calls', 0)} 次——不能用网关 0 呼宣称零成本")
        return s

    def total_cost_display(self) -> dict[str, Any]:
        s = self.ledger.summary(gateway_rows=self.gateway_rows)
        return {
            "gateway_calls": s["gateway_face"].get("calls"),
            "sessions_started": s["session_face"]["sessions_started"],
            "usage_unknown": s["session_face"]["usage_unknown"],
            "price": "UNKNOWN",
        }
