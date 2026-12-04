"""milestoneS2j：所有测试在 tmp cwd 下跑（隔离 MuJoCo 的 MUJOCO_LOG.TXT 等 cwd 产物）。"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _run_in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    yield
