"""V5 产品语义索引（独立可重建派生目录；复用现有 mpnet/768；r4 融合）。

* 索引是**可重建派生物，不是知识原件**：落 `data/product/` 同级的
  `data/product_semantic/`（显式默认，不写旧 lancedb、不写 data/product、
  不写 KB 仓）。文件：`vectors.npy`（归一化 float32，形状 N×768）、
  `ids.json`（source_id/relpath/sha256/kind）、`index_meta.json`（模型/维度/
  来源清单摘要/文件 sha/内容摘要）。
* 嵌入复用既有缓存模型 `paraphrase-multilingual-mpnet-base-v2`（768 维，
  缓存 `/mnt/caches/fastembed`，固定快照与 ONNX 字节/sha 校验）：
  **缓存缺失/不符即 `SemanticUnavailable`，绝不联网下载**；不换模型、
  不触碰旧 lancedb。
* 检索融合复用 Phase 2.5 已判 RETAIN_R4 的构造：稠密 top-8 ⊕ 词法 top-8，
  RRF（Cormack et al. 默认）k=60、两通道等权、按 `(-score, str(id))` 排序；
  与 `orchestrator.direction.lexical_index.rrf_fuse` 同构（测试交叉核对）。
* 不可用（索引缺失/陈旧/缓存缺失/推理失败）由调用方显式降级为
  `lexical_fallback`，不静默。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from orchestrator.product.errors import ProductError


def _numpy():
    """延迟导入 numpy（T7 轻量分层：core 层 CLI/接单/状态/报告启动不依赖数值栈）。"""
    try:
        import numpy as np
    except Exception as exc:  # noqa: BLE001
        raise ProductError(
            "DEPENDENCY_MISSING",
            "knowledge 层缺少依赖 numpy==1.26.4（语义索引/向量计算需要）："
            f"{type(exc).__name__}: {exc}") from None
    return np

INDEX_SCHEMA = "simpraxis.product.semantic_index.v1"
MODEL_NAME = "sentence-transformers/paraphrase-multilingual-mpnet-base-v2"
MODEL_DIM = 768
CACHE_DIR_DEFAULT = "/mnt/caches/fastembed"
CACHE_REPO_DIR = "models--Xenova--paraphrase-multilingual-mpnet-base-v2"
CACHE_SNAPSHOT = "e5d116277351513fd260955ece953ecddde7046e"
CACHE_ONNX_REL = ("onnx", "model.onnx")
CACHE_ONNX_BYTES = 1110059084
CACHE_ONNX_SHA256 = (
    "92f682c55d39e728187c6bffd488f17462d4e05e3c5fe86ef9ba6f38d66122ed")
DEFAULT_INDEX_DIR = Path("/mnt/artifacts/embodied-kb/data/product_semantic")

R4_DENSE_TOP = 8
R4_LEXICAL_TOP = 8
RRF_K = 60

#: 禁止把派生物写进旧 lancedb / 产品原件目录 / 仓库 / KB 仓
_FORBIDDEN_WRITE_PREFIXES = (
    "/mnt/artifacts/embodied-kb/data/lancedb",
    "/mnt/artifacts/embodied-kb/data/product",
    "/home/vipuser/sim-praxis",
    "/home/vipuser/embodied-ai-sim-knowledge-base",
    "/home/vipuser/access",
)

_MODEL_CACHE: dict[str, Any] = {}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _cache_root(cache_dir: "str | Path | None" = None) -> Path:
    if cache_dir:
        return Path(cache_dir)
    return Path(os.environ.get("FASTEMBED_CACHE_PATH") or CACHE_DIR_DEFAULT)


def mpnet_cache_file(cache_dir: "str | Path | None" = None) -> Path:
    root = _cache_root(cache_dir)
    return root / CACHE_REPO_DIR / "snapshots" / CACHE_SNAPSHOT / \
        Path(*CACHE_ONNX_REL)


def assert_mpnet_cache(cache_dir: "str | Path | None" = None, *,
                       verify_sha: bool = False) -> Path:
    """只读校验本地 mpnet 缓存；缺失/截断/掉包即拒（绝不触发下载）。"""
    from orchestrator.product.retrieval import SemanticUnavailable
    p = mpnet_cache_file(cache_dir)
    if not p.is_file():
        raise SemanticUnavailable(
            f"mpnet cache missing: {p}（需下载未经授权，停止）")
    size = p.stat().st_size
    if size != CACHE_ONNX_BYTES:
        raise SemanticUnavailable(
            f"mpnet cache incomplete: {size} != {CACHE_ONNX_BYTES} bytes")
    if verify_sha:
        sha = _sha_file(p)
        if sha != CACHE_ONNX_SHA256:
            raise SemanticUnavailable(
                f"mpnet cache sha256 mismatch: {sha[:12]}… != "
                f"{CACHE_ONNX_SHA256[:12]}…")
    return p


def default_embedder(cache_dir: "str | Path | None" = None, *,
                     verify_sha: bool = False
                     ) -> Callable[[list[str]], list[np.ndarray]]:
    """本地 mpnet 嵌入器（延迟加载；绝不触网/下载）。"""
    from orchestrator.product.retrieval import SemanticUnavailable
    cache_path = assert_mpnet_cache(cache_dir, verify_sha=verify_sha)
    croot = str(_cache_root(cache_dir))

    def embed(texts: list[str]) -> list[np.ndarray]:
        key = f"{croot}|{MODEL_NAME}"
        model = _MODEL_CACHE.get(key)
        if model is None:
            try:
                from fastembed import TextEmbedding
            except Exception as exc:  # noqa: BLE001
                raise SemanticUnavailable(
                    "knowledge 层缺少依赖 fastembed==0.9.0："
                    f"{type(exc).__name__}: {exc}") from None
            old_off = os.environ.get("HF_HUB_OFFLINE")
            old_tr = os.environ.get("TRANSFORMERS_OFFLINE")
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            try:
                model = TextEmbedding(model_name=MODEL_NAME,
                                      cache_dir=croot)
            except Exception as exc:  # noqa: BLE001
                raise SemanticUnavailable(
                    f"mpnet load failed: {type(exc).__name__}: {exc}") \
                    from None
            finally:
                if old_off is None:
                    os.environ.pop("HF_HUB_OFFLINE", None)
                else:
                    os.environ["HF_HUB_OFFLINE"] = old_off
                if old_tr is None:
                    os.environ.pop("TRANSFORMERS_OFFLINE", None)
                else:
                    os.environ["TRANSFORMERS_OFFLINE"] = old_tr
            _MODEL_CACHE[key] = model
        np = _numpy()
        try:
            return [np.asarray(v, dtype=np.float32)
                    for v in model.embed(list(texts))]
        except Exception as exc:  # noqa: BLE001
            raise SemanticUnavailable(
                f"mpnet embed failed: {type(exc).__name__}: {exc}") \
                from None
    # 保留解析后的缓存路径供诊断；
    embed.cache_path = str(cache_path)  # type: ignore[attr-defined]
    return embed


def _normalize_matrix(raw: Iterable[Any], *, expected_rows: int,
                      dim: int = MODEL_DIM) -> np.ndarray:
    np = _numpy()
    rows = [np.asarray(v, dtype=np.float32).reshape(-1) for v in raw]
    if len(rows) != expected_rows:
        raise ProductError("SEMANTIC_EMBED_COUNT",
                           f"嵌入行数 {len(rows)} != 来源数 {expected_rows}")
    arr = np.asarray(rows, dtype=np.float32)
    if arr.ndim != 2 or arr.shape != (expected_rows, dim):
        raise ProductError("SEMANTIC_DIM_MISMATCH",
                           f"嵌入形状 {arr.shape} != ({expected_rows},{dim})")
    if not np.isfinite(arr).all():
        raise ProductError("SEMANTIC_NONFINITE", "嵌入向量含非有限值")
    norms = np.linalg.norm(arr, axis=1)
    if np.any(norms <= 1e-12):
        raise ProductError("SEMANTIC_ZERO_VECTOR", "嵌入向量含零向量")
    return (arr / norms[:, None]).astype(np.float32)


def _normalize_query(vec: Any) -> np.ndarray:
    np = _numpy()
    v = np.asarray(vec, dtype=np.float32).reshape(-1)
    if v.shape != (MODEL_DIM,):
        raise ProductError("SEMANTIC_DIM_MISMATCH",
                           f"查询嵌入维度 {v.shape} != ({MODEL_DIM},)")
    if not np.isfinite(v).all():
        raise ProductError("SEMANTIC_NONFINITE", "查询嵌入含非有限值")
    n = float(np.linalg.norm(v))
    if n <= 1e-12:
        raise ProductError("SEMANTIC_ZERO_VECTOR", "查询嵌入为零向量")
    return (v / n).astype(np.float32)


def inventory_digest(sources: Iterable[Any]) -> str:
    """来源清单摘要（source_id/relpath/sha256/kind；排序确定性）。"""
    rows = sorted(({"source_id": s.source_id, "relpath": s.relpath,
                    "sha256": s.sha256, "kind": s.kind} for s in sources),
                  key=lambda r: r["source_id"])
    return _sha_bytes(_canon(rows).encode("utf-8"))


def source_embed_text(src: Any) -> str:
    return (f"{getattr(src, 'title', '')}\n"
            f"{getattr(src, 'applicable', '')}\n"
            f"{getattr(src, 'relpath', '')}\n"
            f"{getattr(src, 'text', '')}")


def rrf_fuse_r4(dense_ids: Iterable[str],
                lexical_ids: Iterable[str], *,
                top_k: "int | None" = None,
                k: int = RRF_K) -> list[tuple[float, str]]:
    """Phase 2.5 r4 同构 RRF：k=60 等权，`(-score, str(id))` 升序。"""
    if not isinstance(k, int) or isinstance(k, bool) or k <= 0:
        raise ValueError(f"k 必须正整数，收到 {k!r}")
    fused: dict[str, float] = {}
    for rank, rid in enumerate(dense_ids, 1):
        key = str(rid)
        fused[key] = fused.get(key, 0.0) + 1.0 / (k + rank)
    for rank, rid in enumerate(lexical_ids, 1):
        key = str(rid)
        fused[key] = fused.get(key, 0.0) + 1.0 / (k + rank)
    ordered = sorted(fused.items(), key=lambda item: (-item[1], item[0]))
    out = [(score, rid) for rid, score in ordered]
    return out if top_k is None else out[:top_k]


def _assert_writable_out(out: Path) -> Path:
    p = out.resolve(strict=False)
    s = str(p)
    for pref in _FORBIDDEN_WRITE_PREFIXES:
        if s == pref or s.startswith(pref + "/"):
            raise ProductError("SEMANTIC_INDEX_WRITE_FORBIDDEN",
                               f"索引派生物不得写入受保护路径：{p}")
    return p


def build_index(*, kb_root: "str | Path", signed_root: "str | Path | None" = None,
                out_dir: "str | Path" = DEFAULT_INDEX_DIR,
                embedder: "Callable[[list[str]], Iterable[Any]] | None" = None,
                cache_dir: "str | Path | None" = None,
                verify_cache_sha: bool = False) -> dict[str, Any]:
    """构建/重建产品语义索引（确定性可重建；不写旧库；缓存缺失即拒）。"""
    np = _numpy()
    from orchestrator.product.retrieval import enumerate_sources
    sources = enumerate_sources(kb_root, signed_root=signed_root)
    if not sources:
        raise ProductError("SEMANTIC_INDEX_NO_SOURCES", "来源清单为空，拒绝建空索引")
    items = sorted(sources, key=lambda s: s.source_id)
    emb = embedder or default_embedder(cache_dir, verify_sha=verify_cache_sha)
    raw = emb([source_embed_text(s) for s in items])
    vectors = _normalize_matrix(raw, expected_rows=len(items))
    out = _assert_writable_out(Path(out_dir))
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(out, 0o700)
    except OSError:
        pass
    ids_rows = [{"source_id": s.source_id, "relpath": s.relpath,
                 "sha256": s.sha256, "kind": s.kind} for s in items]
    ids_bytes = (_canon(ids_rows) + "\n").encode("utf-8")
    ids_sha = _sha_bytes(ids_bytes)
    # 向量文件先落临时路径再原子替换（numpy save 确定性；无 pickle）
    tmp_vec = out / f".vectors.{uuid.uuid4().hex}.tmp.npy"
    np.save(str(tmp_vec), vectors, allow_pickle=False)
    vec_bytes = tmp_vec.read_bytes()
    vec_sha = _sha_bytes(vec_bytes)
    inv_sha = inventory_digest(items)
    content_digest = _sha_bytes(_canon({
        "schema": INDEX_SCHEMA, "model_name": MODEL_NAME, "dim": MODEL_DIM,
        "source_inventory_digest": inv_sha, "ids_sha256": ids_sha,
        "vectors_sha256": vec_sha,
    }).encode("utf-8"))
    meta = {
        "schema": INDEX_SCHEMA,
        "derived": True,
        "is_knowledge_artifact": False,
        "model_name": MODEL_NAME,
        "dim": MODEL_DIM,
        "item_count": len(items),
        "source_inventory_digest": inv_sha,
        "ids_sha256": ids_sha,
        "vectors_sha256": vec_sha,
        "content_digest": content_digest,
        "fusion": {"method": "r4_rrf", "dense_top": R4_DENSE_TOP,
                   "lexical_top": R4_LEXICAL_TOP, "rrf_k": RRF_K},
        "generated_utc": _now_iso(),
        "rebuild_command": (
            "python -m orchestrator.product.semantic_index build "
            "--kb-root <kb_root> [--signed-root <signed_root>] "
            "--out <out_dir>"),
    }
    meta_bytes = (json.dumps(meta, ensure_ascii=False, indent=2,
                             sort_keys=True) + "\n").encode("utf-8")
    tmp_ids = out / f".ids.{uuid.uuid4().hex}.tmp"
    tmp_ids.write_bytes(ids_bytes)
    tmp_meta = out / f".meta.{uuid.uuid4().hex}.tmp"
    tmp_meta.write_bytes(meta_bytes)
    for tp in (tmp_ids, tmp_meta, tmp_vec):
        try:
            os.chmod(tp, 0o600)
        except OSError:
            pass
    # 顺序：vectors → ids → meta（meta 最后可见）
    os.replace(tmp_vec, out / "vectors.npy")
    os.replace(tmp_ids, out / "ids.json")
    os.replace(tmp_meta, out / "index_meta.json")
    return {"index_dir": str(out), "content_digest": content_digest,
            "meta": meta}


def load_index(index_dir: "str | Path" = DEFAULT_INDEX_DIR
               ) -> tuple[dict[str, Any], np.ndarray, list[dict[str, Any]]]:
    """只读加载并校验索引；缺失/损坏/陈旧由调用方转显式降级。"""
    from orchestrator.product.retrieval import SemanticUnavailable
    try:
        np = _numpy()
    except ProductError as exc:
        raise SemanticUnavailable(exc.detail) from None
    out = Path(index_dir)
    meta_p = out / "index_meta.json"
    if not meta_p.is_file():
        raise SemanticUnavailable(f"semantic index missing: {out}")
    vec_p = out / "vectors.npy"
    ids_p = out / "ids.json"
    if not (vec_p.is_file() and ids_p.is_file()):
        raise SemanticUnavailable(f"semantic index incomplete: {out}")
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        ids_raw = ids_p.read_bytes()
        ids_rows = json.loads(ids_raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise SemanticUnavailable(
            f"semantic index corrupt: {type(exc).__name__}") from None
    if not isinstance(meta, dict) or meta.get("schema") != INDEX_SCHEMA:
        raise SemanticUnavailable("semantic index schema mismatch")
    if meta.get("model_name") != MODEL_NAME or meta.get("dim") != MODEL_DIM:
        raise SemanticUnavailable(
            "semantic index model/dim mismatch（不换模型；需重建）")
    if meta.get("derived") is not True or \
            meta.get("is_knowledge_artifact") is not False:
        raise SemanticUnavailable("semantic index derived-flag invalid")
    vec_raw = vec_p.read_bytes()
    if _sha_bytes(vec_raw) != meta.get("vectors_sha256") or \
            _sha_bytes(ids_raw) != meta.get("ids_sha256"):
        raise SemanticUnavailable("semantic index file sha mismatch")
    if not isinstance(ids_rows, list) or \
            len(ids_rows) != int(meta.get("item_count", -1)):
        raise SemanticUnavailable("semantic index ids count mismatch")
    tmp = out / f".load.{uuid.uuid4().hex}.npy"
    try:
        tmp.write_bytes(vec_raw)
        vectors = np.load(str(tmp), allow_pickle=False)
    except Exception as exc:  # noqa: BLE001
        raise SemanticUnavailable(
            f"semantic index vectors unreadable: {type(exc).__name__}") \
            from None
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    if vectors.shape != (len(ids_rows), MODEL_DIM) or \
            not np.isfinite(vectors).all():
        raise SemanticUnavailable("semantic index vectors shape/nonfinite")
    recomputed = _sha_bytes(_canon({
        "schema": INDEX_SCHEMA, "model_name": MODEL_NAME, "dim": MODEL_DIM,
        "source_inventory_digest": meta.get("source_inventory_digest"),
        "ids_sha256": meta.get("ids_sha256"),
        "vectors_sha256": meta.get("vectors_sha256"),
    }).encode("utf-8"))
    if recomputed != meta.get("content_digest"):
        raise SemanticUnavailable("semantic index content_digest mismatch")
    return meta, vectors, ids_rows


class ProductSemanticBackend:
    """稠密 top-k 后端：每次调用校验索引与当前来源清单一致。"""

    def __init__(self, *, index_dir: "str | Path" = DEFAULT_INDEX_DIR,
                 embedder: "Callable[[list[str]], Iterable[Any]] | None" = None,
                 cache_dir: "str | Path | None" = None,
                 verify_cache_sha: bool = False):
        self.index_dir = Path(index_dir)
        self._embedder = embedder
        self._cache_dir = cache_dir
        self._verify_cache_sha = verify_cache_sha

    def _embed(self) -> "Callable[[list[str]], Iterable[Any]]":
        if self._embedder is None:
            self._embedder = default_embedder(
                self._cache_dir, verify_sha=self._verify_cache_sha)
        return self._embedder

    def __call__(self, query: str, sources: list[Any],
                 top_k: int = R4_DENSE_TOP) -> list[tuple[str, float]]:
        from orchestrator.product.retrieval import SemanticUnavailable
        meta, vectors, ids_rows = load_index(self.index_dir)
        if inventory_digest(sources) != meta["source_inventory_digest"]:
            raise SemanticUnavailable(
                "semantic index stale: source inventory changed; rebuild required")
        by_id = {s.source_id: s for s in sources}
        for row in ids_rows:
            src = by_id.get(str(row.get("source_id")))
            if src is None or src.sha256 != row.get("sha256"):
                raise SemanticUnavailable(
                    "semantic index stale: source hash/id changed")
        raw_q = self._embed()([query])
        qv = _normalize_query(list(raw_q)[0])
        sims = vectors @ qv
        order = sorted(range(len(ids_rows)),
                       key=lambda i: (-float(sims[i]),
                                      str(ids_rows[i]["source_id"])))
        n = max(1, min(int(top_k), len(order)))
        return [(str(ids_rows[i]["source_id"]), float(sims[i]))
                for i in order[:n]]


def make_backend(*, index_dir: "str | Path" = DEFAULT_INDEX_DIR,
                 embedder: "Callable[[list[str]], Iterable[Any]] | None" = None,
                 cache_dir: "str | Path | None" = None,
                 verify_cache_sha: bool = False) -> ProductSemanticBackend:
    return ProductSemanticBackend(
        index_dir=index_dir, embedder=embedder, cache_dir=cache_dir,
        verify_cache_sha=verify_cache_sha)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(prog="orchestrator.product.semantic_index")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--kb-root", required=True)
    b.add_argument("--signed-root", default=None)
    b.add_argument("--out", default=str(DEFAULT_INDEX_DIR))
    b.add_argument("--verify-cache-sha", action="store_true")
    v = sub.add_parser("verify")
    v.add_argument("--index-dir", default=str(DEFAULT_INDEX_DIR))
    ns = ap.parse_args(argv)
    if ns.cmd == "build":
        res = build_index(kb_root=ns.kb_root, signed_root=ns.signed_root,
                          out_dir=ns.out,
                          verify_cache_sha=bool(ns.verify_cache_sha))
        print(json.dumps(res, ensure_ascii=False, sort_keys=True))
        return 0
    if ns.cmd == "verify":
        meta, vectors, ids_rows = load_index(ns.index_dir)
        print(json.dumps({"ok": True, "index_dir": ns.index_dir,
                          "content_digest": meta["content_digest"],
                          "item_count": len(ids_rows),
                          "shape": list(vectors.shape)},
                         ensure_ascii=False, sort_keys=True))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
