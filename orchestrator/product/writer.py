"""写入器沙盒（T6.2/AC17 离线部；1.1 A 批改为委托共用核心 ``writer_core``）。

保留沙盒限域：只允许写沙盒根，拒绝真实数据层、KB 仓与旧战役路径；版本化
写、幂等、中断保留旧版本、撤销优先与完整快照继承由 ``SnapshotCore`` 完成
（生产授权边界另见 ``ProductionWriterAdapter``，不以放宽校验替代授权）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.product.writer_core import (
    ProductionWriterAdapter, SnapshotCore, candidate_summary_digest,
    idempotency_key as core_idempotency_key,
    validate_approval as core_validate_approval)

_LIVE_FORBIDDEN = (
    "/mnt/artifacts/embodied-kb/data",
    "/home/vipuser/embodied-ai-sim-knowledge-base",
)
_OLD_FORBIDDEN = (
    "/mnt/artifacts/simpraxis/rsi_",
    "/mnt/artifacts/simpraxis/phase1",
    "/mnt/artifacts/simpraxis/phase2",
    "/mnt/artifacts/simpraxis/phase25",
    "/mnt/artifacts/simpraxis/phase26",
    "/mnt/artifacts/simpraxis/phase27",
    "/mnt/artifacts/simpraxis/phase281",
)


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _assert_sandbox(path: Path) -> None:
    rp = str(path.resolve(strict=False))
    for pref in _LIVE_FORBIDDEN:
        if rp == pref or rp.startswith(pref + "/"):
            raise ProductError("SANDBOX_LIVE_PATH_FORBIDDEN",
                               f"写入器拒绝写真实数据层/KB：{rp}")
    for pref in _OLD_FORBIDDEN:
        if rp == pref or rp.startswith(pref + "/") or rp.startswith(pref):
            raise ProductError("SANDBOX_OLD_PATH_FORBIDDEN",
                               f"写入器拒绝写旧战役/封存根：{rp}")


class WriterSandbox:
    """产品私有知识库沙盒（与旧 lancedb/旧表完全独立）。"""

    def __init__(self, root: "str | Path", *, kb_source: "str | Path",
                 now_fn: Callable[[], float] | None = None):
        _assert_sandbox(Path(root))
        self.core = SnapshotCore(root, kb_source=kb_source, clock=now_fn)
        self.root = self.core.root
        self.kb_source = Path(kb_source)
        self.now_fn = now_fn
        self.versions_dir = self.core.versions_dir
        self.staging_dir = self.core.staging_dir
        self.current_path = self.core.current_path
        self.receipts_path = self.core.receipts_path
        self.revocations_path = self.core.revocations_path
        self.lock_path = self.core.lock_path

    @property
    def _fault_inject(self):
        return self.core._fault_inject

    @_fault_inject.setter
    def _fault_inject(self, fn) -> None:
        self.core._fault_inject = fn

    # -- 状态读取 -----------------------------------------------------------
    def current(self) -> "dict[str, Any] | None":
        return self.core.current()

    def revocations(self) -> list[dict[str, Any]]:
        return self.core.revocations()

    def receipts(self) -> list[dict[str, Any]]:
        return self.core.receipts()

    def current_version_dir(self) -> "Path | None":
        return self.core.current_version_dir()

    def _is_revoked(self, candidate_id: str, candidate_digest: str) -> bool:
        return self.core.is_revoked(candidate_id, candidate_digest)

    @staticmethod
    def _validate_approval(candidate: Mapping[str, Any],
                           approval: Mapping[str, Any]) -> None:
        core_validate_approval(candidate, approval)

    @staticmethod
    def idempotency_key(candidate: Mapping[str, Any],
                        approval: Mapping[str, Any],
                        *, target_scope: str = "private_kb") -> str:
        return core_idempotency_key(candidate, approval,
                                    target_scope=target_scope)

    # -- 交付/撤销/检索 -----------------------------------------------------
    def deliver(self, candidate: Mapping[str, Any],
                approval: Mapping[str, Any],
                *, target_scope: str = "private_kb") -> dict[str, Any]:
        return self.core.deliver(candidate, approval,
                                 target_scope=target_scope)

    def revoke(self, *, candidate_id: str = "", candidate_digest: str = "",
               reason: str = "") -> dict[str, Any]:
        return self.core.revoke(candidate_id=candidate_id,
                                candidate_digest=candidate_digest,
                                reason=reason)

    def lookup(self, query: str, *, top_k: int = 5) -> dict[str, Any]:
        """在当前完整版本检索（撤销项不再放出；历史版本目录留档可审计）。"""
        res = self.core.search(query, top_k=top_k, phase="lookup")
        if res.get("status") == "ok" and not res.get("hits"):
            res["status"] = "zero_hits"
        return res


__all__ = [
    "WriterSandbox", "ProductionWriterAdapter", "SnapshotCore",
    "candidate_summary_digest",
]
