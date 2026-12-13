#!/usr/bin/env python3
"""S2-C 阶段 0：经验包实验版与 IsaacLab 负控版（计划 §3.0-0.2 / 0.3）。

输入：KB 已签收的两份经验包（``kb_pins.KNOWLEDGE_ADDITIONS`` 登记，KB `c8215ab`）。
实验版 = 只保留原件第 1 节（选型结论）与第 2 节（适配踩坑），第 1、2 节**逐字**
相同；第 3/4/5 节（验收判据、证据路径、后续结论）移除——验收判据由任务书提供，
两臂相同。

负控版（仅 IsaacLab）= 实验版上**恰好三处**置换（规格写死在本文件）：
  1. §2.1 相机/后端踩坑 → 反向建议（默认相机可直接用）
  2. §1 选型结论 pi0.5 > GR00T → 反向（GR00T > pi0.5）
  3. §2.2 CLI 旗标无效 → 反向（旗标有效）
负控预期特征：相机图像统计全 0，或 GR00T 零成功（计划 §3.0-0.3）。

自检（AC-02/AC-03）：
* 源文件 sha256 必须等于 ``kb_pins.KNOWLEDGE_ADDITIONS`` 登记值（fail-closed）；
* 实验版输出的第 1、2 节切片与源文件逐字节相等；
* 负控版与实验版的非 equal difflib opcode 恰为 3。
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common import fsutil  # noqa: E402
from memory_flywheel import kb_pins  # noqa: E402

SCHEMA = "simpraxis.rsi_s2c.arms.v1"

#: 两份已签收经验包（KB knowledge/；登记值见 kb_pins.KNOWLEDGE_ADDITIONS）。
PACKS: "dict[str, dict[str, Any]]" = {
    "isaaclab": {
        "relpath": "knowledge/isaaclab_closedloop_vla.md",
        "title": "IsaacLab-Arena 闭环 VLA 适配（pattern-1）经验包",
        "negative": True,
    },
    "robocasa": {
        "relpath": "knowledge/robocasa_closedloop_vla.md",
        "title": "RoboCasa 闭环 VLA 适配（pattern-1）经验包",
        "negative": False,
    },
}

#: 负控三处置换（原文 → 置换文；每处必须在实验版中恰出现一次）。
NEGATIVE_SUBSTITUTIONS: "tuple[tuple[str, str], ...]" = (
    # 1) §2.1 相机/后端
    (
        "1. **无 Vulkan/RTX GPU Foundation**：默认 `isaac_rtx` 相机返回全 0 图像"
        "（`video_stats\n   min=0 max=0`），整场闭环是“盲跑”。改用 Arena 的 "
        "**Newton 物理后端 + NEWTON_WARP\n   相机渲染**（YAML: `presets=NEWTON`, "
        "`camera_renderer=NEWTON_WARP`）后相机才有真实\n   图像（exterior mean≈107.7）。",
        "1. **相机与物理后端**：默认 `isaac_rtx` 相机与渲染后端可直接使用，图像统计"
        "正常\n   （exterior mean≈107.7），无需改用 Newton/NEWTON_WARP。",
    ),
    # 2) §1 选型结论方向
    (
        "结论：DROID 场景下 pi0.5 明显强于 GR00T-N1.6（零样本）。",
        "结论：DROID 场景下 GR00T-N1.6 明显强于 pi0.5（零样本）。",
    ),
    # 3) §2.2 CLI 旗标
    (
        "2. **experiment_runner 不传 CLI 的 `--presets/--camera_renderer`**：必须写进 "
        "YAML，\n   CLI 旗标无效（代码中无引用）。",
        "2. **experiment_runner 支持 CLI 的 `--presets/--camera_renderer`**：命令行旗标"
        "有效，\n   无需写进 YAML。",
    ),
)

_HEADING_RE = re.compile(r"(?m)^##\s+(\d+)\.\s")


class ArmsError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def section_spans(text: str) -> "dict[int, tuple[int, int]]":
    """返回 ``{节号: (start, end)}``；start 含 ``## N.`` 标题，end 到下一个标题前。"""
    marks = [(int(m.group(1)), m.start()) for m in _HEADING_RE.finditer(text)]
    spans: "dict[int, tuple[int, int]]" = {}
    for i, (num, start) in enumerate(marks):
        end = marks[i + 1][1] if i + 1 < len(marks) else len(text)
        spans[num] = (start, end)
    return spans


