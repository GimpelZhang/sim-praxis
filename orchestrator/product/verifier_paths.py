"""验收器媒体清单路径解析（SimPraxis 1.1 C-D3 仪器修复）。

公开契约 v1 未规定 ``media_manifest.json`` 中 ``video`` / ``frames[].file``
的相对基准；求解者按 workspace 相对（``media/<case>/video.mp4``），验收器
按 ``media_dir`` 相对（``video.mp4``）读取。本函数对称接受两种相对基准，
但始终要求解析结果位于 ``media_dir`` 内，拒绝绝对路径/越界/跨用例路径；
缺失文件仍由调用方按 is_file() 拒绝，sha/可解码等实质判据不变。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional


def resolve_media_relpath(workspace_root: "str | Path",
                          media_dir: "str | Path",
                          relpath: object) -> Optional[Path]:
    if not isinstance(relpath, str) or not relpath:
        return None
    p = Path(relpath)
    if p.is_absolute():
        return None
    md = Path(media_dir).resolve()
    wr = Path(workspace_root).resolve()
    cands: list[Path] = []
    for base in (md, wr):
        full = (base / p).resolve()
        try:
            full.relative_to(md)
        except ValueError:
            continue
        cands.append(full)
    if not cands:
        return None
    for c in cands:
        if c.is_file():
            return c
    rel_norm = str(p).replace("\\", "/")
    if rel_norm.startswith("media/"):
        # workspace 风格路径（media/...）：若 workspace 基解析不在本用例
        # media_dir 内，视为跨用例/越界而不是 media_dir 下嵌套缺失文件
        wc = (wr / p).resolve()
        try:
            wc.relative_to(md)
        except ValueError:
            return None
    return cands[0]
