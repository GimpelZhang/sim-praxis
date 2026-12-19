"""写入器离线能力（T6.2，AC17 离线部）：沙盒限定的版本化私有资产库。

流水线：候选 → 已签收（approval）→ 校验 → 暂存新版本 → 建索引并探查 →
原子切换 → 入库回执。幂等键 = 候选内容摘要 + 目标范围 + 批准记录摘要；
失败/中断保留上一个完整版本；撤销后禁止新投递并保留历史引用与审计；
并发由文件锁串行化，重试不增重复项。**只允许写沙盒根**，拒绝真实数据层、
KB 仓与旧战役路径。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.product.retrieval import RetrievalIndex

_LIVE_FORBIDDEN = (
    "/mnt/artifacts/embodied-kb/data",
    "/home/vipuser/embodied-ai-sim-knowledge-base",
)
_OLD_FORBIDDEN = (
    "/mnt/artifacts/simpraxis/rsi_",
    "/mnt/artifacts/simpraxis/phase1",
    "/mnt/artifacts/simpraxis/phase2",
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
        if rp == pref or rp.startswith(pref) or rp.startswith(pref + "/"):
            raise ProductError("SANDBOX_OLD_PATH_FORBIDDEN",
                               f"写入器拒绝写旧战役/封存根：{rp}")


def _now_iso(ts: "float | None" = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(ts if ts is not None else time.time()))


class WriterSandbox:
    """产品私有知识库沙盒（与旧 lancedb/旧表完全独立）。"""

    def __init__(self, root: "str | Path", *, kb_source: "str | Path",
                 now_fn: Callable[[], float] | None = None):
        self.root = Path(root)
        _assert_sandbox(self.root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        self.kb_source = Path(kb_source)
        self.now_fn = now_fn or time.time
        self.versions_dir = self.root / "versions"
        self.staging_dir = self.root / "staging"
        self.versions_dir.mkdir(exist_ok=True, mode=0o700)
        self.staging_dir.mkdir(exist_ok=True, mode=0o700)
        self.current_path = self.root / "current.json"
        self.receipts_path = self.root / "receipts.jsonl"
        self.revocations_path = self.root / "revocations.json"
        self.lock_path = self.root / "writer.lock"
        self._fault_inject: "Callable[[str], None] | None" = None

    # -- 状态读取 -----------------------------------------------------------
    def current(self) -> "dict[str, Any] | None":
        if not self.current_path.is_file():
            return None
        return json.loads(self.current_path.read_text(encoding="utf-8"))

    def revocations(self) -> list[dict[str, Any]]:
        if not self.revocations_path.is_file():
            return []
        return json.loads(self.revocations_path.read_text(encoding="utf-8"))

    def _is_revoked(self, candidate_id: str, candidate_digest: str,
                    items: "list[dict[str, Any]] | None" = None) -> bool:
        revs = self.revocations()
        for r in revs:
            if r.get("candidate_id") and r["candidate_id"] == candidate_id:
                return True
            if r.get("candidate_digest") and \
                    r["candidate_digest"] == candidate_digest:
                return True
        return False

    def receipts(self) -> list[dict[str, Any]]:
        if not self.receipts_path.is_file():
            return []
        return [json.loads(line) for line in
                self.receipts_path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def current_version_dir(self) -> "Path | None":
        cur = self.current()
        if not cur:
            return None
        return self.root / cur["version_dir"]

    def _active_items(self) -> "list[dict[str, Any]]":
        cur = self.current()
        if not cur:
            return []
        items = cur.get("items") or []
        return [it for it in items
                if not self._is_revoked(str(it.get("id", "")),
                                        str(it.get("candidate_digest", "")))]

    # -- 签收校验 -----------------------------------------------------------
    @staticmethod
    def _validate_approval(candidate: Mapping[str, Any],
                           approval: Mapping[str, Any]) -> None:
        if not approval or approval.get("schema") != \
                "simpraxis.product.kb_approval.v1":
            raise ProductError("APPROVAL_INVALID", "缺少合法签收记录")
        if approval.get("kb_state") != "已签收，待入库":
            raise ProductError("APPROVAL_NOT_PENDING",
                               f"签收状态非「已签收，待入库」："
                               f"{approval.get('kb_state')!r}")
        if approval.get("candidate_digest") != \
                candidate.get("candidate_version_digest"):
            raise ProductError("APPROVAL_DIGEST_MISMATCH",
                               "签收记录与候选版本摘要不一致")
        if approval.get("target_scope") != "private_kb":
            raise ProductError("APPROVAL_SCOPE_NOT_PRIVATE",
                               "本写入器只接受私有 KB 范围签收")
        if not approval.get("approver_id") or not approval.get("decision_id"):
            raise ProductError("APPROVAL_INVALID", "签收缺真人/决定号")

    @staticmethod
    def idempotency_key(candidate: Mapping[str, Any],
                        approval: Mapping[str, Any],
                        *, target_scope: str = "private_kb") -> str:
        content_digest = _sha_text(_canon({
            "id": candidate.get("id"),
            "title": candidate.get("title"),
            "problem": candidate.get("problem"),
            "approach": candidate.get("approach"),
            "applicable_conditions": candidate.get("applicable_conditions"),
            "failed_attempts": candidate.get("failed_attempts"),
            "limitations": candidate.get("limitations"),
            "content": candidate.get("content", ""),
            "candidate_version_digest":
                candidate.get("candidate_version_digest"),
        }))
        approval_digest = _sha_text(_canon(dict(approval)))
        return _sha_text(_canon({
            "content_digest": content_digest, "target_scope": target_scope,
            "approval_digest": approval_digest}))

    # -- 交付 ---------------------------------------------------------------
    def deliver(self, candidate: Mapping[str, Any],
                approval: Mapping[str, Any],
                *, target_scope: str = "private_kb") -> dict[str, Any]:
        """呈递候选用已签收记录 → 原子写入沙盒新版本并返回回执。"""
        self._validate_approval(candidate, approval)
        cid = str(candidate.get("id") or "")
        cdigest = str(candidate.get("candidate_version_digest") or "")
        if not cid or not cdigest:
            raise ProductError("CANDIDATE_INVALID", "候选缺 id/版本摘要")
        key = self.idempotency_key(candidate, approval,
                                   target_scope=target_scope)
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lockfh:
            fcntl.flock(lockfh.fileno(), fcntl.LOCK_EX)
            try:
                for r in self.receipts():
                    if r.get("idempotency_key") == key:
                        r["duplicate"] = True
                        return r
                if self._is_revoked(cid, cdigest):
                    raise ProductError("REVOKED_NO_DELIVERY",
                                       "候选已撤销：禁止新投递")
                if not str(candidate.get("content", "")).strip():
                    raise ProductError("CANDIDATE_CONTENT_EMPTY",
                                       "候选正文为空，拒绝入库")
                return self._deliver_locked(candidate, approval, key,
                                            target_scope)
            except ProductError:
                raise
            except OSError as exc:
                raise ProductError("WRITE_FAILED",
                                   f"写入器失败（旧版本保持可读）：{exc}") \
                    from None
            finally:
                fcntl.flock(lockfh.fileno(), fcntl.LOCK_UN)

    def _fault(self, phase: str) -> None:
        if self._fault_inject is not None:
            self._fault_inject(phase)

    def _deliver_locked(self, candidate: Mapping[str, Any],
                        approval: Mapping[str, Any], key: str,
                        target_scope: str) -> dict[str, Any]:
        import re as _re
        existing = [int(m.group(1)) for p in self.versions_dir.iterdir()
                    if p.is_dir() and (m := _re.fullmatch(r"v(\d{4,})", p.name))]
        cur = self.current()
        version_no = max(existing + ([int(cur["version"])] if cur else [0])) + 1
        version_name = f"v{version_no:04d}"
        staging = self.staging_dir / f"{version_name}-{uuid.uuid4().hex[:8]}"
        staging.mkdir(parents=True, mode=0o700)
        try:
            items = list(self._active_items())
            cid = str(candidate["id"])
            cdigest = str(candidate["candidate_version_digest"])
            body = str(candidate.get("content", ""))
            rel = f"signed/{cid}.md"
            item_path = staging / rel
            item_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            item_path.write_text(body, encoding="utf-8")
            content_sha = _sha_text(body)
            signed_item = {
                "id": cid,
                "relpath": rel,
                "sha256": content_sha,
                "title": str(candidate.get("title", cid)),
                "version": str(candidate.get("version", cdigest[:12])),
                "applicable": str(candidate.get("applicable_conditions", "")),
                "license": "private-signed",
                "candidate_digest": cdigest,
                "approval_digest": _sha_text(_canon(dict(approval))),
                "target_scope": target_scope,
                "recorded_at_iso": _now_iso(self.now_fn()),
            }
            # 同 id 旧版本替换（旧版本目录留档不删）
            items = [it for it in items if it.get("id") != cid] + [signed_item]
            manifest = {"schema": "simpraxis.product.signed_manifest.v1",
                        "version": version_name, "items": items}
            (staging / "signed_manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2,
                           sort_keys=True) + "\n", encoding="utf-8")
            self._fault("during_staging")
            # 建索引并探查（用同一检索器验证新资产可被正文查询命中）
            index = RetrievalIndex(self.kb_source, signed_root=staging)
            probe_query = (str(candidate.get("title", "")) + " " +
                           str(candidate.get("problem", ""))).strip()
            probe = index.search(probe_query, top_k=10, phase="probe")
            self._fault("during_index")
            probe_hits = [h for h in probe["hits"]
                          if h["source_id"] == "signed:" + cid]
            if not probe_hits:
                raise ProductError("INDEX_PROBE_FAILED",
                                   f"索引探查未命中新签收资产：{cid}")
            index_doc = {
                "schema": "simpraxis.product.kb_index.v1",
                "version": version_name,
                "source_inventory": index.source_inventory(),
                "probe": {"query": probe_query,
                          "hit_source_id": probe_hits[0]["source_id"],
                          "locator": probe_hits[0]["locator"],
                          "sha256": probe_hits[0]["sha256"]},
                "signed_manifest_sha256": _sha_text(
                    json.dumps(manifest, ensure_ascii=False, sort_keys=True)),
            }
            (staging / "index.json").write_text(
                json.dumps(index_doc, ensure_ascii=False, indent=2,
                           sort_keys=True) + "\n", encoding="utf-8")
            receipt = {
                "schema": "simpraxis.product.kb_receipt.v1",
                "receipt_id": "kbr-" + uuid.uuid4().hex[:12],
                "idempotency_key": key,
                "version": version_name,
                "candidate_id": cid,
                "candidate_digest": cdigest,
                "approval_digest": signed_item["approval_digest"],
                "target_scope": target_scope,
                "content_sha256": content_sha,
                "item_relpath": rel,
                "index_probe": index_doc["probe"],
                "created_at_iso": _now_iso(self.now_fn()),
                "duplicate": False,
            }
            self._fault("before_switch")
            # 原子切换：先把 staging 移入 versions/，再 os.replace 指针
            final_dir = self.versions_dir / version_name
            if final_dir.exists():
                shutil.rmtree(staging)
                raise ProductError("VERSION_EXISTS", str(final_dir))
            os.replace(staging, final_dir)
            pointer = {
                "schema": "simpraxis.product.kb_current.v1",
                "version": version_no,
                "version_dir": f"versions/{version_name}",
                "version_name": version_name,
                "items": items,
                "receipt_id": receipt["receipt_id"],
                "switched_at_iso": _now_iso(self.now_fn()),
            }
            tmp = self.root / f".current.{uuid.uuid4().hex}.tmp"
            tmp.write_text(json.dumps(pointer, ensure_ascii=False, indent=2,
                                      sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp, self.current_path)
            with self.receipts_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(receipt, ensure_ascii=False,
                                    sort_keys=True) + "\n")
            try:
                self.receipts_path.chmod(0o600)
            except OSError:
                pass
            return receipt
        except Exception:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise

    # -- 撤销与查询 ---------------------------------------------------------
    def revoke(self, *, candidate_id: str = "", candidate_digest: str = "",
               reason: str = "") -> dict[str, Any]:
        if not candidate_id and not candidate_digest:
            raise ProductError("REVOKE_EMPTY", "撤销须给候选 id 或摘要")
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lockfh:
            fcntl.flock(lockfh.fileno(), fcntl.LOCK_EX)
            try:
                revs = self.revocations()
                entry = {"candidate_id": candidate_id,
                         "candidate_digest": candidate_digest,
                         "reason": reason,
                         "revoked_at_iso": _now_iso(self.now_fn())}
                revs.append(entry)
                tmp = self.root / f".rev.{uuid.uuid4().hex}.tmp"
                tmp.write_text(json.dumps(revs, ensure_ascii=False, indent=2,
                                          sort_keys=True) + "\n",
                               encoding="utf-8")
                os.replace(tmp, self.revocations_path)
                return entry
            finally:
                fcntl.flock(lockfh.fileno(), fcntl.LOCK_UN)

    def lookup(self, query: str, *, top_k: int = 5) -> dict[str, Any]:
        """在**当前版本**检索（撤销项不再放出；历史版本目录保留）。"""
        vdir = self.current_version_dir()
        if vdir is None:
            return {"status": "no_version", "hits": []}
        index = RetrievalIndex(self.kb_source, signed_root=vdir)
        res = index.search(query, top_k=top_k, phase="lookup")
        hits = []
        for h in res["hits"]:
            sid = h["source_id"]
            if sid.startswith("signed:"):
                it = next((x for x in (self.current() or {}).get("items") or []
                           if "signed:" + str(x.get("id")) == sid), None)
                if it and self._is_revoked(str(it.get("id", "")),
                                           str(it.get("candidate_digest", ""))):
                    continue
            hits.append(h)
        res["hits"] = hits
        res["status"] = "ok" if hits else "zero_hits"
        res["current_version"] = (self.current() or {}).get("version_name")
        return res
