"""kb_integration 测试开关（Task0b）。

与 paid marker 同构（见 tests/conftest.py pytest_configure 与
tests/milestone1/test_hitl_drill.py:148 的函数体内自 skip）：默认裸跑 pytest
时，读活 KB 仓/活数据层的测试一律 skip，不是 test.skip 放水、不弱化任何
断言；只有显式 SIMPRAXIS_KB_INTEGRATION=1 且活 KB 在场时才执行。

用法：
    @pytest.mark.kb_integration
    def test_x():
        kb = require_kb_integration()        # 活内容层（solutions/）
        ...
        kb = require_kb_integration(data=True)  # 另要求 data/lancedb 在场
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

DEFAULT_KB_ROOT = "/home/vipuser/embodied-ai-sim-knowledge-base"
ENV_FLAG = "SIMPRAXIS_KB_INTEGRATION"
# 迁移提交：KB 仓 solutions/ 首次写入（Task0b 回填）。
MIGRATION_KB_SHA = "c5712e9f73fc17cd2649cae359aad216e8f3bd07"


def kb_root() -> Path:
    return Path(os.environ.get("KB_ROOT", DEFAULT_KB_ROOT))


def require_kb_integration(*, data: bool = False) -> Path:
    """活 KB 前置；不满足即 skip（与 paid 双守卫同构，非放水）。"""
    if os.environ.get(ENV_FLAG) != "1":
        pytest.skip(f"需显式 {ENV_FLAG}=1（读活 KB 仓/活数据层，默认 skip）")
    root = kb_root()
    if not (root / "solutions").is_dir():
        pytest.skip(f"活 KB 内容层不存在：{root / 'solutions'}")
    if data:
        # 必须是含 kb_chunks.lance 的已迁移库——空 data/lancedb 目录可能只是
        # VectorEngine() 默认 uri 被 mkdir 的副产物，不算活数据层。
        lance = root / "data" / "lancedb" / "kb_chunks.lance"
        if not lance.is_dir():
            pytest.skip(f"活数据层未迁移：{lance} 不存在（先跑 scripts/kb/migrate_data_layer.py）")
    return root


# ---------------------------------------------------------------------------
# 封存语料视图（R4/r3 冻结点证明的回放基座；方案 A，用户 2026-12-16 批准）
#
# 语料扩容（S2h 2026-12-02 106→315、S2-B2 2026-12-16 →2458）后，要求活库
# 逐字等于冻结态的断言必然漂移。这些测试的证明对象是「算法给定当时的输入
# 能复现当时的输出」，故回放到**时代语料视图**：solution_chunks 过滤到
# v2 重锚时代（2026-11-04，Phase 2.7 Task 6 回收后）的 6 个方案，其余表
# 逐行照抄（kb_chunks/learnings 从未漂移）。旧块内容寻址未被改写，过滤
# 即逐字重建（已实证 106 行/idsha8 5081fab0）；重建失败会在此红，兼作
# 来源证明。
# ---------------------------------------------------------------------------

#: v2 时代（106 行 solution_chunks）的方案集。
ERA_SOLUTION_IDS = (
    "track1_tools/01_maniskill_pushcube",
    "track1_tools/02_mujoco_contact_push",
    "track1_tools/03_libero",
    "track1_tools/04_libero_vla",
    "track2_questions/01_ice_floor_humanoid_dr",
    "track2_questions/02_lidar_weather",
)
ERA_SOLUTION_ROWS = 106
ERA_SOLUTION_ID_SHA8 = "5081fab0"   # sha256("\n".join(sorted(ids)))[:8]


def build_frozen_era_db(dst_dir) -> str:
    """从活库构造封存语料视图，返回可交给 lancedb.connect 的路径。

    只读活库；写入 dst_dir 下的新库。solution_chunks 过滤到 ERA_SOLUTION_IDS
    并断言行数与 id 集身份哈希逐字等于冻结常量（重建来源证明）；其余三表
    原样复制（schema 含向量维度，须用 schema= 建表再 add）。
    """
    import hashlib

    import lancedb

    from memory_flywheel import kb_pins

    src = lancedb.connect(kb_pins.default_lancedb_uri())   # 活库（重定向前）
    dst = lancedb.connect(str(dst_dir))
    for name in ("kb_chunks", "phase1_learnings", "phase2_learnings"):
        st = src.open_table(name)
        df = st.search(None).limit(1_000_000).to_pandas()
        dst.create_table(name, schema=st.schema).add(df)
    st = src.open_table("solution_chunks")
    df = st.search(None).limit(1_000_000).to_pandas()
    era = df[df["solution_id"].isin(ERA_SOLUTION_IDS)]
    ids = sorted(str(x) for x in era["id"])
    got_rows = len(ids)
    got_sha8 = hashlib.sha256(
        "\n".join(ids).encode("utf-8")).hexdigest()[:8]
    assert got_rows == ERA_SOLUTION_ROWS, (
        f"时代语料重建行数 {got_rows} != {ERA_SOLUTION_ROWS}（旧块被改写？）")
    assert got_sha8 == ERA_SOLUTION_ID_SHA8, (
        f"时代语料 id 集身份 {got_sha8} != {ERA_SOLUTION_ID_SHA8}（旧块被改写？）")
    dst.create_table("solution_chunks", schema=st.schema).add(era)
    return str(dst_dir)