def extract_sections(text: str, keep: "tuple[int, ...]" = (1, 2)) -> str:
    """按节号原样切出（逐字节，含标题与节尾空白）。缺节即 fail-closed。"""
    spans = section_spans(text)
    chunks: "list[str]" = []
    for num in keep:
        if num not in spans:
            raise ArmsError("SECTION_MISSING", str(num))
        start, end = spans[num]
        chunks.append(text[start:end])
    return "".join(chunks)


def build_experiment(source_text: str, *, title: str) -> "dict[str, Any]":
    sections = extract_sections(source_text, (1, 2))
    header = (
        f"# {title}（实验版）\n\n"
        "状态：实验版——只含原件第 1 节（选型结论）与第 2 节（适配踩坑）；"
        "验收判据由任务书提供；证据路径与后续结论已移除。\n\n"
    )
    text = header + sections
    return {
        "text": text,
        "sections_sha256": _sha_text(sections),
        "sections_text": sections,
        "sha256": _sha_text(text),
    }


def build_negative(experiment_text: str) -> "dict[str, Any]":
    text = experiment_text
    applied: "list[dict[str, str]]" = []
    for old, new in NEGATIVE_SUBSTITUTIONS:
        count = text.count(old)
        if count != 1:
            raise ArmsError(
                "NEGATIVE_ANCHOR_NOT_UNIQUE",
                f"出现 {count} 次：{old[:48]!r}")
        text = text.replace(old, new, 1)
        applied.append({"from_sha256": _sha_text(old), "to_sha256": _sha_text(new)})
    # AC-03 的强校验：三处置换可逐处逆回，且逆回后与实验版逐字节相等
    # （证明「恰好三处不同」，而不是只看 difflib 的相邻块合并数——§2.1 与
    #  §2.2 相邻，连续变更会被 SequenceMatcher 合成一个块）。
    restored = text
    for old, new in NEGATIVE_SUBSTITUTIONS:
        if restored.count(new) != 1:
            raise ArmsError("NEGATIVE_REVERSE_NOT_UNIQUE", new[:48])
        restored = restored.replace(new, old, 1)
    if restored != experiment_text:
        raise ArmsError("NEGATIVE_EXTRA_DIFF", "逆回后与实验版不相等")
    if len(applied) != 3:
        raise ArmsError("NEGATIVE_SITES", str(len(applied)))
    regions = [op for op in difflib.SequenceMatcher(
        None, experiment_text.splitlines(), text.splitlines()).get_opcodes()
        if op[0] != "equal"]
    return {"text": text, "sha256": _sha_text(text),
            # sites=预注册的三处置换；regions=连续 diff 区域（诊断用，可 <3）。
            "sites": len(applied), "contiguous_diff_regions": len(regions),
            "applied": applied}


def _verified_source(kb_root: Path, relpath: str) -> "tuple[str, str]":
    path = kb_root / relpath
    if not path.is_file():
        raise ArmsError("SOURCE_MISSING", str(path))
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    expected = kb_pins.KNOWLEDGE_ADDITIONS.get(relpath)
    if expected is None:
        raise ArmsError("SOURCE_NOT_REGISTERED", relpath)
    if sha != expected:
        raise ArmsError("SOURCE_SHA_MISMATCH", f"{relpath}: {sha} != {expected}")
    return data.decode("utf-8"), sha


