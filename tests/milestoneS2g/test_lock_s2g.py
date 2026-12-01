"""S2g LOCK 仪器：冻结模块锚点必须被 verify 重算（reviewer L-INFO 项回归）。"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track import lock_s2g as L  # noqa: E402


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_frozen_anchor_check_detects_modification(tmp_path: Path):
    f = tmp_path / "m.py"
    f.write_text("x = 1\n", encoding="utf-8")
    sha = _sha(f)
    assert L.check_frozen_anchors({"m.py": sha}, root=tmp_path) == []
    f.write_text("x = 2\n", encoding="utf-8")
    assert L.check_frozen_anchors({"m.py": sha}, root=tmp_path) == ["ANCHOR_MISMATCH:m.py"]


def test_frozen_anchor_check_detects_missing_file(tmp_path: Path):
    assert L.check_frozen_anchors({"nope.py": "0" * 64}, root=tmp_path) == [
        "ANCHOR_MISSING:nope.py"]


def test_frozen_anchor_check_empty_is_clean(tmp_path: Path):
    assert L.check_frozen_anchors({}, root=tmp_path) == []
