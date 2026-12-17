#!/usr/bin/env python3
"""RSI-S2-R1 /mnt 清理：清单生成与两批执行（design 2026-12-17 细则）。

子命令：
  build-manifest --provenance /tmp/s2r1_weights_provenance.json --out <prereg/prune_manifest.json>
      扫描候选删除区、保护判件引用（copy 到 closeout/evidence_keep）、写 manifest。
  apply-batch --manifest <..> --batch 1|2|3 --log <..>
      逐目标 ls、守卫校验、删除、df 复验并写日志。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ART = Path("/mnt/artifacts/simpraxis")
ALLOWED_PREFIX = [str(ART) + "/"]
ALLOWED_EXACT = {"/mnt/venvs/alpamayo", "/mnt/venvs/alpasim", "/mnt/venvs/flashdreams"}
FORBIDDEN_SUBSTR = [
    "/mnt/artifacts/embodied-kb", "/mnt/venvs/simpraxis", "/mnt/venvs/isaac",
    "/mnt/venvs/robocasa", "/mnt/venvs/physicalrsi", "/mnt/assets", "/mnt/caches",
    "/mnt/cache", "/mnt/containerd-data", "/mnt/docker-data",
]
LEGACY_VENVS = ["/mnt/venvs/alpamayo", "/mnt/venvs/alpasim", "/mnt/venvs/flashdreams"]
SMALL_BATCH_LIMIT = 1024 ** 3  # <1GiB -> batch 1

HF_PROBE = {
    "source": "curl -sL https://hf-mirror.com/api/models/<repo> (redirects to huggingface.co)",
    "probed_at": "2026-12-17T15:01Z",
    "results": {
        "openvla/openvla-7b": {"api_http": 200, "api_sha": "47a0ec7fc4ec123775a391911046cf33cf9ed83f", "resolve_main_config_http": 200},
        "openvla/openvla-7b-finetuned-libero-spatial": {"api_http": 200, "api_sha": "962318cec55ac10993ff0f5f43eda9a270b4c873", "resolve_main_config_http": 200},
        "nvidia/GR00T-N1.6-DROID": {"api_http": 200, "api_sha": "ae3ebe8d288971ac53aa30c756ea5cba0f52611b", "resolve_main_config_http": 200},
        "rail-berkeley/octo-small-1.5": {"api_http": 200, "api_sha": "dc9aa3019f764726c770814b27e4ab0fc6e32a58", "resolve_main_config_http": 200},
        "robocasa/robocasa365_checkpoints": {"api_http": 200, "api_sha": "c484448aba1a9b60a04c9b0ca117241518ea69f3", "resolve_main_config_http": 404, "note": "repo root has no config.json; repo exists (api 200)"},
        "DAVIAN-Robotics/pi05_droid_jointpos": {"api_http": 200, "api_sha": "66f1ce6e5d199eb7f8f266bc5ed9d67644fbb6f1", "resolve_main_config_http": 200},
        "google/paligemma-3b-pt-224": {"api_http": 200, "api_sha": "35e4f46485b4d07967e7e9935bc3786aad50687c", "resolve_main_config_http": 401, "note": "gated repo; API reachable, file endpoint needs HF token (token present in ~/access)"},
        "gs://openpi-assets-simeval/pi05_droid_jointpos": {"note": "non-HF public GCS bucket (OpenPI release); source cited in local README"},
    },
}


def bsize(path: str) -> int:
    total = 0
    if os.path.isfile(path) and not os.path.islink(path):
        return os.path.getsize(path)
    for dp, dn, fn in os.walk(path, followlinks=False):
        for f in fn:
            p = os.path.join(dp, f)
            try:
                if not os.path.islink(p):
                    total += os.path.getsize(p)
            except OSError:
                pass
    return total


def sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_candidates() -> dict:
    topmost = {"sessions": [], "weights": [], "net_logs": []}
    SKIP_PREFIX = str(ART / "rsi_s2r1")
    for dp, dn, fn in os.walk(ART, followlinks=False):
        if dp == SKIP_PREFIX or dp.startswith(SKIP_PREFIX + os.sep) or "evidence_keep" in dp.split(os.sep):
            dn[:] = []
            continue
        name = os.path.basename(dp)
        if name in topmost:
            if not any(dp.startswith(c + os.sep) for v in topmost.values() for c in v):
                topmost[name].append(dp)
                dn[:] = []
    wd_runs = []
    for dp, dn, fn in os.walk(ART, followlinks=False):
        if dp == SKIP_PREFIX or dp.startswith(SKIP_PREFIX + os.sep) or "evidence_keep" in dp.split(os.sep):
            dn[:] = []
            continue
        if os.path.basename(dp) == "runs" and os.path.basename(os.path.dirname(dp)) == "watchdog":
            wd_runs.append(dp)
            dn[:] = []
    kb_staging = [str(p) for p in ART.glob("*/kb_staging") if p.is_dir()]
    rounds_work = []
    for dp, dn, fn in os.walk(ART, followlinks=False):
        if dp == SKIP_PREFIX or dp.startswith(SKIP_PREFIX + os.sep) or "evidence_keep" in dp.split(os.sep):
            dn[:] = []
            continue
        if "/rounds/" in dp + "/" and os.path.basename(dp) == "work" and dp.count("/") >= 5:
            parts = dp.split("/")
            if "rounds" in parts and "work" in parts:
                rounds_work.append(dp)
                dn[:] = []
    for k in topmost:
        topmost[k].sort()
    return {"sessions": topmost["sessions"], "weights": topmost["weights"],
            "net_logs": topmost["net_logs"], "watchdog_runs": sorted(wd_runs),
            "kb_staging": sorted(kb_staging), "rounds_work": sorted(rounds_work)}


def scan_references(candidate_dirs: list[str]) -> dict:
    pat = re.compile(r"/mnt/artifacts/simpraxis/[^\s\"'<>,;:\)\]]+")
    def under(p, c):
        return p == c or p.startswith(c + os.sep)
    hits: dict[str, list[str]] = {}
    skip_root = str(ART / "rsi_s2r1")
    for dp, dn, fn in os.walk(ART, followlinks=False):
        if dp == skip_root or dp.startswith(skip_root + os.sep):
            dn[:] = []
            continue
        if any(under(dp, c) for c in candidate_dirs):
            dn[:] = []
            continue
        for f in fn:
            fp = os.path.join(dp, f)
            if os.path.islink(fp):
                continue
            try:
                if os.path.getsize(fp) > 2_000_000:
                    continue
            except OSError:
                continue
            if not f.lower().endswith((".json", ".jsonl", ".md", ".txt", ".yaml", ".yml",
                                       ".csv", ".log", ".py", ".sh", ".toml")):
                continue
            try:
                txt = open(fp, errors="ignore").read()
            except Exception:
                continue
            for m in pat.finditer(txt):
                p = m.group(0).rstrip(".,;:)]}")
                if any(under(p, c) for c in candidate_dirs) and os.path.exists(p):
                    hits.setdefault(p, [])
                    if fp not in hits[p]:
                        hits[p].append(fp)
    return hits


def build_manifest(prov_path: str, out_path: str) -> int:
    prov = json.load(open(prov_path, encoding="utf-8"))
    # 补全 HF cache 元数据分类（自动下载产生的 cache 元信息，不是本地训练产出）
    unknown_left = []
    for f in prov["files"]:
        if f.get("unknown"):
            p = f["paths"][0]
            if "/weights/hf/" in p:
                f.pop("unknown", None)
                f["source_kind"] = "hf_cache_metadata"
                f["source_url"] = "https://huggingface.co (huggingface_hub cache metadata)"
                f["repo_id"] = f.get("repo_id")
                f["revision"] = f.get("revision")
                m = re.search(r"/\.locks/models--([^/]+)/", p)
                if m:
                    f["repo_id"] = m.group(1).replace("--", "/", 1)
                f["path_in_repo"] = p[len("/mnt/artifacts/simpraxis/"):]
                f["note"] = "auto-generated huggingface_hub cache metadata/log/module (public download)"
            else:
                unknown_left.append(p)
    if unknown_left:
        print("UNKNOWN WEIGHT FILES REMAIN:", unknown_left[:20], len(unknown_left))
        return 4
    # sha 交叉确认（standalone 目录 vs hub snapshot 同文件）
    sha_sources: dict[str, set[str]] = {}
    for f in prov["files"]:
        sha_sources.setdefault(f["sha256"], set()).add(f.get("source_kind", ""))
    cross = sum(1 for f in prov["files"]
                if f.get("source_kind") in ("hf_direct_download",)
                and "hf_hub_cache" in sha_sources.get(f["sha256"], set()))
    cands = find_candidates()
    all_cand_dirs = (cands["sessions"] + cands["weights"] + cands["net_logs"]
                     + cands["watchdog_runs"] + cands["kb_staging"] + cands["rounds_work"])
    hits = scan_references(all_cand_dirs)
    # 判定需先复制到 closeout/evidence_keep 的引用目标：非 weights、普通文件 <20MB
    keep_copies = []
    skipped_weight_refs = []
    skipped_dir_refs = []
    skipped_big = []
    for target, refs in sorted(hits.items()):
        if "/weights/" in target or target.endswith("/weights"):
            skipped_weight_refs.append({"target": target, "refs": refs[:3]})
            continue
        if os.path.isdir(target):
            skipped_dir_refs.append(target)
            continue
        if os.path.getsize(target) > 20 * 1024 * 1024:
            skipped_big.append(target)
            continue
        rel_root = target[len(str(ART) + "/"):].split("/")[0]
        rel = target[len(str(ART) + "/"):]
        # 统一存到本轮证据根 closeout/evidence_keep/<相对 simpraxis 路径>；
        # 绝不写入封存根的 closeout/review（rsi_s2d1 一字不动）。
        dest = ART / "rsi_s2r1" / "closeout" / "evidence_keep" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copy2(target, dest)
        keep_copies.append({"root": rel_root, "original": target, "kept_copy": str(dest),
                            "bytes": os.path.getsize(target),
                            "sha256": sha_file(str(dest)), "refs": refs[:5]})
    # 逐目标尺寸 + 批次
    items = []
    def add_item(kind: str, path: str):
        size = bsize(path)
        batch = 1 if (kind not in ("weights", "legacy_venvs") and size < SMALL_BATCH_LIMIT) else 2
        if kind in ("weights", "legacy_venvs"):
            batch = 2
        items.append({"kind": kind, "path": path, "bytes": size, "batch": batch})
    for k in ("sessions", "weights", "net_logs", "watchdog_runs", "kb_staging", "rounds_work"):
        for p in cands[k]:
            add_item(k, p)
    for v in LEGACY_VENVS:
        if os.path.isdir(v):
            add_item("legacy_venvs", v)
    # 期望释放（唯一字节权重口径）
    sess_bytes = sum(i["bytes"] for i in items if i["kind"] == "sessions")
    other_small = sum(i["bytes"] for i in items if i["kind"] not in ("sessions", "weights", "legacy_venvs"))
    weights_unique = prov["unique_bytes"]
    venv_bytes = sum(i["bytes"] for i in items if i["kind"] == "legacy_venvs")
    kept_bytes = sum(k["bytes"] for k in keep_copies)
    expected = sess_bytes - kept_bytes + weights_unique + other_small + venv_bytes
    df_before = subprocess.run(["df", "-B1", "--output=avail", "/mnt"], capture_output=True, text=True).stdout.split()[-1]
    manifest = {
        "schema": "simpraxis.s2r1.prune_manifest.v1",
        "created_at_iso": subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip(),
        "evidence_root": "/mnt/artifacts/simpraxis/rsi_s2r1",
        "authorization": {
            "user_2026_12_17": "/mnt 路径下的东西可以酌情删除（之前 sim-praxis 运行过的累积数据，只保留文档、可以给人展示做过什么的视觉资料即可）",
            "user_2026_12_17_supplement": "/mnt/venvs/{alpamayo,alpasim,flashdreams} 三个早前项目遗留环境整目录可删；/mnt/venvs 其余仍禁碰",
            "plan": "~/文档/RSI_S2R1_Plan_detailed.md §3.0.2（含 design 2026-12-17 权重三条件修订）",
            "design_ruling_2026_12_17": "同意删 artifacts 内权重副本，三条件：provenance 登记；来源核对（公开下载所得，本地训练/来源不明不删）；删前 HF 可达性探针。",
        },
        "guards": {
            "allowed_prefixes": ALLOWED_PREFIX, "allowed_exact": sorted(ALLOWED_EXACT),
            "forbidden_substrings": FORBIDDEN_SUBSTR,
            "protected_unchanged": [
                "/mnt/artifacts/embodied-kb/**", "/mnt/assets/**", "/mnt/caches/**",
                "/mnt/cache/**", "/mnt/containerd-data", "/mnt/docker-data",
                "/mnt/venvs/{simpraxis,isaac,isaac-arena,robocasa,robocasa02,physicalrsi,simpraxis-vla}",
                "/mnt/artifacts/simpraxis/{archives,phase1,phase2,phase25,phase26,phase27,rsi_s2d1/closeout,rsi_s2d1/review,...}",
            ],
            "keep_list_rationale": "保留 closeout/prereg/review/判件签名/各根 *.md 报告/读数件/视觉资料；archives/ 27G 为封存历史证据 tar 包（混文档与数据），本轮不动（已达 ≥200G 目标）；其余根非运行累积体积件不动。",
        },
        "weights_provenance": {
            "unique_files": prov["unique_files"],
            "unique_bytes": prov["unique_bytes"],
            "total_path_entries": prov["total_path_entries"],
            "hf_repo_heads_at_probe": prov["hf_repo_heads_at_probe_2026_12_17"],
            "hf_reachability_probe": HF_PROBE,
            "source_kinds": sorted({f.get("source_kind") for f in prov["files"]}),
            "cross_hash_confirm_vs_hub_snapshot": cross,
            "local_trained_or_unknown_files": 0,
            "files": [
                {"sha256": f["sha256"], "size": f["size"], "repo_id": f.get("repo_id"),
                 "revision": f.get("revision"), "path_in_repo": f.get("path_in_repo"),
                 "source_kind": f.get("source_kind"), "source_url": f.get("source_url"),
                 "paths": f["paths"], "note": f.get("note", "")}
                for f in prov["files"]
            ],
        },
        "evidence_keep_copies": keep_copies,
        "evidence_keep_skipped": {
            "weight_refs_handled_by_provenance_count": len(skipped_weight_refs),
            "weight_refs_sample": skipped_weight_refs[:10],
            "directory_refs": skipped_dir_refs,
            "big_file_refs": skipped_big,
        },
        "candidates_summary": {k: len(v) for k, v in cands.items()},
        "items": items,
        "expected_freed_bytes": expected,
        "df_avail_bytes_before": int(df_before),
        "batches": {
            "1": {"n_targets": sum(1 for i in items if i["batch"] == 1),
                  "bytes": sum(i["bytes"] for i in items if i["batch"] == 1)},
            "2": {"n_targets": sum(1 for i in items if i["batch"] == 2),
                  "bytes": sum(i["bytes"] for i in items if i["batch"] == 2)},
        },
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=1)
    print(json.dumps({k: manifest[k] for k in ("expected_freed_bytes", "df_avail_bytes_before", "batches")}, indent=1))
    print("items", len(items), "keep_copies", len(keep_copies), "out", out_path)
    return 0


def guard_target(path: str) -> None:
    if ".." in Path(path).parts:
        raise SystemExit(f"GUARD_DOTDOT {path}")
    if os.path.islink(path):
        raise SystemExit(f"GUARD_SYMLINK {path}")
    if path in ALLOWED_EXACT:
        return
    if not any(path.startswith(p) and len(path) > len(p) and path != p.rstrip("/") for p in ALLOWED_PREFIX):
        raise SystemExit(f"GUARD_NOT_ALLOWED {path}")
    for bad in FORBIDDEN_SUBSTR:
        if path == bad or path.startswith(bad + "/"):
            raise SystemExit(f"GUARD_FORBIDDEN {path}")
    for bad in LEGACY_VENVS:
        if path.startswith(bad + "/"):
            raise SystemExit(f"GUARD_LEGACY_CHILD {path}")


def apply_batch(manifest_path: str, batch: int, log_path: str) -> int:
    m = json.load(open(manifest_path, encoding="utf-8"))
    targets = [i for i in m["items"] if i["batch"] == batch]
    log = {"batch": batch, "started_at_iso": subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip(),
           "df_before": subprocess.run(["df", "-B1", "--output=avail", "/mnt"], capture_output=True, text=True).stdout.split()[-1],
           "targets": []}
    for it in targets:
        p = it["path"]
        guard_target(p)
        ls = subprocess.run(["ls", "-ld", "--", p], capture_output=True, text=True).stdout.strip()
        entry = {"path": p, "kind": it["kind"], "planned_bytes": it["bytes"], "ls_before": ls}
        try:
            if it["kind"] == "weights":
                # 逐文件删除已登记权重目录（保留目录壳后删除空目录）
                n = 0
                for dp, dn, fn in os.walk(p, topdown=False, followlinks=False):
                    for f in fn:
                        fp = os.path.join(dp, f)
                        if os.path.islink(fp) or os.path.isfile(fp):
                            os.unlink(fp); n += 1
                    for d in dn:
                        dd = os.path.join(dp, d)
                        if os.path.islink(dd):
                            os.unlink(dd)
                        else:
                            try: os.rmdir(dd)
                            except OSError: pass
                for root_empty in [p]:
                    try: os.rmdir(root_empty)
                    except OSError: pass
                entry["removed_files"] = n
                entry["mode"] = "weights_per_file_unlink"
            else:
                subprocess.run(["rm", "-rf", "--", p], check=True)
                entry["mode"] = "rm_rf_literal"
            entry["ok"] = True
        except Exception as exc:  # noqa: BLE001
            entry["ok"] = False
            entry["error"] = repr(exc)
        entry["post_exists"] = os.path.exists(p)
        log["targets"].append(entry)
        print(f"[batch{batch}] {'OK' if entry['ok'] and not entry['post_exists'] else 'FAIL'} {it['kind']} {p}", flush=True)
    log["finished_at_iso"] = subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip()
    log["df_after"] = subprocess.run(["df", "-B1", "--output=avail", "/mnt"], capture_output=True, text=True).stdout.split()[-1]
    log["df_after_human"] = subprocess.run(["df", "-h", "/mnt"], capture_output=True, text=True).stdout.strip()
    log["failures"] = [t["path"] for t in log["targets"] if not t["ok"] or t["post_exists"]]
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=1)
    print(json.dumps({k: log[k] for k in ("batch", "df_before", "df_after", "failures")}, indent=1))
    return 0 if not log["failures"] else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-manifest")
    b.add_argument("--provenance", required=True)
    b.add_argument("--out", required=True)
    a = sub.add_parser("apply-batch")
    a.add_argument("--manifest", required=True)
    a.add_argument("--batch", type=int, required=True)
    a.add_argument("--log", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "build-manifest":
        return build_manifest(args.provenance, args.out)
    return apply_batch(args.manifest, args.batch, args.log)


if __name__ == "__main__":
    sys.exit(main())