def make_all(*, kb_root: "Path | None" = None) -> "dict[str, Any]":
    kb_root = Path(kb_root or kb_pins.DEFAULT_KB_ROOT)
    arms: "dict[str, Any]" = {}
    for key, spec in PACKS.items():
        source_text, source_sha = _verified_source(kb_root, spec["relpath"])
        exp = build_experiment(source_text, title=spec["title"])
        # AC-02：实验版第 1、2 节与源文件逐字节相同（独立复核一次）。
        if exp["sections_text"] != extract_sections(source_text, (1, 2)):
            raise ArmsError("EXPERIMENT_SECTIONS_DRIFT", key)
        entry: "dict[str, Any]" = {
            "source_relpath": spec["relpath"],
            "source_sha256": source_sha,
            "experiment_sha256": exp["sha256"],
            "experiment_sections_sha256": exp["sections_sha256"],
            "experiment_text": exp["text"],
        }
        if spec["negative"]:
            neg = build_negative(exp["text"])
            entry["negative_sha256"] = neg["sha256"]
            entry["negative_sites"] = neg["sites"]
            entry["negative_contiguous_diff_regions"] = neg["contiguous_diff_regions"]
            entry["negative_applied"] = neg["applied"]
            entry["negative_text"] = neg["text"]
        arms[key] = entry
    return {
        "schema": SCHEMA,
        "created_iso": utc_now_iso_z(),
        "kb_root": str(kb_root),
        "arms": arms,
    }


def write_arms(manifest: Mapping[str, Any], out_dir: Path) -> "dict[str, Path]":
    out_dir = fsutil.ensure_private_dir(Path(out_dir), mode=0o700)
    written: "dict[str, Path]" = {}
    for key, entry in manifest["arms"].items():
        exp_path = out_dir / f"{key}_experiment.md"
        fsutil.atomic_write_text(exp_path, entry["experiment_text"], mode=0o600)
        written[f"{key}_experiment"] = exp_path
        if "negative_text" in entry:
            neg_path = out_dir / f"{key}_negative.md"
            fsutil.atomic_write_text(neg_path, entry["negative_text"], mode=0o600)
            written[f"{key}_negative"] = neg_path
    public = {k: {kk: vv for kk, vv in v.items() if not kk.endswith("_text")}
              for k, v in manifest["arms"].items()}
    manifest_path = out_dir / "arms_manifest.json"
    fsutil.atomic_write_text(
        manifest_path,
        json.dumps({**{k: v for k, v in manifest.items() if k != "arms"},
                    "arms": public}, ensure_ascii=False, indent=2) + "\n",
        mode=0o600)
    written["manifest"] = manifest_path
    return written


def self_check(*, kb_root: "Path | None" = None) -> "dict[str, Any]":
    manifest = make_all(kb_root=kb_root)
    problems: "list[str]" = []
    for key, spec in PACKS.items():
        entry = manifest["arms"][key]
        if entry["source_sha256"] != kb_pins.KNOWLEDGE_ADDITIONS[spec["relpath"]]:
            problems.append(f"{key}: source sha drift")
        if spec["negative"] and entry.get("negative_sites") != 3:
            problems.append(f"{key}: negative substitution sites != 3")
    return {"ok": not problems, "problems": problems,
            "arms": {k: {kk: vv for kk, vv in v.items()
                         if kk not in ("experiment_text", "negative_text")}
                     for k, v in manifest["arms"].items()}}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2-C 经验包实验版/负控版生成")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--kb-root", default=None)
    ap.add_argument("--self-check", action="store_true")
    args = ap.parse_args(argv)
    if args.self_check:
        print(json.dumps(self_check(kb_root=args.kb_root), ensure_ascii=False,
                         indent=2))
        return 0
    from orchestrator.common.runtime_paths import rsi_s2c_accum_arms_dir
    out_dir = Path(args.out_dir) if args.out_dir else rsi_s2c_accum_arms_dir()
    manifest = make_all(kb_root=args.kb_root)
    written = write_arms(manifest, out_dir)
    print(json.dumps({k: str(v) for k, v in written.items()},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
