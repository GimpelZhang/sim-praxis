"""milestoneS2i：所有测试在 tmp cwd 下跑。

MuJoCo 往 **cwd 的 MUJOCO_LOG.TXT** 追加警告（该文件在仓库根被 git 跟踪）；若本目录测试
在仓库根跑 mujoco，会污染 MUJOCO_LOG.TXT → 使 hygiene/drift 类测试误红。故 autouse
chdir 到 tmp_path，把 log 隔离进 tmp。
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _run_in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    yield
