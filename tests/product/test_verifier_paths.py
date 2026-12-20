"""C-D3：媒体清单路径对称基准解析回归（两种基准正例 + 无效路径负例）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from orchestrator.product.verifier_paths import resolve_media_relpath


def _ws(tmp_path):
    ws = tmp_path / "ws"
    md = ws / "media" / "small_A"
    md.mkdir(parents=True)
    (md / "video.mp4").write_bytes(b"fake video")
    (md / "frames").mkdir()
    (md / "frames" / "frame_0000.png").write_bytes(b"fake png")
    return ws, md


def test_media_path_accepts_media_dir_and_workspace_bases(tmp_path):
    ws, md = _ws(tmp_path)
    p1 = resolve_media_relpath(ws, md, "video.mp4")
    p2 = resolve_media_relpath(ws, md, "media/small_A/video.mp4")
    assert p1 == p2 == (md / "video.mp4").resolve()
    assert p1.is_file()
    f1 = resolve_media_relpath(ws, md, "frames/frame_0000.png")
    f2 = resolve_media_relpath(ws, md, "media/small_A/frames/frame_0000.png")
    assert f1 == f2 == (md / "frames" / "frame_0000.png").resolve()


def test_media_path_rejects_invalid_and_missing_negative(tmp_path):
    ws, md = _ws(tmp_path)
    outside = ws / "outside.mp4"
    outside.write_bytes(b"outside")
    other = ws / "media" / "small_B"
    other.mkdir(parents=True)
    (other / "video.mp4").write_bytes(b"other")
    for bad in (None, "", "/etc/passwd", str(md / "video.mp4"),
                "../outside.mp4", "../../outside.mp4",
                "media/small_B/video.mp4", "media/small_A/../small_B/video.mp4"):
        assert resolve_media_relpath(ws, md, bad) is None, bad
    # 路径合法但文件缺失：解析候选仍在 media_dir 内，调用方 is_file() 拒收
    miss = resolve_media_relpath(ws, md, "missing.mp4")
    assert miss is not None and not miss.is_file()
