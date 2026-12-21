"""最低限度检索（T3.2/AC10 + T6.1/AC16 离线部）。

- 来源逐件对账：内容仓 ``knowledge/**/*.md``、合法 ``solutions/*/manifest.yaml``
  （经 ``orchestrator.solutions.resolver.load_manifest`` 只读校验）、
  ``skills/manifest.yaml`` 登记技能、以及沙盒中本次签收资产（可选 signed_root）。
  每件记 **来源/哈希/版本/适用条件/许可**。
- 检索：名称/工具链/版本/报错精确定位 + 词法 BM25（含查询概念扩展）；
  语义后端以可注入协议存在；不可用时**明示**降级为 ``lexical_fallback``；
  库不可达（``index_unreachable``）与零命中（``zero_hits``）分开。
- 正文可定位：结果带 ``locator=relpath:start-end`` 与真实哈希。
- 记录五要素（匹配理由、投递件摘要、无匹配分支、真实哈希、去向）落调用方
  指定的 JSONL；只读内容仓，绝不写 KB。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product.errors import ProductError
from orchestrator.product.semantic_index import (
    DEFAULT_INDEX_DIR as SEMANTIC_DEFAULT_INDEX_DIR,
    R4_DENSE_TOP, R4_LEXICAL_TOP, RRF_K,
    make_backend as make_semantic_backend, rrf_fuse_r4)

QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "对照": ("对照", "核对", "对比", "比对", "比较", "核验", "校验"),
    "独立": ("独立", "单独", "自主"),
    "上限": ("上限", "极限", "门槛", "阈值", "边界", "锚"),
    "实际": ("实际", "实测", "真实", "复现"),
    "执行": ("执行", "运行", "复跑", "实操", "实施"),
    "上限和实际": ("上限", "门槛", "实测", "执行"),
    "迟到": ("迟到", "延迟", "晚到"),
    "制动": ("制动", "刹车", "停车", "减速"),
    "扭矩": ("扭矩", "力矩", "torque"),
    "防作弊": ("防作弊", "作弊", "篡改", "tamper", "cheat"),
    "流体": ("流体", "SPH", "MPM", "fluid"),
    "触觉": ("触觉", "tactile", "剪切力"),
    "软体": ("软体", "柔性", "cloth", "MPM", "FEM"),
    "渲染": ("渲染", "render", "EEVEE", "光照"),
}
_ASCII_RE = re.compile(r"[A-Za-z][A-Za-z0-9_./-]{1,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


class SemanticUnavailable(RuntimeError):
    """语义后端不可用（缺索引/不可达/未配置）→ 必须显式降级。"""


SemanticBackend = Callable[[str, list["SourceEntry"], int], list[tuple[str, float]]]


@dataclass
class SourceEntry:
    source_id: str
    kind: str                  # knowledge | solution | skill | signed_asset
    abs_path: str
    relpath: str
    sha256: str
    title: str
    version: str
    applicable: str
    license: str
    text: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id, "kind": self.kind,
            "relpath": self.relpath, "sha256": self.sha256,
            "title": self.title, "version": self.version,
            "applicable": self.applicable, "license": self.license,
        }


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _license_of(kb_root: Path) -> str:
    lic = kb_root / "LICENSE"
    if lic.is_file():
        head = lic.read_text(encoding="utf-8", errors="ignore")[:400]
        if "Apache License" in head:
            return "Apache-2.0"
        if "MIT" in head:
            return "MIT"
    return "UNKNOWN"


def _first_heading(text: str, fallback: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            return s.lstrip("#").strip() or fallback
    return fallback


def enumerate_sources(kb_root: "str | Path", *,
                      signed_root: "str | Path | None" = None
                      ) -> list[SourceEntry]:
    """枚举并逐件对账（只读）；不打开任何数据库。"""
    kb = Path(kb_root)
    if not kb.is_dir():
        raise ProductError("KB_UNREACHABLE", f"KB 根不可达：{kb}")
    lic = _license_of(kb)
    out: list[SourceEntry] = []
    # 1) knowledge/**/*.md
    kroot = kb / "knowledge"
    if kroot.is_dir():
        for p in sorted(kroot.rglob("*.md")):
            if not p.is_file() or p.is_symlink():
                continue
            raw = p.read_bytes()
            text = raw.decode("utf-8", errors="replace")
            rel = str(p.relative_to(kb))
            out.append(SourceEntry(
                source_id="knowledge:" + rel, kind="knowledge",
                abs_path=str(p), relpath=rel, sha256=_sha_bytes(raw),
                title=_first_heading(text, p.stem),
                version=f"sha256:{_sha_bytes(raw)[:12]}",
                applicable="knowledge 通用/项目经验（目录协议见 knowledge/00-index.md）",
                license=lic, text=text, extra={"lines": text.count("\n") + 1}))
    # 2) solutions/*/*/manifest.yaml（复用既有 resolver 合法校验）
    sroot = kb / "solutions"
    if sroot.is_dir():
        try:
            from orchestrator.solutions.resolver import load_manifest
        except Exception:  # noqa: BLE001
            load_manifest = None  # type: ignore[assignment]
        for mf in sorted(sroot.rglob("manifest.yaml")):
            if not mf.is_file() or mf.is_symlink():
                continue
            sdir = mf.parent
            manifest_obj = None
            if load_manifest is not None:
                try:
                    manifest_obj = load_manifest(sdir)
                except Exception:  # noqa: BLE001
                    manifest_obj = None
            raw = mf.read_bytes()
            mtext = raw.decode("utf-8", errors="replace")
            readme_p = sdir / "README.md"
            rtext = readme_p.read_text(encoding="utf-8", errors="replace") \
                if readme_p.is_file() and not readme_p.is_symlink() else ""
            title = (getattr(manifest_obj, "title", "") or mf.parent.name)
            sim_slug = getattr(manifest_obj, "sim_slug", "") or ""
            sim_min = getattr(manifest_obj, "sim_min_version", "") or ""
            sid = getattr(manifest_obj, "solution_id", "") or \
                str(sdir.relative_to(sroot))
            files = []
            if manifest_obj is not None:
                files = [{"relpath": f.relpath, "sha256": f.sha256}
                         for f in manifest_obj.files]
            rel = str(mf.relative_to(kb))
            out.append(SourceEntry(
                source_id="solution:" + str(sid), kind="solution",
                abs_path=str(mf), relpath=rel, sha256=_sha_bytes(raw),
                title=str(title),
                version=(f"{sim_slug} >= {sim_min}" if sim_slug
                         else f"sha256:{_sha_bytes(raw)[:12]}"),
                applicable=(f"sim_engine={sim_slug or '-'}; "
                            f"manifest_valid={manifest_obj is not None}"),
                license=lic,
                text=mtext + "\n" + rtext,
                extra={"solution_dir": str(sdir), "files": files,
                       "manifest_valid": manifest_obj is not None}))
    # 3) skills/manifest.yaml
    smf = kb / "skills" / "manifest.yaml"
    if smf.is_file() and not smf.is_symlink():
        try:
            import yaml
        except Exception as exc:  # noqa: BLE001
            raise ProductError(
                "DEPENDENCY_MISSING",
                "knowledge 层缺少依赖 PyYAML==6.0.3（解析 skills/manifest.yaml 需要）："
                f"{type(exc).__name__}: {exc}") from None
        try:
            doc = yaml.safe_load(smf.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001
            doc = {}
        raw = smf.read_bytes()
        base_sha = _sha_bytes(raw)
        for i, sk in enumerate(doc.get("skills") or []):
            if not isinstance(sk, dict):
                continue
            relpath = str(sk.get("relpath", ""))
            p = kb / relpath if relpath else None
            actual = _sha_bytes(p.read_bytes()) if p and p.is_file() else ""
            entry_sha = str(sk.get("sha256", ""))
            text = (p.read_text(encoding="utf-8", errors="replace")
                    if p and p.is_file() else "")
            out.append(SourceEntry(
                source_id="skill:" + str(sk.get("name", f"skill_{i}")),
                kind="skill", abs_path=str(smf),
                relpath=f"skills/manifest.yaml#{sk.get('name', i)}",
                sha256=base_sha,
                title=str(sk.get("name", f"skill_{i}")),
                version=f"requires={json.dumps(sk.get('requires') or {}, sort_keys=True)}",
                applicable=f"entry={sk.get('entry')}",
                license=lic, text=text + "\n" + relpath,
                extra={"declared_sha256": entry_sha,
                       "actual_sha256": actual,
                       "hash_ok": bool(entry_sha and actual == entry_sha)}))
    # 4) 本次签收资产（沙盒副本中的已签收 manifest）
    if signed_root is not None:
        sr = Path(signed_root)
        sm = sr / "signed_manifest.json"
        if sm.is_file():
            doc = json.loads(sm.read_text(encoding="utf-8"))
            for item in doc.get("items") or []:
                rel = str(item.get("relpath", ""))
                p = sr / rel
                if not p.is_file() or p.is_symlink():
                    continue
                raw = p.read_bytes()
                sha = _sha_bytes(raw)
                expected = str(item.get("sha256", ""))
                out.append(SourceEntry(
                    source_id="signed:" + str(item.get("id", rel)),
                    kind="signed_asset", abs_path=str(p), relpath=rel,
                    sha256=sha, title=str(item.get("title", rel)),
                    version=str(item.get("version", f"sha256:{sha[:12]}")),
                    applicable=str(item.get("applicable", "")),
                    license=str(item.get("license", "private-signed")),
                    text=raw.decode("utf-8", errors="replace"),
                    extra={"declared_sha256": expected,
                           "hash_ok": bool(expected and expected == sha)}))
    return out


#: 短语级概念扩展（命中后用整组语义词，并抑制短语内部单词的通用扩展）
_PHRASE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "独立上限": ("独立", "复现", "核对", "实测", "外部", "边界", "校验"),
    "实际执行力": ("实测", "执行", "实施", "复跑", "真实", "复现",
                   "playbook"),
}


def _query_terms(query: str) -> "list[tuple[str, float]]":
    """查询 → [(词项, 权重)]：短语/单词概念扩展 + ASCII/CJK。"""
    terms: dict[str, float] = {}
    low_q = query.lower()
    covered: list[tuple[int, int]] = []
    for phrase, expansion in _PHRASE_SYNONYMS.items():
        idx = low_q.find(phrase.lower())
        if idx >= 0:
            covered.append((idx, idx + len(phrase)))
            for t in expansion:
                terms[t.lower()] = max(terms.get(t.lower(), 0.0), 1.4)

    def _is_covered(kw: str) -> bool:
        i = low_q.find(kw.lower())
        while i >= 0:
            if not any(a <= i and i + len(kw) <= b for a, b in covered):
                return False
            i = low_q.find(kw.lower(), i + 1)
        return True

    for kw, expansion in QUERY_SYNONYMS.items():
        if kw.lower() in low_q and not (covered and _is_covered(kw)):
            for t in expansion:
                terms[t] = max(terms.get(t, 0.0), 1.0)
    for w in _ASCII_RE.findall(query):
        terms[w.lower()] = max(terms.get(w.lower(), 0.0), 1.5)
    for seg in _CJK_RE.findall(query):
        if len(seg) <= 4:
            terms[seg] = max(terms.get(seg, 0.0), 0.6)
        for i in range(len(seg) - 1):
            bg = seg[i:i + 2]
            terms[bg] = max(terms.get(bg, 0.0), 0.35)
    for tok in re.split(r"\s+", query.strip()):
        if tok and len(tok) >= 2:
            terms[tok] = max(terms.get(tok, 0.0), 0.8)
    return sorted(terms.items())


def _line_locator(text: str, term: str) -> tuple[int, int, str]:
    lines = text.splitlines()
    low_term = term.lower()
    best = (1, min(1, len(lines)))
    if low_term:
        for i, line in enumerate(lines, 1):
            if low_term in line.lower():
                best = (i, i)
                break
    else:
        best = (1, min(5, len(lines)))
    a, b = best
    snippet = "\n".join(lines[a - 1:b])[:240]
    return a, b, snippet


class RetrievalIndex:
    def __init__(self, kb_root: "str | Path", *, signed_root=None,
                 semantic_backend: "SemanticBackend | None" = None,
                 semantic_index_dir: "str | Path | None" = None,
                 semantic_embedder: "Callable[[list[str]], Any] | None" = None):
        self.kb_root = Path(kb_root)
        self.signed_root = Path(signed_root) if signed_root else None
        self.semantic_index_dir: "Path | None" = None
        if semantic_backend is not None:
            self.semantic_backend = semantic_backend
        elif semantic_index_dir is False:
            self.semantic_backend = None
        else:
            idx_dir = Path(semantic_index_dir) if semantic_index_dir \
                else SEMANTIC_DEFAULT_INDEX_DIR
            self.semantic_index_dir = idx_dir
            self.semantic_backend = make_semantic_backend(
                index_dir=idx_dir, embedder=semantic_embedder)
        self.sources: list[SourceEntry] = []
        self.unreachable_reason: str = ""
        try:
            self.sources = enumerate_sources(self.kb_root,
                                             signed_root=self.signed_root)
        except Exception as exc:  # noqa: BLE001
            self.unreachable_reason = f"{type(exc).__name__}: {exc}"
        if not self.sources and not self.unreachable_reason:
            self.unreachable_reason = "no sources enumerated"

    def source_inventory(self) -> dict[str, Any]:
        return {
            "schema": "simpraxis.product.source_inventory.v1",
            "kb_root": str(self.kb_root),
            "signed_root": str(self.signed_root) if self.signed_root else None,
            "count": len(self.sources),
            "by_kind": {k: sum(1 for s in self.sources if s.kind == k)
                        for k in ("knowledge", "solution", "skill",
                                  "signed_asset")},
            "items": [s.to_dict() for s in self.sources],
        }

    def _bm25(self, query: str) -> list[tuple[SourceEntry, float, str]]:
        terms = _query_terms(query)
        docs = [(s, (s.text + "\n" + s.title + "\n" + s.relpath).lower())
                for s in self.sources]
        n = len(docs)
        if n == 0 or not terms:
            return []
        avgdl = max(1.0, sum(len(d) for _, d in docs) / n)
        df = {}
        for term, _w in terms:
            df[term] = sum(1 for _s, d in docs if term.lower() in d)
        scored = []
        for src, doc in docs:
            score = 0.0
            reasons = []
            dl = len(doc)
            title_l = src.title.lower()
            for term, w in terms:
                tf = doc.count(term.lower())
                if not tf:
                    continue
                idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                score += w * idf * (tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * dl / avgdl))
                if term.lower() in title_l:
                    score += w * idf * 2.5
                if len(reasons) < 4:
                    reasons.append(term)
            # 精确面：relpath / title / version / error 原文
            rel_l = src.relpath.lower()
            title_l = src.title.lower()
            for tok in _ASCII_RE.findall(query):
                tl = tok.lower()
                if tl and (tl in rel_l or tl in title_l or tl in src.version.lower()):
                    score += 2.0
                    reasons.append(f"exact:{tok}")
            if query.strip().lower() in title_l:
                score += 3.0
                reasons.append("title_exact")
            if score > 0:
                scored.append((src, score, ",".join(dict.fromkeys(reasons))))
        scored.sort(key=lambda x: (-x[1], x[0].source_id))
        return scored

    def search(self, query: str, *, top_k: int = 10,
               phase: str = "startup",
               log_path: "str | Path | None" = None,
               destination: str = "task_evidence",
               now_iso: "str | None" = None) -> dict[str, Any]:
        if not isinstance(query, str) or not query.strip():
            raise ProductError("EMPTY_QUERY", "检索查询为空")
        ts = now_iso or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        semantic_status = "not_configured"
        mode = "lexical_fallback"
        fallback_reason = "semantic backend not configured"
        if self.unreachable_reason:
            res = {
                "status": "index_unreachable", "query": query,
                "phase": phase, "mode": mode,
                "semantic_status": semantic_status,
                "fallback_reason": self.unreachable_reason,
                "no_match_branch": "index_unreachable",
                "hits": [],
            }
            self._log(log_path, res, destination, ts)
            return res
        if self.semantic_backend is not None:
            try:
                sim = self.semantic_backend(
                    query, self.sources, max(R4_DENSE_TOP, top_k))
                by_id = {s.source_id: s for s in self.sources}
                ordered_dense: list[tuple[str, float]] = []
                seen_dense: set[str] = set()
                for sid, score in sim:
                    sid_s = str(sid)
                    if sid_s in by_id and sid_s not in seen_dense:
                        ordered_dense.append((sid_s, float(score)))
                        seen_dense.add(sid_s)
                ordered_dense.sort(key=lambda it: (-it[1], it[0]))
                dense_ids = [sid for sid, _sc in
                             ordered_dense[:R4_DENSE_TOP]]
                lex_ranked = self._bm25(query)
                lexical_ids = [src.source_id for src, _sc, _r
                               in lex_ranked[:R4_LEXICAL_TOP]]
                fused = rrf_fuse_r4(dense_ids, lexical_ids)
                qfirst = query.strip()[:16]
                literal = [t.lower() for t in _ASCII_RE.findall(query)]
                for m in _CJK_RE.findall(query):
                    for i in range(len(m) - 1):
                        literal.append(m[i:i + 2])
                hits = []
                for fscore, sid in fused[:top_k]:
                    src = by_id.get(sid)
                    if src is None:
                        continue
                    text_l = src.text.lower()
                    chosen = next((t for t in literal
                                   if len(t) >= 2 and t in text_l), None)
                    a, b, snip = _line_locator(src.text,
                                               chosen or qfirst)
                    dr = (dense_ids.index(sid) + 1
                          if sid in dense_ids else None)
                    lr = (lexical_ids.index(sid) + 1
                          if sid in lexical_ids else None)
                    hits.append({
                        "source_id": src.source_id, "kind": src.kind,
                        "relpath": src.relpath, "sha256": src.sha256,
                        "title": src.title, "version": src.version,
                        "applicable": src.applicable, "license": src.license,
                        "score": round(float(fscore), 6),
                        "match_reason": "r4_rrf",
                        "dense_rank": dr, "lexical_rank": lr,
                        "locator": f"{src.relpath}:{a}-{b}",
                        "snippet": snip,
                    })
                res = {
                    "status": "ok" if hits else "zero_hits",
                    "query": query, "phase": phase,
                    "mode": "semantic_hybrid_r4",
                    "semantic_status": "ok", "fallback_reason": None,
                    "fusion": {"method": "r4_rrf", "dense_top": R4_DENSE_TOP,
                               "lexical_top": R4_LEXICAL_TOP,
                               "rrf_k": RRF_K,
                               "dense_ids": dense_ids,
                               "lexical_ids": lexical_ids},
                    "no_match_branch": None if hits else "no_candidate_above_threshold",
                    "hits": hits,
                }
                self._log(log_path, res, destination, ts)
                return res
            except SemanticUnavailable as exc:
                semantic_status = "unavailable"
                mode = "lexical_fallback"
                fallback_reason = str(exc) or "semantic backend unavailable"
            except Exception as exc:  # noqa: BLE001
                semantic_status = "unavailable"
                mode = "lexical_fallback"
                fallback_reason = f"{type(exc).__name__}: {exc}"
        else:
            semantic_status = "unavailable"
            fallback_reason = "semantic backend unavailable (offline sandbox)"
        ranked = self._bm25(query)
        hits = []
        qfirst = query.strip()[:16]
        literal = [t.lower() for t in _ASCII_RE.findall(query)]
        for m in _CJK_RE.findall(query):
            for i in range(len(m) - 1):
                literal.append(m[i:i + 2])
        for src, score, reason in ranked[:top_k]:
            text_l = src.text.lower()
            chosen = next((t for t in literal
                           if len(t) >= 2 and t in text_l), None)
            if chosen is None:
                chosen = reason.split(",")[0].replace("exact:", "") \
                    if reason else qfirst
            a, b, snip = _line_locator(src.text, chosen or qfirst)
            hits.append({
                "source_id": src.source_id, "kind": src.kind,
                "relpath": src.relpath, "sha256": src.sha256,
                "title": src.title, "version": src.version,
                "applicable": src.applicable, "license": src.license,
                "score": round(float(score), 6),
                "match_reason": reason,
                "locator": f"{src.relpath}:{a}-{b}",
                "snippet": snip,
            })
        status = "ok" if hits else "zero_hits"
        res = {
            "status": status, "query": query, "phase": phase, "mode": mode,
            "semantic_status": semantic_status,
            "fallback_reason": fallback_reason,
            "no_match_branch": None if hits else "no_candidate_above_threshold",
            "hits": hits,
        }
        self._log(log_path, res, destination, ts)
        return res

    @staticmethod
    def _log(log_path: "str | Path | None", res: Mapping[str, Any],
             destination: str, ts: str) -> None:
        if log_path is None:
            return
        p = Path(log_path)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        rec = {
            "ts_iso": ts,
            "query": res["query"],
            "phase": res["phase"],
            "status": res["status"],
            "mode": res["mode"],
            "semantic_status": res["semantic_status"],
            "fallback_reason": res["fallback_reason"],
            "no_match_branch": res["no_match_branch"],
            "destination": destination,
            "hits": [{"source_id": h["source_id"], "relpath": h["relpath"],
                      "sha256": h["sha256"], "match_reason": h["match_reason"],
                      "score": h["score"]} for h in res["hits"]],
            "delivered_digests": sorted({h["sha256"] for h in res["hits"]}),
        }
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        try:
            p.chmod(0o600)
        except OSError:
            pass

    def deliver_hit(self, hit: Mapping[str, Any]) -> bytes:
        """按需只读投递：读取命中来源正文（校验哈希一致，不写 KB）。"""
        for s in self.sources:
            if s.source_id == hit.get("source_id"):
                raw = Path(s.abs_path).read_bytes() if s.kind != "skill" \
                    else s.text.encode("utf-8")
                if hit.get("sha256") and s.kind not in ("skill",) and \
                        _sha_bytes(raw) != hit["sha256"]:
                    raise ProductError("DELIVERY_HASH_MISMATCH",
                                       f"投递件摘要不符：{s.relpath}")
                return raw
        raise ProductError("DELIVERY_NOT_FOUND",
                           f"来源不在索引：{hit.get('source_id')}")
