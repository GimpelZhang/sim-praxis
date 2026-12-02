#!/usr/bin/env python3
"""RSI-S2h KB 写回打包器（零 LLM 拷贝 + 隐藏面哨兵；S2h Plan §0.2）。

design 2026-12-02 裁决：
* Gazebo（S2e staged 11-30 终版）整包 03→05 重编号直拷；
* 三个 Track-2 包（T2-6/T2-3/T2-5）形态 = report.md + 实际用于验收的 study 脚本
  + manifest，**response.json 不入包**（证据面留闭源证据根）；
* 隐藏面哨兵扫描前置：隐藏变体真值/参数一律不得入公开包（T1-3 的
  ``config/expected.json::hidden_variant_hint`` 与 README 第 8 节即按此剥离）；
* slug 沿用 staged/evidence 现名（``03_tactile_sensor``），不新造名。

自含性（锁内适配 D-02）：Track-2 study 脚本原本 import 引擎仓
``orchestrator.rsi_r1.{rubric,statistics,lanes}``；本打包器把这三个纯 stdlib
模块原样拷入包内 ``_vendor/`` 并把 import 机械改写为 ``_vendor.*``，
fluid 的 ``-m`` 子进程自调用改写为 ``__file__``——内容零改动，仅依赖路径重绑。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from orchestrator.solutions.resolver import (DEFAULT_KB_ROOT, SolutionError,  # noqa: E402
                                             load_manifest)
from scripts.track.assemble_pack import (MANIFEST_NAME, PackError,  # noqa: E402
                                         build_manifest, _yaml_dump)

EVID = Path("/mnt/artifacts/simpraxis")
GAZEBO_SRC = EVID / "rsi_track/first_batch/T1-3/pack_staged/track1_tools/03_gazebo"
TRACK2 = {
    "track2_questions/03_tactile_sensor": {
        "title": "触觉传感器仿真建模（法向/剪切/空间分布实证，T2-6）",
        "report": EVID / "rsi_s2f/evidence/T2-6/pack/report.md",
        "script": REPO_ROOT / "orchestrator/track/tactile_shear_study.py",
        "study": EVID / "rsi_s2f/evidence/T2-6/host/tactile_shear_study.json",
        "sim_slug": "mujoco", "min_version": "3.15.0",
        "frozen": ["track2:6"],
        "notes": ("numpy；mujoco==3.15.0；判据常量内置于脚本（公开）；"
                  "宿主隐藏变体参数不入包；原始验收证据存闭源证据根。"),
    },
    "track2_questions/04_soft_body": {
        "title": "软体悬垂形变与实时性最小实证（T2-3）",
        "report": EVID / "rsi_s2f/evidence/T2-3/pack/report.md",
        "script": REPO_ROOT / "orchestrator/track/soft_body_study.py",
        "study": EVID / "rsi_s2f/evidence/T2-3/host/soft_body_study.json",
        "sim_slug": "mujoco", "min_version": "3.15.0",
        "frozen": ["track2:3"],
        "notes": ("numpy；mujoco==3.15.0（MjSpec flex shell）；判据常量内置于脚本"
                  "（公开）；宿主隐藏变体参数不入包；原始验收证据存闭源证据根。"),
    },
    "track2_questions/05_fluid_scale": {
        "title": "流体-刚体耦合与规模性能最小实证（T2-5，S2g 独立预注册）",
        "report": EVID / "rsi_s2g/evidence/T2-5/pack/report.md",
        "script": REPO_ROOT / "orchestrator/track/fluid_study.py",
        "study": EVID / "rsi_s2g/evidence/T2-5/host/fluid_study.json",
        "sim_slug": "genesis", "min_version": "1.3.3",
        "frozen": ["track2:5"],
        "notes": ("numpy；genesis-world==1.3.3（SPH）；CPU 逐位可复现作科学比对，"
                  "GPU 只作跨后端门；判据常量内置于脚本（公开）；宿主隐藏变体参数"
                  "不入包；原始验收证据存闭源证据根。"),
    },
}
#: 阶段 1 T2-4 新答案（双审 PASS 后写；编号只增不覆旧包）。证据根由 CLI 注入，
#: 因此单独构造（不在 TRACK2 常量里写死时间戳路径）。
T24_NAME = "track2_questions/06_digital_twin_scaled"


def t24_spec(evidence_dir: "Path") -> dict:
    ev = Path(evidence_dir)
    return {
        "title": "数字孪生规模扩展（本地最大可行档实证 + 千台外推边界，T2-4）",
        "report": ev / "pack/report.md",
        "script": REPO_ROOT / "orchestrator/track/scaled_twin_study.py",
        "study": ev / "host/host_scaled_study.json",
        "sim_slug": "mujoco", "min_version": "3.15.0",
        "frozen": ["track2:4"],
        "notes": ("numpy；mujoco==3.15.0；预注册判据（EFF_FLOOR/MARGINAL_GAIN/REPS）"
                  "内置于脚本（公开）；千台仅 log-log 外推（extrapolated=true, "
                  "n_executed=0），不冒充实测；宿主隐藏变体参数不入包。"),
    }

VENDOR = ("lanes", "rubric", "statistics")
#: fail-closed 的隐藏真值标记（参数泄漏面）。
HIDDEN_PAT = re.compile(r"hidden[_\- ]?variant|ground[_\- ]?truth|secret", re.I)
#: 仅告警：``host_variant`` 文件名/通用说明不构成参数泄漏，但必须逐条人工过目
#: （Gazebo run_sample docstring 的 ``--world /path/to/host_variant.sdf`` 属此类）。
WARN_PAT = re.compile(r"host[_\- ]?variant", re.I)
IMPORT_REWRITES = (
    ("from orchestrator.rsi_r1 import rubric as R",
     "from _vendor import rubric as R"),
    ("from orchestrator.rsi_r1 import statistics as ST",
     "from _vendor import statistics as ST"),
    ("from orchestrator.rsi_r1.lanes import (", "from _vendor.lanes import ("),
)
FLUID_SPAWN_OLD = ('cmd = [sys.executable, "-m", "orchestrator.track.fluid_study", '
                   '"--scene",')
FLUID_SPAWN_NEW = ('cmd = [sys.executable, str(Path(__file__).resolve()), '
                   '"--scene",')


class BuildError(RuntimeError):
    pass


def _rewrite(text: str) -> str:
    for old, new in IMPORT_REWRITES:
        if old in text:
            text = text.replace(old, new)
    if FLUID_SPAWN_OLD in text:
        text = text.replace(FLUID_SPAWN_OLD, FLUID_SPAWN_NEW)
        old_cwd = "cwd=str(Path(__file__).resolve().parents[2])"
        if old_cwd in text:
            text = text.replace(old_cwd,
                                "cwd=str(Path(__file__).resolve().parent)")
    return text


def sentinel_scan(root: Path) -> "tuple[list[str], list[str]]":
    """隐藏面哨兵：hidden-variant/secret/ground-truth 即 fail；host-variant 仅告警。"""
    hits: "list[str]" = []
    warns: "list[str]" = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == MANIFEST_NAME:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for m in HIDDEN_PAT.finditer(text):
            line = text[:m.start()].count("\n") + 1
            hits.append(f"{path.relative_to(root)}:{line}: {m.group(0)}")
        for m in WARN_PAT.finditer(text):
            line = text[:m.start()].count("\n") + 1
            warns.append(f"{path.relative_to(root)}:{line}: {m.group(0)}")
    return hits, warns


def _strip_gazebo_hidden(root: Path) -> "list[str]":
    """剥离 T1-3 已泄露的宿主隐藏变体参数（expected.json hint + README §8）。"""
    notes: "list[str]" = []
    exp = root / "config/expected.json"
    doc = json.loads(exp.read_text(encoding="utf-8"))
    if "hidden_variant_hint" in doc:
        doc.pop("hidden_variant_hint")
        exp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        notes.append("expected.json: removed hidden_variant_hint")
    readme = root / "README.md"
    text = readme.read_text(encoding="utf-8")
    m = re.search(r"^## 8\. Running the host-style variant\n.*?(?=^## 9\.)",
                  text, re.S | re.M)
    if m:
        text = text[:m.start()] + (
            "## 8. Additional host-built worlds\n\n"
            "The runner also accepts `--world` / `--box`, so a host-built world\n"
            "file can be run without code changes:\n\n"
            "```bash\npython3 run_sample.py --world /path/to/world.sdf --box box\n```\n\n"
            "The same runner steps 12 000 iterations and reports `box_z_final`,\n"
            "`box_x_final` and `sim_time_s`; a cube still settles at roughly half\n"
            "its edge (≈0.05 m) above the ground plane.\n\n") + text[m.end():]
        readme.write_text(text, encoding="utf-8")
        notes.append("README.md: replaced §8 variant parameters with generic text")
    return notes


def _manifest_for(name: str, root: Path, **kw: Any) -> dict:
    doc = build_manifest(root, solution_id=name, **kw)
    (root / MANIFEST_NAME).write_text(_yaml_dump(doc), encoding="utf-8")
    try:
        load_manifest(root)
    except SolutionError as exc:  # pragma: no cover - 失败即停
        raise BuildError(f"resolver reject {name}: {exc}") from exc
    return doc


def build_one(name: str, spec: dict, out_root: Path) -> dict:
    """构造单个 Track-2 包（report + study 脚本 + study JSON + _vendor + manifest）。"""
    dst = out_root / name
    dst.mkdir(parents=True)
    shutil.copyfile(spec["report"], dst / "report.md")
    script_name = spec["script"].name
    (dst / script_name).write_text(
        _rewrite(spec["script"].read_text(encoding="utf-8")), encoding="utf-8")
    shutil.copyfile(spec["study"], dst / spec["study"].name)
    vdir = dst / "_vendor"
    vdir.mkdir()
    (vdir / "__init__.py").write_text(
        '"""Vendored pure-stdlib helpers for this solution package (RSI-S2h D-02)."""\n',
        encoding="utf-8")
    for mod in VENDOR:
        src = REPO_ROOT / f"orchestrator/rsi_r1/{mod}.py"
        (vdir / f"{mod}.py").write_text(
            _rewrite(src.read_text(encoding="utf-8")), encoding="utf-8")
    return _manifest_for(name, dst, title=spec["title"], entrypoint=script_name,
                         sim_slug=spec["sim_slug"], min_version=spec["min_version"],
                         frozen_inputs=spec["frozen"], notes=spec["notes"])


def build_all(out_root: Path) -> "dict[str, Any]":
    if out_root.exists():
        raise BuildError(f"staging 已存在，拒绝复用：{out_root}")
    out_root.mkdir(parents=True)
    report: "dict[str, Any]" = {"packages": {}, "stripped": {}}

    # --- Gazebo：整包拷贝 + 03→05 重编号 ---
    gz = out_root / "track1_tools/05_gazebo"
    shutil.copytree(GAZEBO_SRC, gz,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    report["stripped"]["track1_tools/05_gazebo"] = _strip_gazebo_hidden(gz)
    src_manifest = (GAZEBO_SRC / MANIFEST_NAME).read_text(encoding="utf-8")
    title = re.search(r"^title:\s*(.+)$", src_manifest, re.M).group(1).strip()
    doc = _manifest_for(
        "track1_tools/05_gazebo", gz, title=title,
        entrypoint="run_sample.py", sim_slug="gazebo", min_version="8.0.0",
        frozen_inputs=["track1:3"],
        notes=("Gazebo Harmonic 容器内无头步进；宿主隐藏变体参数不入包"
               "（S2h 剥离 hidden_variant_hint/README §8）。"))
    report["packages"]["track1_tools/05_gazebo"] = len(doc["files"])

    # --- 三个 Track-2 包 ---
    for name, spec in TRACK2.items():
        dst = out_root / name
        dst.mkdir(parents=True)
        shutil.copyfile(spec["report"], dst / "report.md")
        script_name = spec["script"].name
        (dst / script_name).write_text(
            _rewrite(spec["script"].read_text(encoding="utf-8")), encoding="utf-8")
        shutil.copyfile(spec["study"], dst / spec["study"].name)
        vdir = dst / "_vendor"
        vdir.mkdir()
        (vdir / "__init__.py").write_text(
            '"""Vendored pure-stdlib helpers for this solution package (RSI-S2h D-02)."""\n', encoding="utf-8")
        for mod in VENDOR:
            src = REPO_ROOT / f"orchestrator/rsi_r1/{mod}.py"
            (vdir / f"{mod}.py").write_text(
                _rewrite(src.read_text(encoding="utf-8")), encoding="utf-8")
        doc = _manifest_for(
            name, dst, title=spec["title"], entrypoint=script_name,
            sim_slug=spec["sim_slug"], min_version=spec["min_version"],
            frozen_inputs=spec["frozen"], notes=spec["notes"])
        report["packages"][name] = len(doc["files"])

    # --- 哨兵：全包复扫（manifest 除外；host_variant 仅告警并逐条入台账） ---
    report["warnings"] = {}
    for name in report["packages"]:
        hits, warns = sentinel_scan(out_root / name)
        if hits:
            raise BuildError(f"隐藏面哨兵命中 {name}: {hits[:5]}")
        if warns:
            report["warnings"][name] = warns
    return report


def apply_to_kb(staging: Path, *, kb_root: Path) -> "list[str]":
    applied: "list[str]" = []
    for name in ("track1_tools/05_gazebo", *TRACK2):
        src = staging / name
        track, slug = name.split("/")
        target = kb_root / "solutions" / track / slug
        if target.exists():
            raise BuildError(f"KB 目标已存在：{target}")
        shutil.copytree(src, target,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        load_manifest(target)
        applied.append(str(target))
    return applied


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2h KB 写回打包器（默认干跑）")
    ap.add_argument("--staging", required=True, help="staging 根（须不存在）")
    ap.add_argument("--kb-root", default=str(DEFAULT_KB_ROOT))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--only", default="", help="只构建指定 solution_id（如 T2-4 新答案）")
    ap.add_argument("--evidence-dir", default="", help="--only 用的证据根")
    ap.add_argument("--apply-only", action="store_true",
                    help="复用已建 staging，仅落 KB（先跑哨兵复扫）")
    args = ap.parse_args(argv)
    try:
        if args.only:
            spec = t24_spec(Path(args.evidence_dir)) if args.only == T24_NAME else None
            if spec is None:
                raise BuildError(f"--only 仅支持 {T24_NAME}，收到 {args.only}")
            out_root = Path(args.staging)
            if out_root.exists():
                raise BuildError(f"staging 已存在，拒绝复用：{out_root}")
            out_root.mkdir(parents=True)
            doc = build_one(args.only, spec, out_root)
            hits, warns = sentinel_scan(out_root / args.only)
            if hits:
                raise BuildError(f"隐藏面哨兵命中 {args.only}: {hits[:5]}")
            result: "dict[str, Any]" = {"ok": True, "packages": {args.only: len(doc["files"])},
                                        "staging": str(out_root)}
            if warns:
                result["warnings"] = {args.only: warns}
            if args.apply:
                track, slug = args.only.split("/")
                target = Path(args.kb_root) / "solutions" / track / slug
                if target.exists():
                    raise BuildError(f"KB 目标已存在：{target}")
                shutil.copytree(out_root / args.only, target,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                load_manifest(target)
                result["applied"] = [str(target)]
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.apply_only:
            report: "dict[str, Any]" = {"packages": {}, "stripped": {},
                                        "warnings": {}}
            for name in ("track1_tools/05_gazebo", *TRACK2):
                hits, warns = sentinel_scan(Path(args.staging) / name)
                if hits:
                    raise BuildError(f"隐藏面哨兵命中 {name}: {hits[:5]}")
                report["packages"][name] = len(
                    list((Path(args.staging) / name).rglob("*")))
                if warns:
                    report["warnings"][name] = warns
            report["applied"] = apply_to_kb(Path(args.staging),
                                            kb_root=Path(args.kb_root))
            print(json.dumps({"ok": True, **report}, ensure_ascii=False, indent=2))
            return 0
        report = build_all(Path(args.staging))
        if args.apply:
            report["applied"] = apply_to_kb(Path(args.staging),
                                            kb_root=Path(args.kb_root))
    except (BuildError, PackError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"ok": True, **report}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
