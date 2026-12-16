#!/usr/bin/env bash
# S2-E1 付费战役启动闸：precheck rc=0 + LOCK 冻结校验 + 双通道签名绑定
# engine_head，然后交给工程看门狗包装驱动。任何一项不过即拒跑。
set -euo pipefail
_here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_repo="$(cd "$_here/../../.." && pwd)"
cd "$_repo"
source scripts/00_env.sh >/dev/null 2>&1
py="${SIMPRAXIS_PYTHON:-/mnt/venvs/simpraxis/bin/python}"

"$py" scripts/track/s2e1/precheck_s2e1.py >/dev/null
"$py" scripts/track/s2e1/lock_s2e1.py --verify >/dev/null

"$py" - <<'PY'
import json, sys, hashlib
from pathlib import Path
from orchestrator.common.runtime_paths import rsi_s2e1_prereg_dir
p = Path(rsi_s2e1_prereg_dir()) / "signs.json"
lock_path = Path(rsi_s2e1_prereg_dir()) / "S2E1-PREREG-LOCK.json"
if not p.is_file():
    sys.exit("NO_LOCK_SIGNS")
lock = json.loads(lock_path.read_text(encoding="utf-8"))
doc = json.loads(p.read_text(encoding="utf-8"))
current = hashlib.sha256(lock_path.read_bytes()).hexdigest()
ok = [s for s in doc.get("signs", [])
      if s.get("verdict", "").startswith("APPROVE")
      and s.get("lock_sha256") == current
      and s.get("head") == lock.get("engine_head")]
channels = {s.get("channel") for s in ok}
if len(ok) < 2 or not {"A", "B"}.issubset(channels):
    sys.exit(f"LOCK_NOT_DOUBLE_SIGNED: {len(ok)} channels={channels}")
print(f"[s2e1] lock double-signed on engine_head {lock['engine_head']}")
PY

exec "$_repo/scripts/track/s2e1/watch_campaign.sh" s2e1-campaign -- \
    "$py" scripts/track/s2e1/run_campaign.py "$@"
