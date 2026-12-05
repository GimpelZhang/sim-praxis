"""S2-B1 验收四层之②：visual_rollout 证据面（只记录不判词；计划 §0.2）。

红线：帧/视频**只供人类审阅与双通道复核**，不得作为判词依据；本模块不调用
任何视觉模型（硬规则 1 的视觉边界照旧——visual_rollout 是唯一视觉入口，
且只走 ``ModelGateway.call_visual`` 之外的宿主侧调用；证据采集本身零 LLM）。

产物：``root/<session_id>/frames/`` 下逐帧文件 + ``manifest.json``（0600，
逐件 sha256/字节数/步号/元数据，``judged=false`` 显式声明非判词面）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z

SCHEMA = "simpraxis.s2b1.visual_evidence.v1"
_ALLOWED_SUFFIX = frozenset({".png", ".jpg", ".jpeg", ".mp4", ".webm", ".npy"})


class EvidenceError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class EvidenceArchive:
    """一次 run 的证据归档器（只写不判）。"""

    def __init__(self, root: Path, session_id: str) -> None:
        if not session_id or "/" in session_id:
            raise EvidenceError("BAD_SESSION_ID", session_id)
        self.root = fsutil.ensure_private_dir(Path(root) / session_id, mode=0o700)
        self.frames_dir = fsutil.ensure_private_dir(self.root / "frames", mode=0o700)
        self.session_id = session_id
        self.entries: "list[dict[str, Any]]" = []
        self.finalized = False

    def add_frame(self, *, step: int, data: bytes,
                  suffix: str = ".png",
                  meta: "Mapping[str, Any] | None" = None) -> "dict[str, Any]":
        return self._add(kind="frame", step=step, data=data,
                         suffix=suffix, meta=meta)

    def add_clip(self, *, name: str, data: bytes, suffix: str = ".mp4",
                 meta: "Mapping[str, Any] | None" = None) -> "dict[str, Any]":
        return self._add(kind="clip", step=-1, data=data,
                         suffix=suffix, meta=meta, name=name)

    def _add(self, *, kind: str, step: int, data: bytes, suffix: str,
             meta: "Mapping[str, Any] | None",
             name: "str | None" = None) -> "dict[str, Any]":
        if self.finalized:
            raise EvidenceError("ALREADY_FINALIZED", self.session_id)
        if not isinstance(data, (bytes, bytearray)):
            raise EvidenceError("DATA_NOT_BYTES", type(data).__name__)
        if suffix not in _ALLOWED_SUFFIX:
            raise EvidenceError("SUFFIX_NOT_ALLOWED", suffix)
        if step < -1:
            raise EvidenceError("BAD_STEP", str(step))
        stem = name or (f"frame_{step:06d}" if kind == "frame" else "clip")
        if "/" in stem or stem.startswith("."):
            raise EvidenceError("BAD_NAME", stem)
        target = self.frames_dir / f"{stem}{suffix}"
        if target.exists():
            raise EvidenceError("DUPLICATE_NAME", target.name)
        fsutil.atomic_write_bytes(target, bytes(data), mode=0o600)
        entry = {
            "kind": kind,
            "name": target.name,
            "step": int(step),
            "bytes": len(data),
            "sha256": _sha256(bytes(data)),
            "meta": dict(meta or {}),
        }
        self.entries.append(entry)
        return entry

    def finalize(self) -> "dict[str, Any]":
        if self.finalized:
            raise EvidenceError("ALREADY_FINALIZED", self.session_id)
        manifest = {
            "schema": SCHEMA,
            "session_id": self.session_id,
            # 只记录不判词：消费方不得以本件作 success 判据。
            "judged": False,
            "note": "visual_rollout 证据面：供人类审阅/双通道复核，不作判词",
            "created_iso": utc_now_iso_z(),
            "entries": self.entries,
            "total_bytes": sum(e["bytes"] for e in self.entries),
        }
        path = self.root / "manifest.json"
        fsutil.atomic_write_text(
            path, json.dumps(manifest, ensure_ascii=False, indent=2,
                             sort_keys=True) + "\n", mode=0o600)
        self.finalized = True
        return manifest
