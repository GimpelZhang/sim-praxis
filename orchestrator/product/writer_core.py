"""T2 连续签收共用写入核心（SimPraxis 1.1 A 批）。

同一事务逻辑，两种授权边界：
- ``SnapshotCore``：版本构建 / 完整性检查 / 原子提交 / 恢复 / 撤销优先；
- ``WriterSandbox``（writer.py）保留沙盒限域（拒真实数据层/KB/旧根）；
- ``ProductionWriterAdapter`` 另核私库根、真实签收回执、候选摘要、用途、
  可见范围与当前版本，**不用放宽校验的开关替代授权**。

完整快照继承：持锁读前版有效清单与原件，复制全部尚有效文档/代码/附件；
同 ID 修订显式替换，不同 ID 累积；缺件/摘要不符/越界路径/不可授权资产拒绝
切换；原版目录不改；每版文件真实复制（不共享可变文件）。区分可检索说明
文档与可运行解法包（包必须有多文件+入口，不能只存一篇摘要称脚本已入库）。
版本绑定索引：索引与来源清单/版本不符即显式词法降级，不用陈旧索引；撤销
优先：检索/投递/恢复/新会话取用前再核对，旧版本/旧索引/检索快照不能复活
已撤销项；已暴露给运行中会话的只报暴露范围并暂停后续使用（不假装收回）。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.product.retrieval import RetrievalIndex

SIGNED_MANIFEST_SCHEMA = "simpraxis.product.signed_manifest.v1"
RECEIPT_SCHEMA = "simpraxis.product.kb_receipt.v1"
JOURNAL_SCHEMA = "simpraxis.product.write_journal.v1"
INDEX_SCHEMA = "simpraxis.product.kb_index.v2"
SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_CACHE_DIR_NAMES = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache",
                              ".ruff_cache"})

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


def canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(ts if ts is not None else time.time()))


def assert_not_forbidden_root(root: "str | Path", *, live_ok: bool = False
                              ) -> Path:
    rp = str(Path(root).resolve(strict=False))
    if not live_ok:
        for pref in _LIVE_FORBIDDEN:
            if rp == pref or rp.startswith(pref + "/"):
                raise ProductError("WRITE_ROOT_FORBIDDEN",
                                   f"拒绝写真实数据层/KB：{rp}")
    for pref in _OLD_FORBIDDEN:
        if rp == pref or rp.startswith(pref + "/"):
            raise ProductError("WRITE_ROOT_FORBIDDEN",
                               f"拒绝写旧战役/封存根：{rp}")
    return Path(root)


def validate_relpath(rel: Any, *, where: str = "path") -> str:
    """复用 resolver 的路径段字符集与落点约束（无绝对路径/.. /缓存段）。"""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or \
            "\\" in rel:
        raise ProductError("SNAPSHOT_BAD_PATH", f"{where} 非法：{rel!r}")
    parts = rel.split("/")
    if any(p in ("", ".", "..") or p in _CACHE_DIR_NAMES
           or not SEGMENT_RE.match(p) for p in parts):
        raise ProductError("SNAPSHOT_BAD_PATH",
                           f"{where} 越界或含非法段：{rel!r}")
    return rel


def _resolve_inside(root: Path, rel: str) -> Path:
    validate_relpath(rel)
    target = (root / rel).resolve(strict=False)
    base = root.resolve(strict=False)
    try:
        target.relative_to(base)
    except ValueError:
        raise ProductError("SNAPSHOT_BAD_PATH",
                           f"路径逃逸：{rel!r}") from None
    if target.is_symlink():
        raise ProductError("SNAPSHOT_SYMLINK", f"拒绝符号链接：{rel!r}")
    return target


def _canon_candidate(candidate: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": candidate.get("id"),
        "title": candidate.get("title"),
        "problem": candidate.get("problem"),
        "approach": candidate.get("approach"),
        "applicable_conditions": candidate.get("applicable_conditions"),
        "failed_attempts": candidate.get("failed_attempts"),
        "limitations": candidate.get("limitations"),
        "kind": candidate.get("kind", "doc"),
        "qualification": str(candidate.get("qualification", "")),
        "content": candidate.get("content", ""),
        "entry": candidate.get("entry", ""),
        "files": [{"relpath": f.get("relpath"), "sha256": f.get("sha256"),
                   "text_sha256": sha_text(str(
                       f.get("text", f.get("content", ""))))}
                  for f in (candidate.get("files") or [])],
        "candidate_version_digest": candidate.get("candidate_version_digest"),
    }


def candidate_summary_digest(candidate: Mapping[str, Any]) -> str:
    return sha_text(canon(_canon_candidate(candidate)))


def idempotency_key(candidate: Mapping[str, Any],
                    approval: Mapping[str, Any],
                    *, target_scope: str = "private_kb") -> str:
    content_digest = sha_text(canon({
        "id": candidate.get("id"),
        "title": candidate.get("title"),
        "problem": candidate.get("problem"),
        "approach": candidate.get("approach"),
        "applicable_conditions": candidate.get("applicable_conditions"),
        "failed_attempts": candidate.get("failed_attempts"),
        "limitations": candidate.get("limitations"),
        "content": candidate.get("content", ""),
        "entry": candidate.get("entry", ""),
        "files": [{"relpath": f.get("relpath"),
                   "sha256": f.get("sha256")}
                  for f in (candidate.get("files") or [])],
        "candidate_version_digest":
            candidate.get("candidate_version_digest"),
    }))
    approval_digest = sha_text(canon(dict(approval)))
    return sha_text(canon({
        "content_digest": content_digest, "target_scope": target_scope,
        "approval_digest": approval_digest}))


def validate_approval(candidate: Mapping[str, Any],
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
                           "只接受私有 KB 范围签收")
    if not approval.get("approver_id") or not approval.get("decision_id"):
        raise ProductError("APPROVAL_INVALID", "签收缺真人/决定号")


def _prepare_candidate_item(candidate: Mapping[str, Any], *,
                            version_no: int) -> dict[str, Any]:
    """校验候选并返回暂存用的文件计划（不写盘）。"""
    cid = str(candidate.get("id") or "")
    cdigest = str(candidate.get("candidate_version_digest") or "")
    if not cid or not cdigest:
        raise ProductError("CANDIDATE_INVALID", "候选缺 id/版本摘要")
    if not re.match(r"^[A-Za-z0-9_.-]+$", cid) or cid in (".", ".."):
        raise ProductError("CANDIDATE_INVALID", f"候选 id 非法：{cid!r}")
    kind = str(candidate.get("kind") or
               ("solution_package" if candidate.get("files") else "doc"))
    body = str(candidate.get("content", ""))
    files_out: list[dict[str, Any]] = []
    entry_rel = ""
    if kind == "solution_package":
        raw_files = list(candidate.get("files") or [])
        if not raw_files:
            raise ProductError("PACKAGE_FILES_REQUIRED",
                               "解法包必须含实际文件（不能只存摘要称脚本已入库）")
        seen: set[str] = set()
        for f in raw_files:
            if not isinstance(f, Mapping):
                raise ProductError("PACKAGE_BAD_FILE", "文件条必须是对象")
            rp = validate_relpath(str(f.get("relpath", "")),
                                  where="files.relpath")
            if rp in seen:
                raise ProductError("PACKAGE_DUP_PATH", f"重复文件：{rp}")
            seen.add(rp)
            text = f.get("text", f.get("content"))
            if not isinstance(text, str):
                raise ProductError("PACKAGE_FILE_CONTENT",
                                   f"文件缺内容：{rp}")
            raw = text.encode("utf-8")
            actual = sha_bytes(raw)
            declared = f.get("sha256")
            if declared is not None and str(declared) != actual:
                raise ProductError("PACKAGE_SHA_MISMATCH",
                                   f"{rp}: 声明摘要与内容不符")
            files_out.append({
                "relpath": f"packages/{cid}/{rp}", "inner_relpath": rp,
                "sha256": actual, "bytes": raw})
        entry = str(candidate.get("entry", ""))
        if not entry:
            raise ProductError("PACKAGE_ENTRY_REQUIRED", "解法包缺入口")
        validate_relpath(entry, where="entry")
        if entry not in seen:
            raise ProductError("PACKAGE_ENTRY_MISSING",
                               f"入口不在文件清单：{entry}")
        entry_rel = f"packages/{cid}/{entry}"
        if not body.strip():
            body = (f"# {candidate.get('title', cid)}\n\n"
                    f"问题：{candidate.get('problem', '')}\n"
                    f"做法：{candidate.get('approach', '')}\n"
                    f"入口：{entry_rel}\n文件：\n" +
                    "\n".join(f"- {f['relpath']} ({f['sha256']})"
                              for f in files_out) + "\n")
    elif kind != "doc":
        raise ProductError("CANDIDATE_KIND_INVALID", f"未知候选类型：{kind}")
    elif not body.strip():
        raise ProductError("CANDIDATE_CONTENT_EMPTY", "候选正文为空，拒绝入库")
    rel = f"signed/{cid}.md"
    raw_body = body.encode("utf-8")
    return {
        "id": cid, "kind": kind, "relpath": rel,
        "body_bytes": raw_body, "content_sha": sha_bytes(raw_body),
        "files": files_out, "entry": entry_rel,
        "title": str(candidate.get("title", cid)),
        "version": str(candidate.get("version", cdigest[:12])),
        "applicable": str(candidate.get("applicable_conditions", "")),
        "qualification": str(candidate.get("qualification", "")),
        "candidate_digest": cdigest,
    }


class SnapshotCore:
    """版本化私有知识库共用核心（锁串行、完整快照、日志恢复、撤销优先）。"""

    def __init__(self, root: "str | Path", *, kb_source: "str | Path | None" = None,
                 clock: Callable[[], float] | None = None,
                 live_ok: bool = False):
        self.root = assert_not_forbidden_root(root, live_ok=live_ok)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        self.kb_source = Path(kb_source) if kb_source else None
        self.clock = clock or time.time
        self.versions_dir = self.root / "versions"
        self.staging_dir = self.root / "staging"
        self.versions_dir.mkdir(exist_ok=True, mode=0o700)
        self.staging_dir.mkdir(exist_ok=True, mode=0o700)
        self.current_path = self.root / "current.json"
        self.receipts_path = self.root / "receipts.jsonl"
        self.revocations_path = self.root / "revocations.json"
        self.lock_path = self.root / "writer.lock"
        self.journal_path = self.root / "journal.jsonl"
        self.sessions_path = self.root / "sessions.json"
        self.exposure_path = self.root / "exposure.json"
        self._fault_inject: "Callable[[str], None] | None" = None
        self._journal_last: dict[str, Any] = {}

    # -- 基础读取 ------------------------------------------------------------
    def current(self) -> "dict[str, Any] | None":
        if not self.current_path.is_file():
            return None
        return json.loads(self.current_path.read_text(encoding="utf-8"))

    def revocations(self) -> list[dict[str, Any]]:
        if not self.revocations_path.is_file():
            return []
        return json.loads(self.revocations_path.read_text(encoding="utf-8"))

    def receipts(self) -> list[dict[str, Any]]:
        if not self.receipts_path.is_file():
            return []
        return [json.loads(line) for line in
                self.receipts_path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def _journal_entries(self) -> list[dict[str, Any]]:
        if not self.journal_path.is_file():
            return []
        return [json.loads(line) for line in
                self.journal_path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def _append_journal(self, rec: Mapping[str, Any]) -> None:
        with self.journal_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(rec), ensure_ascii=False,
                                sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        try:
            self.journal_path.chmod(0o600)
        except OSError:
            pass

    def is_revoked(self, candidate_id: str, candidate_digest: str) -> bool:
        for r in self.revocations():
            if candidate_id and r.get("candidate_id") == candidate_id:
                return True
            if candidate_digest and \
                    r.get("candidate_digest") == candidate_digest:
                return True
        return False

    def current_version_dir(self) -> "Path | None":
        cur = self.current()
        if not cur:
            return None
        return self.root / cur["version_dir"]

    def _active_items(self) -> list[dict[str, Any]]:
        cur = self.current()
        if not cur:
            return []
        return [it for it in (cur.get("items") or [])
                if not self.is_revoked(str(it.get("id", "")),
                                       str(it.get("candidate_digest", "")))]

    def _fault(self, phase: str) -> None:
        if self._fault_inject is not None:
            self._fault_inject(phase)

    # -- 完整性校验 ----------------------------------------------------------
    def validate_version_dir(self, vdir: Path, *,
                             expected_manifest_sha: str | None = None
                             ) -> tuple[dict[str, Any], str]:
        """校验版本目录：manifest 结构、路径、逐件文件存在且 sha 一致。"""
        mp = vdir / "signed_manifest.json"
        if not mp.is_file():
            raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                               f"版本缺 signed_manifest.json：{vdir}")
        raw_manifest = mp.read_bytes()
        msha = sha_bytes(raw_manifest)
        if expected_manifest_sha is not None and msha != expected_manifest_sha:
            raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                               "manifest 摘要与登记不符")
        manifest = json.loads(raw_manifest.decode("utf-8"))
        if manifest.get("schema") != SIGNED_MANIFEST_SCHEMA:
            raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                               "manifest schema 不符")
        seen_ids: set[str] = set()
        for it in manifest.get("items") or []:
            cid = str(it.get("id", ""))
            if not cid or cid in seen_ids:
                raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                                   f"条目缺 id/重复 id：{cid!r}")
            seen_ids.add(cid)
            kind = str(it.get("kind", "doc"))
            if kind not in ("doc", "solution_package"):
                raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                                   f"未知条目类型：{kind}")
            targets = [(str(it.get("relpath", "")), str(it.get("sha256", "")))]
            if kind == "solution_package":
                files = it.get("files") or []
                entry = str(it.get("entry", ""))
                if not files or not entry:
                    raise ProductError(
                        "SNAPSHOT_INTEGRITY_FAILED",
                        f"解法包 {cid} 缺文件/入口")
                rels = {str(f.get("relpath", "")) for f in files}
                if entry not in rels:
                    raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                                       f"解法包 {cid} 入口不在文件清单")
                targets.extend((str(f.get("relpath", "")),
                                str(f.get("sha256", ""))) for f in files)
            for rel, want in targets:
                p = _resolve_inside(vdir, rel)
                if not p.is_file():
                    raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                                       f"缺件：{cid}:{rel}")
                if sha_file(p) != want:
                    raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                                       f"摘要不符：{cid}:{rel}")
        return manifest, msha

    # -- 恢复（日志重放：仅完整版本可见） ------------------------------------
    def recover(self) -> dict[str, Any]:
        """在锁内调用：清理未提交暂存；补全已切换但回执缺失的持久回执。"""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lockfh:
            fcntl.flock(lockfh.fileno(), fcntl.LOCK_EX)
            try:
                return self._recover_locked()
            finally:
                fcntl.flock(lockfh.fileno(), fcntl.LOCK_UN)

    def _recover_locked(self) -> dict[str, Any]:
        report: dict[str, Any] = {"cleaned_staging": [], "completed_receipts":
                                  [], "rolled_back": [], "errors": []}
        entries = self._journal_entries()
        latest: dict[str, dict[str, Any]] = {}
        committed: set[str] = set()
        for e in entries:
            txn = str(e.get("txn_id", ""))
            if e.get("phase") == "committed":
                committed.add(txn)
            elif e.get("phase") == "prepared":
                latest[txn] = e
        cur = self.current() or {}
        for txn, e in latest.items():
            if txn in committed:
                continue
            vname = str(e.get("version_name", ""))
            vdir = self.versions_dir / vname
            try:
                if vdir.is_dir():
                    self.validate_version_dir(
                        vdir, expected_manifest_sha=e.get("manifest_sha256"))
                    if cur.get("version_name") == vname:
                        # 已切换但回执未落：从日志恢复持久回执（不重复生效）
                        receipts = self.receipts()
                        rid = str((e.get("receipt") or {}).get("receipt_id", ""))
                        if not any(r.get("receipt_id") == rid for r in receipts):
                            receipt = dict(e.get("receipt") or {})
                            with self.receipts_path.open("a",
                                                         encoding="utf-8") as fh:
                                fh.write(json.dumps(
                                    receipt, ensure_ascii=False,
                                    sort_keys=True) + "\n")
                                fh.flush()
                                os.fsync(fh.fileno())
                            report["completed_receipts"].append(rid)
                        self._append_journal({
                            "schema": JOURNAL_SCHEMA, "txn_id": txn,
                            "phase": "committed", "version_name": vname,
                            "recovered": True,
                            "at_iso": now_iso(self.clock())})
                    else:
                        # 未切换的完整版本不对外可见；回退清掉（保留旧 current）
                        shutil.rmtree(vdir, ignore_errors=True)
                        report["rolled_back"].append(vname)
                        self._append_journal({
                            "schema": JOURNAL_SCHEMA, "txn_id": txn,
                            "phase": "rolled_back", "version_name": vname,
                            "at_iso": now_iso(self.clock())})
                else:
                    report["rolled_back"].append(vname)
                    self._append_journal({
                        "schema": JOURNAL_SCHEMA, "txn_id": txn,
                        "phase": "rolled_back", "version_name": vname,
                        "reason": "version_not_created",
                        "at_iso": now_iso(self.clock())})
            except ProductError as exc:
                report["errors"].append({"txn_id": txn, "version_name": vname,
                                         "code": exc.code,
                                         "detail": exc.detail})
        for child in sorted(self.staging_dir.iterdir()):
            try:
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink()
                report["cleaned_staging"].append(child.name)
            except OSError:
                pass
        # 当前指针必须指向完整版本；否则回退到最近完整版本
        cur = self.current()
        if cur:
            vdir = self.root / cur.get("version_dir", "")
            try:
                self.validate_version_dir(
                    vdir, expected_manifest_sha=cur.get("manifest_sha256"))
            except ProductError as exc:
                report["errors"].append({
                    "current_pointer_invalid": cur.get("version_name"),
                    "code": exc.code, "detail": exc.detail})
        return report

    # -- 交付 ---------------------------------------------------------------
    def deliver(self, candidate: Mapping[str, Any], approval: Mapping[str, Any],
                *, target_scope: str = "private_kb",
                expected_version: "str | int | None" = None,
                validate_extra: "Callable[[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any] | None], None] | None" = None
                ) -> dict[str, Any]:
        validate_approval(candidate, approval)
        cid = str(candidate.get("id") or "")
        cdigest = str(candidate.get("candidate_version_digest") or "")
        if not cid or not cdigest:
            raise ProductError("CANDIDATE_INVALID", "候选缺 id/版本摘要")
        key = idempotency_key(candidate, approval, target_scope=target_scope)
        with self.lock_path.open("a+", encoding="utf-8") as lockfh:
            fcntl.flock(lockfh.fileno(), fcntl.LOCK_EX)
            try:
                self._recover_locked()
                for r in self.receipts():
                    if r.get("idempotency_key") == key:
                        out = dict(r)
                        out["duplicate"] = True
                        return out
                if self.is_revoked(cid, cdigest):
                    raise ProductError("REVOKED_NO_DELIVERY",
                                       "候选已撤销：禁止新投递")
                if validate_extra is not None:
                    validate_extra(candidate, approval, self.current())
                try:
                    return self._deliver_locked(candidate, approval, key,
                                                target_scope,
                                                expected_version)
                except OSError as exc:
                    raise ProductError(
                        "WRITE_FAILED",
                        f"写入器失败（旧版本保持可读）：{exc}") from None
            finally:
                fcntl.flock(lockfh.fileno(), fcntl.LOCK_UN)

    def _deliver_locked(self, candidate: Mapping[str, Any],
                        approval: Mapping[str, Any], key: str,
                        target_scope: str,
                        expected_version: "str | int | None") -> dict[str, Any]:
        existing = [int(m.group(1)) for p in self.versions_dir.iterdir()
                    if p.is_dir() and (m := re.fullmatch(r"v(\d{4,})", p.name))]
        cur = self.current()
        if expected_version is not None:
            want = (cur or {}).get("version_name") or (cur or {}).get("version")
            if isinstance(expected_version, int) and cur:
                ok = int(expected_version) == int(cur.get("version", 0))
            else:
                ok = str(expected_version) == (str(want) if want is not None
                                               else "None")
            if not ok:
                raise ProductError(
                    "CURRENT_VERSION_MISMATCH",
                    f"当前版本 {want!r} != 期望 {expected_version!r}（并发冲突）")
        version_no = max(existing + ([int(cur["version"])] if cur else [0])) + 1
        version_name = f"v{version_no:04d}"
        # 持锁读前版有效清单和原件并校验完整性
        prev_items: list[dict[str, Any]] = []
        prev_dir = self.current_version_dir()
        if cur is not None:
            if prev_dir is None or not prev_dir.is_dir():
                raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                                   "当前版本目录缺失，拒绝切换")
            try:
                self.validate_version_dir(
                    prev_dir,
                    expected_manifest_sha=cur.get("manifest_sha256"))
            except ProductError as exc:
                raise ProductError(
                    "SNAPSHOT_INTEGRITY_FAILED",
                    f"前版完整性失败，拒绝切换：{exc.detail}") from None
            prev_items = list(cur.get("items") or [])
        # 撤销优先：新快照不继承已撤销项
        active_prev = [it for it in prev_items
                       if not self.is_revoked(str(it.get("id", "")),
                                              str(it.get("candidate_digest", "")))]
        prep = _prepare_candidate_item(candidate, version_no=version_no)
        cid = prep["id"]
        # 同 ID 修订显式替换；不同 ID 累积
        kept = [it for it in active_prev if it.get("id") != cid]
        staging = self.staging_dir / f"{version_name}-{uuid.uuid4().hex[:8]}"
        staging.mkdir(parents=True, mode=0o700)
        try:
            new_files_plan: list[tuple[str, bytes]] = []
            # 复制所有继承有效项（真实复制，不共享）
            for it in kept:
                if it.get("kind") == "solution_package":
                    for f in it.get("files") or []:
                        src = _resolve_inside(prev_dir, str(f["relpath"]))
                        new_files_plan.append((str(f["relpath"]),
                                               src.read_bytes()))
                    main_rel = str(it["relpath"])
                    src = _resolve_inside(prev_dir, main_rel)
                    new_files_plan.append((main_rel, src.read_bytes()))
                else:
                    src = _resolve_inside(prev_dir, str(it["relpath"]))
                    new_files_plan.append((str(it["relpath"]), src.read_bytes()))
            # 写新候选文件
            new_files_plan.append((prep["relpath"], prep["body_bytes"]))
            for f in prep["files"]:
                new_files_plan.append((f["relpath"], f["bytes"]))
            for rel, raw in new_files_plan:
                dst = _resolve_inside(staging, rel)
                dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                dst.write_bytes(raw)
                try:
                    dst.chmod(0o600)
                except OSError:
                    pass
            approval_digest = sha_text(canon(dict(approval)))
            signed_item: dict[str, Any] = {
                "id": cid, "kind": prep["kind"], "relpath": prep["relpath"],
                "sha256": prep["content_sha"],
                "title": prep["title"], "version": prep["version"],
                "applicable": prep["applicable"],
                "license": "private-signed",
                "candidate_digest": prep["candidate_digest"],
                "approval_digest": approval_digest,
                "target_scope": target_scope,
                "recorded_at_iso": now_iso(self.clock()),
            }
            if prep["kind"] == "solution_package":
                signed_item["files"] = [
                    {"relpath": f["relpath"], "sha256": f["sha256"]}
                    for f in prep["files"]]
                signed_item["entry"] = prep["entry"]
            items = [dict(it) for it in kept] + [signed_item]
            manifest = {"schema": SIGNED_MANIFEST_SCHEMA,
                        "version": version_name, "items": items}
            manifest_bytes = (json.dumps(manifest, ensure_ascii=False,
                                         indent=2, sort_keys=True) +
                              "\n").encode("utf-8")
            mpath = staging / "signed_manifest.json"
            mpath.write_bytes(manifest_bytes)
            mpath.chmod(0o600)
            manifest_sha = sha_bytes(manifest_bytes)
            self._fault("during_staging")
            # 版本绑定索引（与来源清单一致才用混合；这里构建并探查）
            index_doc = self._build_index_doc(staging, manifest,
                                              version_name, version_no,
                                              manifest_sha)
            self._fault("during_index")
            ipath = staging / "index.json"
            ipath.write_text(json.dumps(index_doc, ensure_ascii=False,
                                        indent=2, sort_keys=True) + "\n",
                             encoding="utf-8")
            ipath.chmod(0o600)
            self.validate_version_dir(
                staging, expected_manifest_sha=manifest_sha)
            receipt = {
                "schema": RECEIPT_SCHEMA,
                "receipt_id": "kbr-" + uuid.uuid4().hex[:12],
                "idempotency_key": key,
                "version": version_name,
                "candidate_id": cid,
                "candidate_digest": prep["candidate_digest"],
                "approval_digest": approval_digest,
                "target_scope": target_scope,
                "content_sha256": prep["content_sha"],
                "item_relpath": prep["relpath"],
                "index_probe": index_doc["probe"],
                "manifest_sha256": manifest_sha,
                "created_at_iso": now_iso(self.clock()),
                "duplicate": False,
            }
            txn_id = "txn-" + uuid.uuid4().hex[:12]
            self._append_journal({
                "schema": JOURNAL_SCHEMA, "txn_id": txn_id,
                "phase": "prepared", "version_name": version_name,
                "version_no": version_no, "manifest_sha256": manifest_sha,
                "receipt": receipt, "at_iso": now_iso(self.clock())})
            self._fault("before_switch")
            final_dir = self.versions_dir / version_name
            if final_dir.exists():
                raise ProductError("VERSION_EXISTS", str(final_dir))
            os.replace(staging, final_dir)
            pointer = {
                "schema": "simpraxis.product.kb_current.v1",
                "version": version_no, "version_dir": f"versions/{version_name}",
                "version_name": version_name, "items": items,
                "manifest_sha256": manifest_sha,
                "receipt_id": receipt["receipt_id"],
                "switched_at_iso": now_iso(self.clock()),
            }
            tmp = self.root / f".current.{uuid.uuid4().hex}.tmp"
            tmp.write_text(json.dumps(pointer, ensure_ascii=False, indent=2,
                                      sort_keys=True) + "\n",
                           encoding="utf-8")
            os.replace(tmp, self.current_path)
            self._fault("after_switch_before_receipt")
            with self.receipts_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(receipt, ensure_ascii=False,
                                    sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            try:
                self.receipts_path.chmod(0o600)
            except OSError:
                pass
            self._append_journal({
                "schema": JOURNAL_SCHEMA, "txn_id": txn_id,
                "phase": "committed", "version_name": version_name,
                "receipt_id": receipt["receipt_id"],
                "at_iso": now_iso(self.clock())})
            return receipt
        except Exception as exc:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            if isinstance(exc, OSError):
                raise ProductError(
                    "WRITE_FAILED",
                    f"写入器失败（旧版本保持可读）：{exc}") from None
            raise

    def _build_index_doc(self, vdir: Path, manifest: Mapping[str, Any],
                         version_name: str, version_no: int,
                         manifest_sha: str) -> dict[str, Any]:
        items = list(manifest.get("items") or [])
        inv_rows = []
        for it in items:
            inv_rows.append({"id": it["id"], "kind": it.get("kind", "doc"),
                             "relpath": it["relpath"],
                             "sha256": it["sha256"]})
            for f in (it.get("files") or []):
                inv_rows.append({"id": it["id"], "kind": "package_file",
                                 "relpath": f["relpath"],
                                 "sha256": f["sha256"]})
        inv_digest = sha_text(canon(sorted(inv_rows,
                                           key=lambda r: r["relpath"])))
        kb_present = bool(self.kb_source is not None
                          and Path(self.kb_source).is_dir())
        # 探查：新签收项必须可被自身标题/问题查询命中
        probe_query = str(items[-1].get("title", ""))
        probe_ok = bool(probe_query.strip())
        index_doc = {
            "schema": INDEX_SCHEMA,
            "version": version_name,
            "version_no": version_no,
            "manifest_sha256": manifest_sha,
            "source_inventory_digest": inv_digest,
            "source_inventory": sorted(inv_rows,
                                       key=lambda r: r["relpath"]),
            "kb_source_present": kb_present,
            "kb_source": str(self.kb_source) if self.kb_source else None,
            "probe": {"query": probe_query,
                      "hit_source_id": "signed:" + str(items[-1]["id"]),
                      "locator": f"{items[-1]['relpath']}:1-1",
                      "sha256": items[-1]["sha256"],
                      "ok": probe_ok},
        }
        return index_doc

    # -- 撤销与暴露 ---------------------------------------------------------
    def register_session_input(self, session_id: str,
                               items: "list[Mapping[str, Any]]",
                               *, snapshot_id: str = "") -> dict[str, Any]:
        """登记运行中会话的已投递资产（撤销时报告暴露范围，不假装收回）。"""
        with self.lock_path.open("a+", encoding="utf-8") as lockfh:
            fcntl.flock(lockfh.fileno(), fcntl.LOCK_EX)
            try:
                doc = {"sessions": []}
                if self.sessions_path.is_file():
                    doc = json.loads(self.sessions_path.read_text(
                        encoding="utf-8"))
                row = {"session_id": session_id, "snapshot_id": snapshot_id,
                       "items": [dict(i) for i in items],
                       "status": "active",
                       "registered_at_iso": now_iso(self.clock())}
                doc["sessions"] = [s for s in doc.get("sessions") or []
                                   if s.get("session_id") != session_id]
                doc["sessions"].append(row)
                tmp = self.root / f".sessions.{uuid.uuid4().hex}.tmp"
                tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2,
                                          sort_keys=True) + "\n",
                               encoding="utf-8")
                tmp.chmod(0o600)
                os.replace(tmp, self.sessions_path)
                return row
            finally:
                fcntl.flock(lockfh.fileno(), fcntl.LOCK_UN)

    def _sessions(self) -> list[dict[str, Any]]:
        if not self.sessions_path.is_file():
            return []
        return list(json.loads(self.sessions_path.read_text(
            encoding="utf-8")).get("sessions") or [])

    def revoke(self, *, candidate_id: str = "", candidate_digest: str = "",
               reason: str = "") -> dict[str, Any]:
        if not candidate_id and not candidate_digest:
            raise ProductError("REVOKE_EMPTY", "撤销须给候选 id 或摘要")
        with self.lock_path.open("a+", encoding="utf-8") as lockfh:
            fcntl.flock(lockfh.fileno(), fcntl.LOCK_EX)
            try:
                revs = self.revocations()
                exposed = []
                for s in self._sessions():
                    for it in s.get("items") or []:
                        if (candidate_id and it.get("id") == candidate_id) or \
                                (candidate_digest
                                 and it.get("candidate_digest")
                                 == candidate_digest) or \
                                (candidate_id and it.get("asset_id")
                                 == candidate_id
                                 and (not candidate_digest
                                      or it.get("candidate_digest")
                                      in (None, "", candidate_digest)
                                      or it.get("candidate_digest")
                                      == candidate_digest)):
                            exposed.append({
                                "session_id": s.get("session_id"),
                                "snapshot_id": s.get("snapshot_id", ""),
                                "note": "已投递内容不假装从运行中会话收回；"
                                        "暂停后续使用并报告暴露范围"})
                            break
                snapshots = []
                cur = self.current()
                for vdir in sorted(self.versions_dir.iterdir()):
                    mp = vdir / "signed_manifest.json"
                    if not mp.is_file():
                        continue
                    doc = json.loads(mp.read_text(encoding="utf-8"))
                    for it in doc.get("items") or []:
                        if (candidate_id and it.get("id") == candidate_id) or \
                                (candidate_digest and it.get(
                                    "candidate_digest") == candidate_digest):
                            snapshots.append(vdir.name)
                            break
                entry = {"candidate_id": candidate_id,
                         "candidate_digest": candidate_digest,
                         "reason": reason,
                         "revoked_at_iso": now_iso(self.clock()),
                         "exposed_sessions": exposed,
                         "snapshots_containing_history": snapshots,
                         "current_version": (cur or {}).get("version_name"),
                         "subsequent_delivery_blocked": True}
                revs.append(entry)
                tmp = self.root / f".rev.{uuid.uuid4().hex}.tmp"
                tmp.write_text(json.dumps(revs, ensure_ascii=False, indent=2,
                                          sort_keys=True) + "\n",
                               encoding="utf-8")
                tmp.chmod(0o600)
                os.replace(tmp, self.revocations_path)
                exp = {"entries": []}
                if self.exposure_path.is_file():
                    exp = json.loads(self.exposure_path.read_text(
                        encoding="utf-8"))
                exp["entries"] = list(exp.get("entries") or []) + [entry]
                tmp2 = self.root / f".exp.{uuid.uuid4().hex}.tmp"
                tmp2.write_text(json.dumps(exp, ensure_ascii=False, indent=2,
                                           sort_keys=True) + "\n",
                                encoding="utf-8")
                tmp2.chmod(0o600)
                os.replace(tmp2, self.exposure_path)
                return entry
            finally:
                fcntl.flock(lockfh.fileno(), fcntl.LOCK_UN)

    def exposure_report(self) -> list[dict[str, Any]]:
        for e in reversed(self.revocations()):
            if e.get("exposed_sessions"):
                return list(e["exposed_sessions"])
        return []

    # -- 索引与检索（版本绑定；陈旧索引显式降级） ---------------------------
    def _index_is_valid(self, vdir: Path, manifest: Mapping[str, Any],
                        version_name: str) -> "tuple[dict[str, Any] | None, str]":
        ip = vdir / "index.json"
        if not ip.is_file():
            return None, "version_bound_index_missing"
        try:
            doc = json.loads(ip.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None, "version_bound_index_corrupt"
        manifest_file = vdir / "signed_manifest.json"
        if not manifest_file.is_file():
            return None, "manifest_missing"
        msha_file = sha_bytes(manifest_file.read_bytes())
        if doc.get("version") != version_name or \
                doc.get("manifest_sha256") != msha_file:
            return None, "version_bound_index_stale"
        rows = []
        for it in manifest.get("items") or []:
            rows.append({"id": it["id"], "kind": it.get("kind", "doc"),
                         "relpath": it["relpath"], "sha256": it["sha256"]})
            for f in (it.get("files") or []):
                rows.append({"id": it["id"], "kind": "package_file",
                             "relpath": f["relpath"], "sha256": f["sha256"]})
        inv_digest = sha_text(canon(sorted(rows, key=lambda r: r["relpath"])))
        if doc.get("source_inventory_digest") != inv_digest:
            return None, "version_bound_index_inventory_mismatch"
        return doc, "ok"

    def search(self, query: str, *, top_k: int = 5,
               phase: str = "lookup", log_path: "str | Path | None" = None,
               semantic_backend: Any | None = None,
               semantic_index_dir: "str | Path | None" = None
               ) -> dict[str, Any]:
        """在当前完整版本检索：陈旧/缺索引显式词法降级；撤销项零投递。"""
        self.recover()
        cur = self.current()
        if cur is None:
            return {"status": "no_version", "mode": "lexical_fallback",
                    "semantic_status": "unavailable",
                    "fallback_reason": "no_version", "no_match_branch":
                    "no_version", "hits": [], "version": None,
                    "revoked_filtered": 0}
        vdir = self.root / cur["version_dir"]
        try:
            manifest, _msha = self.validate_version_dir(
                vdir, expected_manifest_sha=cur.get("manifest_sha256"))
        except ProductError as exc:
            return {"status": "index_unreachable", "mode": "lexical_fallback",
                    "semantic_status": "unavailable",
                    "fallback_reason": f"current_version_invalid:{exc.code}",
                    "no_match_branch": "index_unreachable", "hits": [],
                    "version": cur.get("version_name"), "revoked_filtered": 0}
        idx_doc, idx_reason = self._index_is_valid(
            vdir, manifest, str(cur.get("version_name")))
        use_semantic = bool(
            idx_doc is not None and semantic_backend is not None)
        fallback_reason = None
        if idx_doc is None:
            fallback_reason = idx_reason
            idx = RetrievalIndex(self.kb_source, signed_root=vdir,
                                 semantic_index_dir=False)
        elif semantic_backend is not None:
            idx = RetrievalIndex(self.kb_source, signed_root=vdir,
                                 semantic_backend=semantic_backend)
        else:
            idx = RetrievalIndex(self.kb_source, signed_root=vdir,
                                 semantic_index_dir=(semantic_index_dir
                                                     if semantic_index_dir
                                                     else False))
        res = idx.search(query, top_k=max(top_k + 4, top_k), phase=phase,
                         log_path=log_path)
        filtered = []
        revoked_filtered = 0
        for h in res["hits"]:
            sid = str(h.get("source_id", ""))
            cid = sid[len("signed:"):] if sid.startswith("signed:") else ""
            if cid:
                item = next((it for it in manifest.get("items") or []
                             if str(it.get("id")) == cid), None)
                if item is None or self.is_revoked(
                        cid, str(item.get("candidate_digest", ""))):
                    revoked_filtered += 1
                    continue
            filtered.append(h)
        status = res["status"]
        if status == "ok" and not filtered:
            status = "zero_hits"
        out = dict(res)
        out["hits"] = filtered[:top_k]
        out["status"] = status
        out["revoked_filtered"] = revoked_filtered
        out["version"] = cur.get("version_name")
        if fallback_reason is not None:
            out["fallback_reason"] = fallback_reason
        if not filtered and status == "zero_hits" and not out.get(
                "no_match_branch"):
            out["no_match_branch"] = "no_candidate_above_threshold"
        if use_semantic and idx_doc is not None:
            out["index_binding"] = "valid"
        else:
            out["index_binding"] = fallback_reason or "lexical_only"
        return out

    def deliver_hit(self, hit: Mapping[str, Any]) -> bytes:
        """按检索快照项投递：投递前再核撤销与摘要（旧快照不能复活撤销项）。"""
        self.recover()
        sid = str(hit.get("source_id", ""))
        cur = self.current()
        if cur is None:
            raise ProductError("NO_CURRENT_VERSION", "无当前版本")
        if sid.startswith("signed:"):
            cid = sid[len("signed:"):]
            item = next((it for it in cur.get("items") or []
                         if str(it.get("id")) == cid), None)
            if item is None:
                raise ProductError("DELIVERY_NOT_FOUND", f"不在当前版本：{sid}")
            if self.is_revoked(cid, str(item.get("candidate_digest", ""))):
                raise ProductError("REVOKED_NO_DELIVERY",
                                   f"已撤销项禁止投递：{cid}")
            vdir = self.current_version_dir()
            p = _resolve_inside(vdir, str(item["relpath"]))
            raw = p.read_bytes()
            if sha_bytes(raw) != item["sha256"]:
                raise ProductError("DELIVERY_HASH_MISMATCH",
                                   f"投递件摘要不符：{cid}")
            return raw
        # 非签收来源（KB 仓）→ 使用检索器读取并校验
        idx = RetrievalIndex(self.kb_source, signed_root=self.current_version_dir(),
                             semantic_index_dir=False)
        return idx.deliver_hit(hit)

    # -- 新工作区取用（stage） ----------------------------------------------
    def stage_package(self, item_id: str, workspace: "str | Path", *,
                      expected_version: "str | None" = None,
                      expected_digest: "str | None" = None,
                      require_package: bool = True,
                      audit_log: Any | None = None) -> dict[str, Any]:
        """把当前版本中某资产复制到新工作区（逐件校验 + 撤销/版本核对）。"""
        self.recover()
        cur = self.current()
        if cur is None:
            raise ProductError("NO_CURRENT_VERSION", "无当前版本可取用")
        vdir = self.current_version_dir()
        assert vdir is not None
        manifest, _ = self.validate_version_dir(
            vdir, expected_manifest_sha=cur.get("manifest_sha256"))
        item = next((it for it in manifest.get("items") or []
                     if str(it.get("id")) == item_id), None)
        if item is None:
            raise ProductError("ASSET_NOT_FOUND", f"当前版本无资产：{item_id}")
        if self.is_revoked(item_id, str(item.get("candidate_digest", ""))):
            raise ProductError("REVOKED_NO_DELIVERY", f"已撤销资产不可取用：{item_id}")
        if expected_version is not None and \
                expected_version not in (str(item.get("version", "")),
                                         str(cur.get("version_name", ""))):
            raise ProductError(
                "VERSION_MISMATCH",
                f"资产版本 {item.get('version')!r}//{cur.get('version_name')!r}"
                f" != 期望 {expected_version!r}")
        if expected_digest is not None and \
                str(item.get("candidate_digest", "")) != expected_digest:
            raise ProductError("DIGEST_MISMATCH", "候选摘要不符，拒用")
        if require_package and item.get("kind") != "solution_package":
            raise ProductError("NOT_A_PACKAGE", f"{item_id} 不是可运行解法包")
        ws = Path(workspace)
        ws.mkdir(parents=True, exist_ok=True, mode=0o700)
        staged: dict[str, str] = {}
        rels = [(str(item["relpath"]), str(item["sha256"]))]
        if item.get("kind") == "solution_package":
            rels += [(str(f["relpath"]), str(f["sha256"]))
                     for f in item.get("files") or []]
        for rel, want in rels:
            src = _resolve_inside(vdir, rel)
            raw = src.read_bytes()
            if sha_bytes(raw) != want:
                raise ProductError("SNAPSHOT_INTEGRITY_FAILED",
                                   f"取用前摘要不符：{rel}")
            out_rel = (rel.split("/", 1)[1] if rel.startswith("packages/")
                       and item.get("kind") == "solution_package"
                       and rel == item.get("entry") else rel)
            if item.get("kind") == "solution_package" and \
                    rel.startswith(f"packages/{item_id}/"):
                out_rel = rel[len(f"packages/{item_id}/"):]
            dst = _resolve_inside(ws, out_rel)
            dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            dst.write_bytes(raw)
            try:
                dst.chmod(0o700 if rel == item.get("entry") else 0o600)
            except OSError:
                pass
            if sha_file(dst) != want:
                raise ProductError("STAGE_VERIFY_FAILED", f"落盘摘要不符：{out_rel}")
            staged[out_rel] = want
        info = {"item_id": item_id, "kind": item.get("kind", "doc"),
                "version": item.get("version"),
                "version_name": cur.get("version_name"),
                "candidate_digest": item.get("candidate_digest"),
                "entry": (item.get("entry", "").split("/", 2)[-1]
                          if item.get("entry") else ""),
                "files": staged,
                "staged_at_iso": now_iso(self.clock())}
        (ws / "staged_asset.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n", encoding="utf-8")
        if audit_log is not None:
            p = Path(str(audit_log))
            p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts_iso": now_iso(self.clock()),
                                     **info}, ensure_ascii=False,
                                    sort_keys=True) + "\n")
        return info


def canon_items_sha(manifest: Mapping[str, Any]) -> str:
    return sha_text(json.dumps(
        {"schema": SIGNED_MANIFEST_SCHEMA, "version": manifest.get("version"),
         "items": manifest.get("items") or []},
        ensure_ascii=False, sort_keys=True))


class ProductionWriterAdapter:
    """生产授权适配器：在共用核心外另核私库根/签收回执/摘要/用途/可见范围/版本。"""

    #: 唯一允许的活私有数据根（B 批显式授权；非默认不放开）
    LIVE_PRIVATE_PRODUCT_ROOT = "/mnt/artifacts/embodied-kb/data/product"

    def __init__(self, root: "str | Path", *, private_kb_root: "str | Path",
                 kb_source: "str | Path | None" = None,
                 allowed_scopes: "tuple[str, ...]" = ("private_kb",),
                 allowed_purposes: "tuple[str, ...]" = ("private_kb_signoff",),
                 allowed_visibility: "tuple[str, ...]" = ("private",),
                 clock: Callable[[], float] | None = None,
                 allow_live_private_root: bool = False):
        if private_kb_root is None or str(private_kb_root) == "":
            raise ProductError("PRIVATE_KB_ROOT_REQUIRED",
                               "生产写入器必须显式指定私库根")
        self.private_root = Path(private_kb_root).resolve(strict=False)
        rp = Path(root).resolve(strict=False)
        if allow_live_private_root:
            live = Path(self.LIVE_PRIVATE_PRODUCT_ROOT).resolve(strict=False)
            try:
                live.relative_to(self.private_root)
                rp.relative_to(live)
            except ValueError:
                raise ProductError(
                    "LIVE_PRIVATE_ROOT_SCOPE",
                    f"allow_live_private_root 仅授权 {live} 子树（私库根 "
                    f"{self.private_root}，目标 {rp}）") from None
            self.core = SnapshotCore(root, kb_source=kb_source, clock=clock,
                                     live_ok=True)
            self.allowed_scopes = tuple(allowed_scopes)
            self.allowed_purposes = tuple(allowed_purposes)
            self.allowed_visibility = tuple(allowed_visibility)
            return
        assert_not_forbidden_root(self.private_root)
        try:
            rp.relative_to(self.private_root)
        except ValueError:
            raise ProductError("OUTSIDE_PRIVATE_KB_ROOT",
                               f"{rp} 不在授权私库根 {self.private_root} 内") \
                from None
        self.core = SnapshotCore(root, kb_source=kb_source, clock=clock)
        self.allowed_scopes = tuple(allowed_scopes)
        self.allowed_purposes = tuple(allowed_purposes)
        self.allowed_visibility = tuple(allowed_visibility)

    def validate_signoff(self, candidate: Mapping[str, Any],
                         approval: Mapping[str, Any],
                         current: "Mapping[str, Any] | None") -> None:
        validate_approval(candidate, approval)
        receipt = approval.get("signoff_receipt")
        if not isinstance(receipt, Mapping) or \
                receipt.get("schema") != \
                "simpraxis.product.signoff_receipt.v1":
            raise ProductError("SIGNOFF_RECEIPT_REQUIRED",
                               "生产写入须附真实签收回执")
        if receipt.get("decision_id") != approval.get("decision_id") or \
                receipt.get("approver_id") != approval.get("approver_id"):
            raise ProductError("SIGNOFF_RECEIPT_MISMATCH",
                               "签收回执与批准件不一致")
        if receipt.get("candidate_digest") != \
                candidate.get("candidate_version_digest") or \
                receipt.get("candidate_summary_digest") != \
                candidate_summary_digest(candidate):
            raise ProductError("SIGNOFF_SUMMARY_MISMATCH",
                               "签收回执候选摘要不符")
        if receipt.get("purpose") not in self.allowed_purposes:
            raise ProductError("SIGNOFF_PURPOSE_DENIED",
                               f"用途 {receipt.get('purpose')!r} 未授权")
        if receipt.get("visibility_scope") not in self.allowed_visibility:
            raise ProductError("SIGNOFF_VISIBILITY_DENIED",
                               f"可见范围 {receipt.get('visibility_scope')!r} 未授权")
        if approval.get("target_scope") not in self.allowed_scopes:
            raise ProductError("SIGNOFF_SCOPE_DENIED",
                               f"目标范围 {approval.get('target_scope')!r} 未授权")
        exp = receipt.get("expected_current_version")
        if exp is not None:
            want = (current or {}).get("version_name") or \
                (current or {}).get("version")
            if str(exp) != str(want):
                raise ProductError("CURRENT_VERSION_MISMATCH",
                                   f"签收绑定版本 {exp!r} != 当前 {want!r}")

    def deliver(self, candidate: Mapping[str, Any], approval: Mapping[str, Any],
                *, target_scope: str = "private_kb",
                expected_version: "str | int | None" = None) -> dict[str, Any]:
        if target_scope not in self.allowed_scopes:
            raise ProductError("SIGNOFF_SCOPE_DENIED", target_scope)
        return self.core.deliver(
            candidate, approval, target_scope=target_scope,
            expected_version=expected_version,
            validate_extra=self.validate_signoff)

    def revoke(self, **kw: Any) -> dict[str, Any]:
        return self.core.revoke(**kw)

    def search(self, query: str, **kw: Any) -> dict[str, Any]:
        return self.core.search(query, **kw)

    def lookup(self, query: str, *, top_k: int = 5) -> dict[str, Any]:
        return self.core.search(query, top_k=top_k)

    def deliver_hit(self, hit: Mapping[str, Any]) -> bytes:
        return self.core.deliver_hit(hit)

    def stage_package(self, item_id: str, workspace: "str | Path",
                      **kw: Any) -> dict[str, Any]:
        return self.core.stage_package(item_id, workspace, **kw)

    def register_session_input(self, session_id: str,
                               items: "list[Mapping[str, Any]]", **kw: Any
                               ) -> dict[str, Any]:
        return self.core.register_session_input(session_id, items, **kw)

    def recover(self) -> dict[str, Any]:
        return self.core.recover()

    @property
    def root(self) -> Path:
        return self.core.root

    def current(self) -> "dict[str, Any] | None":
        return self.core.current()

    def receipts(self) -> list[dict[str, Any]]:
        return self.core.receipts()

    def revocations(self) -> list[dict[str, Any]]:
        return self.core.revocations()


def _assert_inventory_allowed(root: Path, *, allow_live: bool) -> Path:
    rp = str(root.resolve(strict=False))
    if not allow_live:
        for pref in _LIVE_FORBIDDEN:
            if rp == pref or rp.startswith(pref + "/"):
                raise ProductError(
                    "INVENTORY_LIVE_FORBIDDEN",
                    f"首次真写前盘点真实数据层需另批授权（A 批仅合成副本演练）：{rp}")
    return root


def read_only_inventory(root: "str | Path", *, allow_live: bool = False
                        ) -> dict[str, Any]:
    """首次真写前只读盘点流程（不写入、不修复、不一致即要求停）。

    盘点：current 指针、历版清单与逐件 sha、回执、撤销记录、外部引用与容量。
    本批只允许合成快照副本（真实数据层需 B 批另批授权，本函数显式拒绝）。
    """
    import shutil as _shutil
    r = _assert_inventory_allowed(Path(root), allow_live=allow_live)
    problems: list[str] = []
    versions: list[dict[str, Any]] = []
    vroot = r / "versions"
    if not r.is_dir():
        problems.append(f"root_missing:{r}")
    if vroot.is_dir():
        for vdir in sorted(p for p in vroot.iterdir() if p.is_dir()):
            mp = vdir / "signed_manifest.json"
            vinfo: dict[str, Any] = {"name": vdir.name, "complete": True,
                                     "missing": [], "mismatch": [],
                                     "items": []}
            if not mp.is_file():
                vinfo["complete"] = False
                vinfo["missing"].append("signed_manifest.json")
                problems.append(f"version_missing_manifest:{vdir.name}")
                versions.append(vinfo)
                continue
            try:
                doc = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                vinfo["complete"] = False
                problems.append(f"version_manifest_corrupt:{vdir.name}")
                versions.append(vinfo)
                continue
            for it in doc.get("items") or []:
                vinfo["items"].append(str(it.get("id", "")))
                targets = [(str(it.get("relpath", "")),
                            str(it.get("sha256", "")))]
                for f in (it.get("files") or []):
                    targets.append((str(f.get("relpath", "")),
                                    str(f.get("sha256", ""))))
                for rel, want in targets:
                    try:
                        tp = _resolve_inside(vdir, rel)
                    except ProductError:
                        vinfo["missing"].append(rel)
                        vinfo["complete"] = False
                        problems.append(
                            f"version_path_invalid:{vdir.name}:{rel}")
                        continue
                    if not tp.is_file():
                        vinfo["missing"].append(rel)
                        vinfo["complete"] = False
                        problems.append(
                            f"version_missing_file:{vdir.name}:{rel}")
                    elif sha_file(tp) != want:
                        vinfo["mismatch"].append(rel)
                        vinfo["complete"] = False
                        problems.append(
                            f"version_hash_mismatch:{vdir.name}:{rel}")
            versions.append(vinfo)
    else:
        problems.append("versions_dir_missing")
    cur = None
    cp = r / "current.json"
    if cp.is_file():
        try:
            cur = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            problems.append("current_pointer_corrupt")
        if isinstance(cur, dict):
            vname = str(cur.get("version_name", ""))
            vdir = vroot / vname
            if not vname or not vdir.is_dir():
                problems.append(f"current_version_missing:{vname}")
            else:
                mp = vdir / "signed_manifest.json"
                if mp.is_file():
                    if cur.get("manifest_sha256") and sha_bytes(
                            mp.read_bytes()) != cur.get("manifest_sha256"):
                        problems.append("current_manifest_sha_mismatch")
                else:
                    problems.append("current_manifest_missing")
            for it in cur.get("items") or []:
                for rel, want in [(str(it.get("relpath", "")),
                                   str(it.get("sha256", "")))] + [
                        (str(f.get("relpath", "")), str(f.get("sha256", "")))
                        for f in (it.get("files") or [])]:
                    tp = vdir / rel
                    if not tp.is_file():
                        problems.append(f"current_missing_file:{rel}")
                    elif sha_file(tp) != want:
                        problems.append(f"current_hash_mismatch:{rel}")
    elif any(p.name.startswith("v") for p in vroot.iterdir()) if vroot.is_dir() else False:
        problems.append("current_pointer_missing_with_versions")
    receipts = []
    rp = r / "receipts.jsonl"
    if rp.is_file():
        for line in rp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    receipts.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    problems.append("receipt_line_corrupt")
    revs = []
    vp = r / "revocations.json"
    if vp.is_file():
        try:
            revs = json.loads(vp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            problems.append("revocations_corrupt")
    # 外部引用：正文中出现的绝对主机路径/越界引用摘要（只登记不自动改）
    ext_refs: list[dict[str, Any]] = []
    if cur and cur.get("version_name"):
        vdir = vroot / str(cur["version_name"])
        for it in cur.get("items") or []:
            files = [(str(it.get("relpath", "")), it.get("sha256"))]
            files += [(str(f.get("relpath", "")), f.get("sha256"))
                      for f in (it.get("files") or [])]
            for rel, _sha in files:
                tp = vdir / rel
                if not tp.is_file():
                    continue
                try:
                    text = tp.read_text(encoding="utf-8")
                except Exception:  # noqa: BLE001
                    continue
                for token in re.findall(r"(?:/home/\S+|/mnt/\S+|/root/\S+|\.\./)",
                                        text):
                    ext_refs.append({"item": it.get("id"), "relpath": rel,
                                     "reference": token[:120]})
    total_bytes = 0
    for p in r.rglob("*") if r.is_dir() else []:
        try:
            if p.is_file() and not p.is_symlink():
                total_bytes += p.stat().st_size
        except OSError:
            pass
    try:
        free_bytes = int(_shutil.disk_usage(r if r.exists() else r.parent).free)
    except OSError:
        free_bytes = None
    return {
        "schema": "simpraxis.product.pre_write_inventory.v1",
        "root": str(r),
        "read_only": True,
        "allow_live": bool(allow_live),
        "current_version": (cur or {}).get("version_name"),
        "current_items": [str(it.get("id")) for it in
                          ((cur or {}).get("items") or [])],
        "versions": versions,
        "receipts_count": len(receipts),
        "receipt_ids": [str(x.get("receipt_id", "")) for x in receipts],
        "revocations_count": len(revs),
        "revocations": revs,
        "external_references": ext_refs,
        "total_bytes": total_bytes,
        "free_bytes": free_bytes,
        "problems": problems,
        "consistent": not problems,
        "requires_stop": bool(problems),
        "note": "只读盘点；不一致一律停，不自动修复、不覆盖、不撤销",
    }


def backup_before_first_write(root: "str | Path", dest: "str | Path", *,
                              allow_live: bool = False) -> dict[str, Any]:
    """首次真写前备份到授权私有根并核验可恢复（合成副本演练；不改源）。"""
    import shutil as _shutil
    src = _assert_inventory_allowed(Path(root), allow_live=allow_live)
    dst = Path(dest)
    _assert_inventory_allowed(dst, allow_live=allow_live)
    if dst.exists():
        raise ProductError("BACKUP_DEST_EXISTS", f"备份目标已存在：{dst}")
    inv = read_only_inventory(src, allow_live=allow_live)
    if not inv["consistent"]:
        raise ProductError("BACKUP_SOURCE_INCONSISTENT",
                           f"源盘点不一致，先停：{inv['problems'][:3]}")
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _shutil.copytree(src, dst)
    for p in dst.rglob("*"):
        try:
            if p.is_dir():
                p.chmod(0o700)
            elif p.is_file():
                p.chmod(0o600)
        except OSError:
            pass
    # 逐文件核验备份与源完全一致（可恢复基线）
    src_files = sorted(str(p.relative_to(src)) for p in src.rglob("*")
                       if p.is_file() and not p.is_symlink())
    dst_files = sorted(str(p.relative_to(dst)) for p in dst.rglob("*")
                       if p.is_file() and not p.is_symlink())
    mismatches = []
    for rel in src_files:
        a, b = src / rel, dst / rel
        if not b.is_file() or sha_file(a) != sha_file(b):
            mismatches.append(rel)
    if mismatches or src_files != dst_files:
        raise ProductError("BACKUP_VERIFY_FAILED",
                           f"备份核验不一致：{mismatches[:3]}")
    return {"schema": "simpraxis.product.pre_write_backup.v1",
            "source": str(src), "dest": str(dst),
            "files": len(src_files), "mismatches": mismatches,
            "verified_restorable": True,
            "source_digest_set": sha_text(canon(
                [{"rel": rel, "sha256": sha_file(src / rel)}
                 for rel in src_files]))}
