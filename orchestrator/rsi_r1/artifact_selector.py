"""确认批原件唯一取件（R13-D 复核 L3-01 收口）。

背景：``observations/`` 下同时存在确认批目录 ``<confirm-batch>/`` 与复跑批目录
``replay-<study>/``，``glob(f"*/{run_id}.jsonl")`` 两者都命中。旧实现取
``hits[0]``（``os.scandir`` 原序、非字典序、未排除复跑）——复跑后读"原件"可能
读到复跑自身，令 ``identical`` 恒真。本模块把取件收敛成一条规则：

* 显式排除路径中含 ``replay-`` 前缀目录的命中；
* 命中按字典序排序（消除文件系统原序的不确定）；
* 剩余恰 1 条才返回；0 条或多条一律由调用方提供的域错误工厂抛
  ``RAW_AMBIGUOUS``（fail-closed，绝不猜）。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Sequence

__all__ = ["unique_artifact"]


def unique_artifact(
    base: "str | os.PathLike[str]",
    pattern: str,
    *,
    make_error: Callable[[str, str], Exception],
    exclude_prefixes: Sequence[str] = ("replay-",),
    what: str = "",
) -> Path:
    """在 ``base`` 下按 ``pattern`` 取唯一原件；0/多命中抛 ``RAW_AMBIGUOUS``。

    ``make_error(code, detail)`` 由调用方给出（各模块的域错误类不同），保证
    失败时抛的是调用方自己的机器码异常而不是裸 ``KeyError``/``IndexError``。
    """
    root = Path(base)
    hits: "list[Path]" = []
    for path in root.glob(pattern):
        rel_parts = path.relative_to(root).parts
        # 只看目录分量：``*/{run_id}.jsonl`` 的父目录是复跑目录时排除。
        if any(part.startswith(prefix)
               for part in rel_parts[:-1]
               for prefix in exclude_prefixes):
            continue
        hits.append(path)
    hits.sort()
    if len(hits) != 1:
        detail = (f"{what or pattern} 命中 {len(hits)} 条（要求恰 1；"
                  f"候选={[str(p.relative_to(root)) for p in hits[:5]]}）")
        raise make_error("RAW_AMBIGUOUS", detail)
    return hits[0]
