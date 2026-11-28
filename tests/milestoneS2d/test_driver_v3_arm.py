"""S2d R2：v3 臂在驱动层与 v2 同义（反混淆），且 v3 标签被接受。

若 v3 走不同驱动分支，两臂差异就不止变异面 → 反混淆铁律破。
"""
from __future__ import annotations

import inspect

from orchestrator.hk import driver as D


def test_v3_label_accepted():
    src = inspect.getsource(D.ResearchDriver.__init__)
    assert '"v3"' in src


def test_v3_uses_v2_branches():
    src = inspect.getsource(D.ResearchDriver)
    # G-REPORT 守卫分支与 nc_evidence 交叉校验都必须包含 v3
    assert 'self.harness in ("v1", "v2", "v3")' in src
    assert src.count('self.harness in ("v2", "v3")') == 2
