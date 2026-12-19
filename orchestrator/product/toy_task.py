"""离线玩具任务（不含真实解题内容；禁止把玩具读数冒充实验）。

玩具：给定整数列表 nums，输出 ``total = sum(x*x)``。仅用于测状态迁移、
隔离、独立验证与写入器全链；报告中显式标注 toy。
"""
from __future__ import annotations

import json
from typing import Any, Mapping

TOY_TOOL_SOURCE = '''#!/usr/bin/env python3
import argparse, json

def compute(nums):
    return int(sum(int(x) * int(x) for x in nums))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input-json", required=True)
    ns = ap.parse_args()
    data = json.load(open(ns.input_json, encoding="utf-8"))
    print(json.dumps({"total": compute(data["nums"])}, sort_keys=True))

if __name__ == "__main__":
    main()
'''


def toy_inputs(seed: int) -> dict[str, Any]:
    return {"nums": [seed % 5 + 1, 2, seed % 7 + 3]}


def host_toy_reference(inputs: Mapping[str, Any]) -> dict[str, Any]:
    total = 0
    for x in inputs["nums"]:
        total += int(x) * int(x)
    return {"total": total}


def write_toy_tool(path) -> str:
    from pathlib import Path
    p = Path(path)
    p.write_text(TOY_TOOL_SOURCE, encoding="utf-8")
    p.chmod(0o600)
    return str(p)
