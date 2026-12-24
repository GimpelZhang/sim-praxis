"""W3 封装：未启动会话证明对象（VerifiedNoStartProof）。

分层约定（expert 2026-12-24 裁决）：
- 低层 ``TaskStore._mark_effect_aborted_before_start`` 不再接受调用者
  伪造的 mapping，只接受本模块冻结的 :class:`VerifiedNoStartProof`；
- 生产代码唯一合法构造路径是
  ``orchestrator.product.live_service.collect_unstarted_session_evidence``
  （经由本模块私有 ``_build_verified_no_start_proof``，仅该 collector 调用）；
- 不引入 HMAC/capability：当前边界是“仓内受信生产调用路径”，Python
  内部 API 不是安全边界；低层仍会在 CAS 内校验可校验的 DB 绑定字段。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_TASK_ID = re.compile(r"^pt-[0-9a-f]{12}$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_ALLOWED_PROBE = ("injected", "docker_ps_a")


@dataclass(frozen=True, init=False)
class VerifiedNoStartProof:
    """不可变证明：仅由 collector（或测试专用工厂）构造，字段精确绑定。"""

    task_id: str
    effect_key: str
    session_id: str
    reserved_ms: int
    revision: int
    ledger_sha256: str
    head_sha256: str
    head_count: int
    probe_source: str
    probe_trusted: bool
    verdict: str
    session_start_absent: bool
    container_absent: bool
    proxy_absent: bool
    checked_utc: str
    details_json: str

    def __init__(self, *args, **kwargs):  # pragma: no cover - 显式封口
        raise TypeError(
            "VerifiedNoStartProof 不可直接构造；生产唯一路径为 "
            "collect_unstarted_session_evidence（测试用显式 synthetic 工厂）")

    def as_dict(self) -> dict:
        return {
            "schema": "simpraxis.product.verified_no_start_proof.v1",
            "task_id": self.task_id,
            "effect_key": self.effect_key,
            "session_id": self.session_id,
            "reserved_ms": int(self.reserved_ms),
            "revision": int(self.revision),
            "ledger_sha256": self.ledger_sha256,
            "head_sha256": self.head_sha256,
            "head_count": int(self.head_count),
            "probe_source": self.probe_source,
            "probe_trusted": bool(self.probe_trusted),
            "verdict": self.verdict,
            "session_start_absent": bool(self.session_start_absent),
            "container_absent": bool(self.container_absent),
            "proxy_absent": bool(self.proxy_absent),
            "checked_utc": self.checked_utc,
        }

    def evidence_doc(self) -> dict:
        try:
            details = json.loads(self.details_json)
        except ValueError:
            details = {}
        if not isinstance(details, dict):
            details = {}
        return {
            "task_id": self.task_id,
            "effect_key": self.effect_key,
            "reserved_ms": int(self.reserved_ms),
            "reserved_session_id": self.session_id,
            "checked_utc": self.checked_utc,
            "verdict": self.verdict,
            "session_start_absent": bool(self.session_start_absent),
            "container_absent": bool(self.container_absent),
            "proxy_absent": bool(self.proxy_absent),
            "details": details,
        }


def _build_verified_no_start_proof(*, task_id: str, effect_key: str,
                                   session_id: str, reserved_ms: int,
                                   revision: int, ledger_sha256: str,
                                   head_sha256: str, head_count: int,
                                   probe_source: str,
                                   probe_trusted: bool,
                                   verdict: str,
                                   session_start_absent: bool,
                                   container_absent: bool,
                                   proxy_absent: bool,
                                   checked_utc: str,
                                   details_json: str
                                   ) -> VerifiedNoStartProof:
    """私有构造器：生产代码只能由 collect_unstarted_session_evidence 调用。"""
    if not isinstance(task_id, str) or not _TASK_ID.match(task_id):
        raise ValueError("bad task_id")
    if not isinstance(effect_key, str) or not _HEX64.match(effect_key):
        raise ValueError("bad effect_key")
    if not isinstance(session_id, str) or not _SESSION_ID.match(session_id):
        raise ValueError("bad session_id")
    if isinstance(reserved_ms, bool) or not isinstance(reserved_ms, int) \
            or reserved_ms <= 0:
        raise ValueError("bad reserved_ms")
    if isinstance(revision, bool) or not isinstance(revision, int) \
            or revision < 1:
        raise ValueError("bad revision")
    for name, val in (("ledger_sha256", ledger_sha256),
                      ("head_sha256", head_sha256)):
        if not isinstance(val, str) or not _HEX64.match(val):
            raise ValueError(f"bad {name}")
    if isinstance(head_count, bool) or not isinstance(head_count, int) \
            or head_count < 0:
        raise ValueError("bad head_count")
    if probe_source not in _ALLOWED_PROBE:
        raise ValueError("bad probe_source")
    if probe_trusted is not True:
        raise ValueError("proof 必须标记 probe_trusted=True")
    if verdict != "no_session_started":
        raise ValueError("bad verdict")
    if not (session_start_absent is True and container_absent is True
            and proxy_absent is True):
        raise ValueError("三项 absent 标志必须均为 True")
    if not isinstance(checked_utc, str) or not checked_utc.strip():
        raise ValueError("bad checked_utc")
    if not isinstance(details_json, str):
        raise ValueError("bad details_json")
    try:
        if not isinstance(json.loads(details_json), dict):
            raise ValueError("details_json 非对象")
    except ValueError as exc:
        raise ValueError(f"bad details_json: {exc}") from None
    p = object.__new__(VerifiedNoStartProof)
    for k, v in {
        "task_id": task_id, "effect_key": effect_key,
        "session_id": session_id, "reserved_ms": int(reserved_ms),
        "revision": int(revision), "ledger_sha256": ledger_sha256,
        "head_sha256": head_sha256, "head_count": int(head_count),
        "probe_source": probe_source, "probe_trusted": True,
        "verdict": verdict, "session_start_absent": True,
        "container_absent": True, "proxy_absent": True,
        "checked_utc": checked_utc, "details_json": details_json,
    }.items():
        object.__setattr__(p, k, v)
    return p




__all__ = ["VerifiedNoStartProof"]
