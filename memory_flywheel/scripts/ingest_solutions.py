#!/usr/bin/env python3
"""把 KB solutions/ 五方案切块写入同库新表 solution_chunks（Task0b，0 付费 0 触网）。

与 kb_chunks 的关系：
- 同库（SIMPRAXIS_LANCEDB_URI / $KB_ROOT/data/lancedb）同嵌入（mpnet 768，
  复用 /mnt 缓存，绝不二次下载），但独立新表 solution_chunks；
- kb_chunks（恒 1542 行）与 phase1_learnings（活表现 44 行）全程只读：
  写入前后各数一次，不一致即失败（--expect-kb-rows 默认取 kb_pins 单真值常量
  EXPECTED_KB_CHUNKS_ROWS；--expect-learnings 必填、无默认值，
  活库当前传 44，彩排库按夹具实际行数传——锁内适配（Phase 2.5 Task6
  AC-T6-7）：原默认 5 停在 Task0b 时点，已与活表长期不符）；
- 切块口径复用 ingest_kb 的 TARGET_CHARS=1200/HARD_CHARS=2000 与
  chunk_section：每方案 README 一块（atomic=True）、manifest 一块，脚本
  源码按 HARD_CHARS 行窗切 code 块，relpath 一律带 solutions/ 前缀。

幂等：全部方案校验+向量化完成后**先写新块、再删差集旧块**（L4-04：逐方案
原子替换——add 失败时该方案旧块尚未删除，不留"删了没写"的空洞），重跑行数
不翻倍；校验/向量化类 fail-closed 仍发生在首笔写入之前。

用法：
  # 全量幂等（活库：phase1_learnings 现 44 行，必须显式给，缺参 fail-closed）
  python -m memory_flywheel.scripts.ingest_solutions --expect-learnings 44
  python -m memory_flywheel.scripts.ingest_solutions --dry-run \
      --expect-learnings 44
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
from pathlib import Path

import pyarrow as pa
import yaml

from memory_flywheel import kb_pins
from memory_flywheel.embedding_selector import fastembed_embed, select_embedding
from memory_flywheel.kb_pins import DEFAULT_KB_ROOT, head as kb_head
from memory_flywheel.scripts.ingest_kb import (  # 复用切块器与 HARD_CHARS 常量
    HARD_CHARS, chunk_section)
from orchestrator.solutions import (
    SolutionError, load_manifest, solutions_root, validate_solution_id)
import lancedb

TABLE_NAME = "solution_chunks"
HEADER_README = "【方案章节】"
HEADER_MANIFEST = "【方案清单】"
HEADER_CODE = "【方案代码】"
#: 按「代码」窗口切块的文本扩展名（RSI-S2h 锁内适配 D-03：T1-3 Gazebo 包
#: 自带 SDF 世界/CC 插件/sh/json 资产，Task0b 的 md/yaml/py 白名单会拒收整包；
#: 这里只扩**文本**类型，二进制/未知格式仍 fail-closed）。
_CODE_EXTENSIONS = (
    ".py", ".json", ".sdf", ".world", ".urdf", ".xml", ".sh", ".cc", ".cpp",
    ".h", ".hpp", ".txt", ".csv", ".yaml", ".yml", ".md", ".cfg", ".ini",
    # 锁内适配（RSI-S2-B2 六题作答包，2026-12-16）：包内实证结果含运行日志
    # 与网格资产——.log/.out/.jsonl/.obj 均为文本格式，同 D-03 扩白名单；
    # 二进制/未知格式仍 fail-closed。
    ".log", ".out", ".jsonl", ".obj",
)


class SolutionIngestError(RuntimeError):
    """入库前置/对账失败：fail-closed，不留半批新行。"""


def _stable_id(rel: str, idx: int, text: str) -> tuple[str, str]:
    content_hash = hashlib.sha1(text.encode("utf-8")).hexdigest()
    rid = hashlib.sha256(
        f"{rel}|{idx}|{content_hash}".encode("utf-8")).hexdigest()[:32]
    return rid, content_hash


def _chunks_for_file(rel: str, raw: bytes) -> list[tuple[int, str, str]]:
    """返回 (chunk_index, kind, text)；rel 以 solutions/ 开头。"""
    name = Path(rel).name
    if name == "manifest.yaml":
        # manifest 每方案一块（小文件，天然 <TARGET_CHARS）；顺带 YAML 可解析
        parsed = raw.decode("utf-8")
        yaml.safe_load(parsed)
        return [(0, "manifest", f"{HEADER_MANIFEST}{rel}\n" + parsed.strip())]
    if name.endswith(".md"):
        # 计划：5 方案 README 各一个原子块（Q2 光学长 prose 必须整块可召回）。
        pieces = chunk_section(rel, raw.decode("utf-8").splitlines(), atomic=True)
        if len(pieces) != 1:  # atomic 捷径恒返回 0/1 块
            raise SolutionIngestError(f"{rel} README 原子切块异常：{len(pieces)} 块")
        body = pieces[0].split("\n", 1)[1]  # 丢掉 chunk_section 自带的【章节】头
        return [(0, "readme", f"{HEADER_README}{rel}\n{body}")]
    if name.endswith(_CODE_EXTENSIONS):
        lines = raw.decode("utf-8").splitlines()
        windows: list[str] = []
        cur: list[str] = []
        size = 0
        for line in lines:
            if size + len(line) + 1 > HARD_CHARS and cur:
                windows.append("\n".join(cur))
                cur, size = [], 0
            cur.append(line)
            size += len(line) + 1
        if cur:
            windows.append("\n".join(cur))
        return [(i, "code", f"{HEADER_CODE}{rel}#L窗{i + 1}\n{w}")
                for i, w in enumerate(windows)]
    return []  # 其余类型出现即说明清单越界（二进制/未知格式一律拒绝）


class SolutionIngester:
    def __init__(self, *, kb_root: Path | None = None,
                 solutions_dir: Path | None = None, uri: str | None = None):
        # 内容层解析优先级（Task0b QA 修复：防 env 改道把合成 fixture 先删后写
        # 写穿活 solution_chunks）：显式 solutions_dir > 显式 kb_root（钉死
        # kb_root/solutions）> env SIMPRAXIS_SOLUTIONS_ROOT。
        if solutions_dir is not None:
            self.solutions_dir = Path(solutions_dir)
            if kb_root is not None:
                self.kb_root = Path(kb_root)
            elif self.solutions_dir.name == "solutions":
                # 显式给了 solutions 目录（彩排/fixture）：KB 根即其上一级
                self.kb_root = self.solutions_dir.parent
            else:
                self.kb_root = Path(os.environ.get("KB_ROOT", str(DEFAULT_KB_ROOT)))
        elif kb_root is not None:
            self.kb_root = Path(kb_root)
            self.solutions_dir = self.kb_root / "solutions"
        else:
            self.solutions_dir = solutions_root()
            if self.solutions_dir.name == "solutions":
                self.kb_root = self.solutions_dir.parent
            else:
                self.kb_root = Path(os.environ.get("KB_ROOT", str(DEFAULT_KB_ROOT)))
        # fail-closed：env 与显式解析不一致即拒绝（典型险情：测试 autouse fixture
        # 把 SIMPRAXIS_SOLUTIONS_ROOT 指到合成 fixture，而 kb_root 是活库）。
        env_solutions = os.environ.get("SIMPRAXIS_SOLUTIONS_ROOT")
        if env_solutions and \
                Path(env_solutions).resolve() != self.solutions_dir.resolve():
            raise SolutionIngestError(
                f"内容层指向冲突：解析结果 {self.solutions_dir}，但 "
                f"SIMPRAXIS_SOLUTIONS_ROOT={env_solutions}（拒绝按 env 改道，"
                "防止合成/异源内容先删后写写穿活 solution_chunks）")
        self.uri = uri or os.environ.get(
            "SIMPRAXIS_LANCEDB_URI",
            str(self.kb_root / "data" / "lancedb"))
        # Task0b QA（M1）：内容层 URI 必须经 data/ 软链，缺链/实体目录先于
        # mkdir fail-closed（非内容层 tmp 彩排库直接放行）。
        kb_pins.ensure_content_data_link(self.uri, kb_root=self.kb_root)
        Path(self.uri).mkdir(parents=True, exist_ok=True)
        self.config = select_embedding()
        self.dim = int(self.config["dim"])
        self.db = lancedb.connect(self.uri)
        self._embedder = None
        self._assert_own_vector_dim()

    def _assert_own_vector_dim(self) -> None:
        if TABLE_NAME not in self.db.table_names():
            return
        vtype = self.db.open_table(TABLE_NAME).schema.field("vector").type
        existing = getattr(vtype, "list_size", None)
        if existing is not None and int(existing) != self.dim:
            raise SolutionIngestError(
                f"已有 {TABLE_NAME} 维度 {existing} != 当前嵌入 {self.dim}（禁止混维度）")

    def _model(self):
        if self._embedder is None:
            from fastembed import TextEmbedding
            self._embedder = TextEmbedding(
                model_name=self.config["model_name"],
                cache_dir=self.config["cache_dir"])
        return self._embedder

    def embed(self, texts: list[str]) -> list[list[float]]:
        # 锁内适配（2026-11-01 用户裁决 (a)）：env 闸批大小，未设＝默认。
        return [v.tolist() for v in fastembed_embed(self._model(), texts)]

    def _schema(self) -> pa.Schema:
        return pa.schema([
            pa.field("id", pa.string()),
            pa.field("text", pa.string()),
            pa.field("solution_id", pa.string()),
            pa.field("relpath", pa.string()),
            pa.field("kind", pa.string()),
            pa.field("chunk_index", pa.int32()),
            pa.field("source_commit", pa.string()),
            pa.field("content_hash", pa.string()),
            pa.field("ingested_at", pa.string()),
            pa.field("vector", pa.list_(pa.float32(), self.dim)),
        ])

    def table(self, *, create: bool = False):
        if TABLE_NAME not in self.db.table_names():
            if not create:
                raise SolutionIngestError(f"表 {TABLE_NAME} 不存在")
            self.db.create_table(TABLE_NAME, schema=self._schema(), mode="create")
        return self.db.open_table(TABLE_NAME)

    def count(self) -> int:
        return self.db.open_table(TABLE_NAME).count_rows() \
            if TABLE_NAME in self.db.table_names() else 0

    def old_table_rows(self) -> dict[str, int | None]:
        out: dict[str, int | None] = {}
        for name in ("kb_chunks", "phase1_learnings"):
            out[name] = (self.db.open_table(name).count_rows()
                         if name in self.db.table_names() else None)
        return out

    def discover_solution_dirs(self) -> list[Path]:
        root = self.solutions_dir
        if not root.is_dir():
            raise SolutionIngestError(f"solutions 根不存在：{root}")
        dirs = sorted(p for p in root.glob("track[12]_*/*")
                      if p.is_dir() and (p / "manifest.yaml").is_file())
        if not dirs:
            raise SolutionIngestError(f"{root} 下没有任何方案目录")
        return dirs

    def build_records(self, sdir: Path, source_commit: str) -> list[dict]:
        manifest = load_manifest(sdir)  # fail-closed：sha/C4/schema 全量复算
        now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        records: list[dict] = []
        # manifest.yaml 自身不在 files[] 内（清单不列自己），按计划单独成块
        mrel = f"solutions/{manifest.solution_id}/manifest.yaml"
        for idx, kind, text in _chunks_for_file(mrel,
                                                (sdir / "manifest.yaml").read_bytes()):
            rid, chash = _stable_id(mrel, idx, text)
            records.append({
                "id": rid, "text": text,
                "solution_id": manifest.solution_id, "relpath": mrel,
                "kind": kind, "chunk_index": idx,
                "source_commit": source_commit, "content_hash": chash,
                "ingested_at": now})
        for sf in manifest.files:
            rel = f"solutions/{manifest.solution_id}/{sf.relpath}"
            raw = (sdir / sf.relpath).read_bytes()
            chunks = _chunks_for_file(rel, raw)
            if not chunks:
                raise SolutionIngestError(
                    f"{rel} 未产出任何切块（files[] 扩展名须在 _CODE_EXTENSIONS 白名单内）")
            for idx, kind, text in chunks:
                rid, chash = _stable_id(rel, idx, text)
                records.append({
                    "id": rid, "text": text,
                    "solution_id": manifest.solution_id, "relpath": rel,
                    "kind": kind, "chunk_index": idx,
                    "source_commit": source_commit, "content_hash": chash,
                    "ingested_at": now})
        return records

    def _strict_content_set_gate(self) -> list[Path]:
        """M2：strict 模式方案集与表内 id 双重断言（任何向量化/写入之前）。"""
        dirs = self.discover_solution_dirs()
        found = {f"{d.parent.name}/{d.name}" for d in dirs}
        expected = set(kb_pins.EXPECTED_SOLUTION_IDS)
        if found != expected:
            missing = sorted(expected - found)
            extra = sorted(found - expected)
            raise SolutionIngestError(
                f"strict 方案集必须恰好等于规范集 {sorted(expected)}："
                f"missing={missing} extra={extra}（缺/多都 fail-closed）")
        if TABLE_NAME in self.db.table_names():
            # lancedb 0.40 的 to_arrow/to_pandas 不支持 columns 投影，用
            # search(None) 全表扫描 + select 只取 solution_id（不取 vector）。
            rows = (self.db.open_table(TABLE_NAME).search(None)
                    .select(["solution_id"]).to_list())
            orphans = sorted({r["solution_id"] for r in rows} - expected)
            if orphans:
                raise SolutionIngestError(
                    f"solution_chunks 存在不属于规范方案集的孤儿块（方案改名/"
                    f"缺失会留垃圾，禁止继续先删后写）：{orphans}")
        return dirs

    def ingest(self, *, expect_kb_rows: int, expect_learnings: int,
               dry_run: bool = False,
               require_baseline: "bool | None" = None) -> dict:
        # Task0b QA（M1）：URI 落在内容仓 data/ 下即 strict——两张基线表必须都
        # 在且行数精确相等（None 不再静默放行，缺表/行数不符分别报错）；
        # tmp 彩排库（非内容层 URI）保留 None 容忍语义。
        strict = kb_pins.is_content_data_uri(self.uri, kb_root=self.kb_root) \
            if require_baseline is None else bool(require_baseline)
        before = self.old_table_rows()
        for name, want in (("kb_chunks", expect_kb_rows),
                           ("phase1_learnings", expect_learnings)):
            got = before[name]
            if strict:
                if got is None:
                    raise SolutionIngestError(
                        f"strict 基线表缺失：{name} 不存在（拒绝在空库上写入内容层；"
                        "先跑 ingest_kb / 学习回写建立基线，或显式 require_baseline=False "
                        "用于 tmp 彩排库）")
                if got != want:
                    raise SolutionIngestError(
                        f"strict 基线行数不符：入库前 {name}={got} != 期望 {want}"
                        "（拒绝在污染库上继续）")
            elif got is not None and got != want:
                raise SolutionIngestError(
                    f"入库前 {name}={got} != 期望 {want}（拒绝在污染库上继续）")

        # Task0b QA（M2）：strict 模式方案集 == 规范集且表内无孤儿 id。
        dirs = self._strict_content_set_gate() if strict \
            else self.discover_solution_dirs()

        source_commit = kb_head(self.kb_root)
        plan: list[tuple[str, list[dict]]] = []
        for sdir in dirs:
            try:
                recs = self.build_records(sdir, source_commit)
            except SolutionError as exc:
                raise SolutionIngestError(f"{sdir.name} 方案校验失败：{exc}") from exc
            plan.append((sdir.name, recs))
        kinds = sorted({r["kind"] for _, recs in plan for r in recs})
        n_chunks = sum(len(recs) for _, recs in plan)
        print(f"[ingest-solutions] 计划：{len(plan)} 方案，{n_chunks} 块，"
              f"kinds={kinds}，源提交 {source_commit[:12]}")
        if dry_run:
            return {"solutions": {name: len(recs) for name, recs in plan},
                    "dry_run": True}

        # 先把全部向量算出来（任何失败都发生在首笔写入之前），再逐方案先删后写。
        vectorized: list[tuple[str, list[dict], list[list[float]]]] = []
        for name, recs in plan:
            vectors = self.embed([r["text"] for r in recs])
            vectorized.append((name, recs, vectors))

        tbl = self.table(create=True)
        # L4-04：先把表内现有 (id, solution_id) 读出，才能"先写后删"。
        # 旧实现先 delete 再 add：add 在磁盘满/句柄错误时旧块已删、新块未入，
        # 该方案在 solution_chunks 里静默消失。新顺序保证 add 失败时一行未删。
        existing = tbl.search(None).select(["id", "solution_id"]).to_list()
        existing_by_solution: "dict[str, set[str]]" = {}
        for row in existing:
            existing_by_solution.setdefault(
                str(row["solution_id"]), set()).add(str(row["id"]))
        for name, recs, vectors in vectorized:
            sid = recs[0]["solution_id"]
            have = existing_by_solution.get(sid, set())
            new_ids = {r["id"] for r in recs}
            for r, vec in zip(recs, vectors):
                r["vector"] = vec
            # 1) 先写新块（id 未变的块已存在，跳过以免重复）。注意：id 由
            #    rel|idx|content_hash 派生，内容未变的块不重写 ⇒ 保留原
            #    ingested_at（不刷新时间戳）；行数与幂等语义不变。
            fresh = [r for r in recs if r["id"] not in have]
            if fresh:
                tbl.add(fresh)
            # 2) 再删差集：只删不在新 id 集合里的旧行，绝不碰刚写入的新行。
            stale = sorted(have - new_ids)
            for rid in stale:
                tbl.delete(f"id = '{rid}'")
            print(f"[ingest-solutions] {name}: {len(recs)} 块"
                  f"（先写后删差集，幂等；新增 {len(fresh)} 删旧 {len(stale)}）")

        after = self.old_table_rows()
        if after != before:
            raise SolutionIngestError(
                f"老表行数变化（solution_chunks 入库污染基线）：{before} -> {after}")
        total = self.count()
        print(f"[ingest-solutions OK] solution_chunks={total}；"
              f"kb_chunks={after['kb_chunks']}、"
              f"phase1_learnings={after['phase1_learnings']} 冻结")
        return {"solutions": {name: len(recs) for name, recs in plan},
                "solution_chunks_total": total, "old_tables": after}

    def query_solutions(self, query: str, *, top_k: int = 5,
                        solution_id: str | None = None) -> list[dict]:
        # Task0b QA（L3）：先过 C4 solution_id 校验再拼 where，非法 id 不触库，
        # 消裸字符串插值。
        if solution_id is not None:
            validate_solution_id(solution_id)
        qv = self.embed([query])[0]
        search = self.table().search(qv)
        if solution_id:
            search = search.where(f"solution_id = '{solution_id}'")
        rows = search.limit(top_k).to_list()
        for row in rows:
            row.pop("vector", None)
        return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--kb-root", default=None,
                    help="KB 内容仓根（默认取 solutions 目录上一级或 $KB_ROOT）")
    ap.add_argument("--solutions-root", default=None)
    ap.add_argument("--uri", default=None, help="lancedb 目录（默认 env/新数据层）")
    # L4-07：kb_chunks 期望行数取 kb_pins 单真值，不再重复 1542 字面量。
    ap.add_argument("--expect-kb-rows", type=int,
                    default=kb_pins.EXPECTED_KB_CHUNKS_ROWS)
    # AC-T6-7：取消 Task0b 时点的 default=5（活表现 44 行），缺参 argparse
    # 直接 exit 2 fail-closed；活库传 44，彩排/测试按夹具实际行数显式传。
    ap.add_argument("--expect-learnings", type=int, required=True,
                    help="phase1_learnings 期望行数（必填；活库 2026-10 起为 44）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    try:
        ing = SolutionIngester(
            kb_root=Path(args.kb_root) if args.kb_root else None,
            solutions_dir=Path(args.solutions_root) if args.solutions_root else None,
            uri=args.uri)
        ing.ingest(expect_kb_rows=args.expect_kb_rows,
                   expect_learnings=args.expect_learnings,
                   dry_run=args.dry_run)
    except (SolutionIngestError, SolutionError) as exc:
        print(f"[INGEST SOLUTIONS STOP] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
