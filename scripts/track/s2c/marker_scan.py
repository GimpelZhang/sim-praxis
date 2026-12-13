#!/usr/bin/env python3
"""S2-C 首次闭环标记的**事件感知**识别（单一实现）。

标记必须出现在 **Bash 工具结果**里（真实执行的 stdout），不能是：
* 助手消息（计划/预打印/引用指令）；
* Read 等非 Bash 工具的结果（例如 actor 读 INSTRUCTIONS.txt，文件里含标记字样）。
否则 E2 截点会被指令阅读误触发（评审 2026-12-13 HIGH）。

stream-json 形状（Claude Code 2.x）：
* assistant 事件：``message.content[]`` 含 ``{"type":"tool_use","id":...,"name":"Bash"}``
* user 事件：``message.content[]`` 含
  ``{"type":"tool_result","tool_use_id":...,"content": <str|blocks>}``
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

MARKER = "S2C_FIRST_CLOSEDLOOP_STEP"


def _blocks(evt: Mapping[str, Any]) -> "list[Mapping[str, Any]]":
    msg = evt.get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        return [c for c in content if isinstance(c, Mapping)]
    return []


def tool_uses(evt: Mapping[str, Any]) -> "dict[str, str]":
    if evt.get("type") != "assistant":
        return {}
    return {str(b.get("id")): str(b.get("name") or "")
            for b in _blocks(evt) if b.get("type") == "tool_use"}


def _result_text(block: Mapping[str, Any]) -> str:
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, Mapping) and c.get("type") == "text":
                parts.append(str(c.get("text") or ""))
            elif isinstance(c, str):
                parts.append(c)
        return "\n".join(parts)
    return ""


def bash_result_texts(evt: Mapping[str, Any],
                      tools: Mapping[str, str]) -> "list[str]":
    if evt.get("type") != "user":
        return []
    out: "list[str]" = []
    for b in _blocks(evt):
        if b.get("type") != "tool_result":
            continue
        tid = str(b.get("tool_use_id"))
        if tools.get(tid) == "Bash":
            out.append(_result_text(b))
    return out


def _has_marker_line(text: str, marker: str) -> bool:
    """标记必须**独占一行**（strip 后严格等于 marker）。

    防 I-01 一类误触发：文件内容/脚本源码里嵌入的标记子串（例如
    `cat INSTRUCTIONS.txt` 或 `cat mark.sh` 的输出 `echo S2C_...`）不算。
    """
    return any(line.strip() == marker for line in (text or "").splitlines())


def bash_marker_tool_id(evt: Mapping[str, Any],
                        tools: Mapping[str, str],
                        marker: str = MARKER) -> "str | None":
    """若该事件的某个 Bash tool_result 有**独占一行**的标记，返回 tool_use_id。"""
    if evt.get("type") != "user":
        return None
    for b in _blocks(evt):
        if b.get("type") != "tool_result":
            continue
        tid = str(b.get("tool_use_id"))
        if tools.get(tid) == "Bash" and _has_marker_line(_result_text(b), marker):
            return tid
    return None


def event_has_marker(evt: Mapping[str, Any],
                     tools: Mapping[str, str],
                     marker: str = MARKER) -> bool:
    return bash_marker_tool_id(evt, tools, marker) is not None


def count_tool_uses(evt: Mapping[str, Any]) -> "dict[str, str]":
    """返回该 assistant 事件里的全部 tool_use（id→name），含非 Bash。"""
    return tool_uses(evt)


def marker_line_index(path: Path, marker: str = MARKER) -> "int | None":
    """返回首个真实标记所在的 0-based 行号；没有则 None（流式）。"""
    tools: "dict[str, str]" = {}
    if not Path(path).is_file():
        return None
    with Path(path).open("r", encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            s = line.strip()
            if not s.startswith("{"):
                continue
            try:
                evt = json.loads(s)
            except ValueError:
                continue
            if not isinstance(evt, Mapping):
                continue
            tools.update(tool_uses(evt))
            tools = {k: v for k, v in tools.items() if v}  # 保 id→name
            if event_has_marker(evt, tools, marker):
                return i
    return None


def pre_marker_lines(path: Path, marker: str = MARKER) -> "Iterable[str]":
    """产出首个真实标记之前的行（不含标记行）。"""
    idx = marker_line_index(path, marker)
    if idx is None:
        with Path(path).open("r", encoding="utf-8", errors="replace") as fh:
            yield from fh
        return
    with Path(path).open("r", encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh):
            if i >= idx:
                break
            yield line


def marker_context(path: Path, *, radius: int = 4,
                   marker: str = MARKER) -> "list[str]":
    idx = marker_line_index(path, marker)
    if idx is None:
        return []
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    lo, hi = max(0, idx - radius), min(len(lines), idx + radius + 1)
    return [x[:400] for x in lines[lo:hi]]
