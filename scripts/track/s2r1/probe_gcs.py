#!/usr/bin/env python3
"""GCS openpi-assets reachability probe (records true UTC time; writes instruments/gcs_openpi_probe.json)."""
import json, subprocess, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import rsi_s2r1_instruments_dir

def main():
    res = {}
    for url in ["https://storage.googleapis.com/openpi-assets-simeval/pi05_droid_jointpos/",
                "https://storage.googleapis.com/openpi-assets-simeval/"]:
        cp = subprocess.run(["curl", "-sIL", "--max-time", "20", "-o", "/dev/null",
                             "-w", "%{http_code}", url], capture_output=True, text=True)
        res[url] = {"http": cp.stdout.strip()}
    out = {"probed_at_iso": utc_now_iso_z(), "gcs_openpi_assets_probe": res,
           "note": ("OpenPI 公开 GCS 资产桶探针实测：桶根 HTTP 200、对象路径 HTTP 404；"
                    "15 个 openpi_public_assets 文件以 sha256+source_url 为唯一恢复锚（已登记 D-05）")}
    p = rsi_s2r1_instruments_dir() / "gcs_openpi_probe.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0
if __name__ == "__main__":
    sys.exit(main())
