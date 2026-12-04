#!/usr/bin/env python3
"""RoboCasa v1.0 资产全量下载/校验/解包（安装专题，2026-12-04）。

用户 2026-12-04 指示：本专题取消下载包体积与下载墙钟限制，/mnt 空间允许即继续；
但包版本冲突须解决。本脚本只做资产面，不做 pip 安装。

资产真值（2026-12-04 实测 HF API，均为公开 dataset，匿名访问）：
- ``robocasa/robocasa-assets``：fixtures 227,181,940 / textures 543,180,421 /
  objaverse 2,163,884,721 / aigen_objs 5,773,223,039 / generative_textures 1,184,675,536
- ``nvidia/PhysicalAI-Kitchen-Assets``：fixtures_lightwheel 17 zip 529,611,857 /
  objects_lightwheel 69 zip 791,492,986

做法：Range 分段并行下载（每段 64 MiB，断点续传、sha256=LFS oid 校验），拼接后
zip 解包到 robocasa 包内 ``models/assets``。已完整的 zip 直接复用；已存在且校验通过的
解包目录可跳过。所有进度行同时是看门狗心跳。

用法：
  /mnt/venvs/simpraxis/bin/python scripts/track/items/robocasa/fetch_assets.py --list
  .../fetch_assets.py --only objaverse,objects_lightwheel --concurrency 8
  .../fetch_assets.py            # 全量（下载+校验+解包）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

HF_ENDPOINT = os.environ.get("SIMPRAXIS_HF_ENDPOINT", "https://hf-mirror.com")
ASSETS_DL = Path("/mnt/assets/simpraxis/robocasa/assets_dl")
ROBOCASA_PKG = Path("/mnt/assets/simpraxis/robocasa/robocasa/robocasa")
ASSETS_DIR = ROBOCASA_PKG / "models" / "assets"

ROBOCASA_REPO = "robocasa/robocasa-assets"
LW_REPO = "nvidia/PhysicalAI-Kitchen-Assets"

#: robocasa-assets 顶层文件 -> 解包目标（zip 内根目录即目标子目录名）。
#: 物体类须落在 models/assets/objects/ 下（kitchen_object_utils 以 objaverse/…、
#: aigen_objs/… 为 BASE_ASSET_ZOO_PATH 相对路径）；fixtures/textures 落 models/assets。
TOP_FILES = {
    "fixtures.zip": "assets",
    "textures.zip": "assets",
    "generative_textures.zip": "assets",
    "objaverse.zip": "objects",
    "aigen_objs.zip": "objects",
}
#: LW 两个分组：目标解包目录与去重名
LW_GROUPS = ("fixtures_lightwheel", "objects_lightwheel")

PART_SIZE = 64 * 1024 * 1024
TIMEOUT = 60
RETRIES = 6


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def api_tree(repo: str, path: str = "") -> list[dict]:
    url = f"{HF_ENDPOINT}/api/datasets/{repo}/tree/main{path}"
    last = None
    for i in range(RETRIES):
        try:
            r = requests.get(url, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, list):
                return data
            last = RuntimeError(f"unexpected api payload: {type(data)}")
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(min(60, 2 ** i))
    raise RuntimeError(f"HF API failed for {repo}{path}: {last}")


def build_manifest() -> list[dict]:
    """返回 [{repo, path, name, size, sha256, dest_zip, extract_to}]。"""
    man: list[dict] = []
    top = {x["path"]: x for x in api_tree(ROBOCASA_REPO)}
    for fn, where in TOP_FILES.items():
        x = top.get(fn)
        if x is None:
            raise RuntimeError(f"HF 清单缺 {fn}")
        target = ASSETS_DIR if where == "assets" else ASSETS_DIR / "objects"
        man.append(dict(repo=ROBOCASA_REPO, path=fn, name=fn, size=int(x["size"]),
                        sha256=(x.get("lfs") or {}).get("oid", ""),
                        dest_zip=ASSETS_DL / fn, extract_to=target))
    for group in LW_GROUPS:
        rows = [x for x in api_tree(LW_REPO, f"/{group}") if x["path"].endswith(".zip")]
        if not rows:
            raise RuntimeError(f"HF 清单缺 {group}")
        for x in rows:
            name = x["path"].rsplit("/", 1)[-1]
            man.append(dict(repo=LW_REPO, path=x["path"], name=name, size=int(x["size"]),
                            sha256=(x.get("lfs") or {}).get("oid", ""),
                            dest_zip=ASSETS_DL / "lw" / group / name, extract_to=None,
                            group=group))
    return man


def _resolve_url(repo: str, path: str) -> str:
    return f"{HF_ENDPOINT}/datasets/{repo}/resolve/main/{path}"


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_part(url: str, part: Path, start: int, end: int) -> None:
    """把 [start,end] 区间写入 part（若已存在则从现有长度续传）。区间为闭区间。"""
    want = end - start + 1
    for attempt in range(RETRIES):
        have = part.stat().st_size if part.exists() else 0
        if have == want:
            return
        if have > want:
            part.unlink()
            have = 0
        headers = {"Range": f"bytes={start + have}-{end}"}
        try:
            with requests.get(url, headers=headers, stream=True, timeout=TIMEOUT) as r:
                if r.status_code == 206:
                    with part.open("ab") as f:
                        for chunk in r.iter_content(8 * 1024 * 1024):
                            if chunk:
                                f.write(chunk)
                elif r.status_code == 200:
                    # 服务端忽略 Range：本脚本依赖分段续传，直接判失败（镜像实测支持 206）
                    raise RuntimeError("server ignored Range (HTTP 200)")
                else:
                    raise RuntimeError(f"HTTP {r.status_code}")
        except Exception:  # noqa: BLE001
            time.sleep(min(30, 2 ** attempt))
            continue
        if part.exists() and part.stat().st_size == want:
            return
    raise RuntimeError(f"part 下载失败: {part.name} ({start}-{end})")


def download(entry: dict, concurrency: int) -> Path:
    dest: Path = entry["dest_zip"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size == entry["size"]:
        if not entry["sha256"] or _sha256_file(dest) == entry["sha256"]:
            log(f"SKIP 已完整 {entry['name']} ({entry['size']} B)")
            return dest
        log(f"REDO 校验不符 {entry['name']}")
        dest.unlink()
    parts_dir = dest.with_name(dest.name + ".parts")
    parts_dir.mkdir(parents=True, exist_ok=True)
    url = _resolve_url(entry["repo"], entry["path"])
    size = entry["size"]
    jobs = []
    for i, start in enumerate(range(0, size, PART_SIZE)):
        end = min(size - 1, start + PART_SIZE - 1)
        jobs.append((parts_dir / f"p{i:03d}", start, end))
    done_before = sum(1 for p, s, e in jobs if p.exists() and p.stat().st_size == e - s + 1)
    log(f"DL   {entry['name']} {size/1e9:.2f} GB，{len(jobs)} 段（已完成 {done_before}）")
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        futs = {ex.submit(_download_part, url, p, s, e): (p, s, e) for p, s, e in jobs}
        done = done_before
        for fut in as_completed(futs):
            fut.result()
            done += 1
            if done % 5 == 0 or done == len(jobs):
                el = time.time() - t0
                log(f"     {entry['name']}: {done}/{len(jobs)} 段，{el:.0f}s")
    tmp = dest.with_name(dest.name + ".tmp")
    h = hashlib.sha256()
    with tmp.open("wb") as out:
        for p, _s, _e in jobs:
            with p.open("rb") as f:
                for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
                    out.write(chunk)
                    h.update(chunk)
    got = h.hexdigest()
    if entry["sha256"] and got != entry["sha256"]:
        tmp.unlink()
        raise RuntimeError(f"sha256 不符 {entry['name']}: {got} != {entry['sha256']}")
    tmp.replace(dest)
    for p, _s, _e in jobs:
        p.unlink()
    try:
        parts_dir.rmdir()
    except OSError:
        pass
    log(f"DONE {entry['name']} 校验通过 sha256={got[:12]}…")
    return dest


def _safe_top(zf, names) -> set[str]:
    tops = set()
    for n in names:
        p = Path(n)
        if p.is_absolute() or ".." in p.parts:
            raise RuntimeError(f"zip 路径逃逸: {n}")
        if p.parts:
            tops.add(p.parts[0])
    return tops


def extract(entry: dict) -> None:
    import zipfile
    zip_path: Path = entry["dest_zip"]
    if entry.get("group") == "fixtures_lightwheel":
        target = ASSETS_DIR / "fixtures"
    elif entry.get("group") == "objects_lightwheel":
        target = ASSETS_DIR / "objects" / "lightwheel"
    else:
        target = entry["extract_to"]
    assert target is not None
    with zipfile.ZipFile(zip_path) as zf:
        tops = _safe_top(zf, zf.namelist())
        # objects_lightwheel 的 zip 根多为 <category>/；若根已是 lightwheel 则上提一层
        if entry.get("group") == "objects_lightwheel" and tops == {"lightwheel"}:
            target = ASSETS_DIR / "objects"
        target.mkdir(parents=True, exist_ok=True)
        zf.extractall(target)
    log(f"EXTR {entry['name']} -> {target}")


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", default="", help="逗号分隔的子串过滤（匹配 path）")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--no-extract", action="store_true")
    args = ap.parse_args(argv)
    man = build_manifest()
    if args.only:
        keys = [k.strip() for k in args.only.split(",") if k.strip()]
        man = [e for e in man if any(k in e["path"] for k in keys)]
    if args.list:
        for e in man:
            state = "have" if e["dest_zip"].exists() and e["dest_zip"].stat().st_size == e["size"] else "need"
            print(f"{state}\t{e['repo']}\t{e['path']}\t{e['size']}")
        return 0
    for e in man:
        download(e, args.concurrency)
        if not args.no_extract:
            extract(e)
    log("ALL DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
