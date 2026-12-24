"""F3：`claude -p` text 模式的产品级 watch-loop（离线纯产品层，不导入旧 watched 模块）。

* silence 不再仅凭 stdout/stderr 的 log mtime 判定真实卡死；
* liveness = 运行心跳新鲜 或 代理请求日志新鲜（代理活性）；
* SILENCE 只告警留证，不退出 watch-loop；只有真实死亡或正常结束才退出。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

EXIT_OK = 0
EXIT_DEATH = 3
EXIT_PENDING = 5
DEFAULT_HEARTBEAT_TIMEOUT_S = 50.0  # 3*15+5，与既有 watched 常量同义
DEFAULT_VANISH_GRACE_S = 2.0


@dataclasses.dataclass
class TextSnapshot:
    taken_iso: str = ""
    pid: "int | None" = None
    pid_alive: "bool | None" = None
    exit_code: "int | None" = None
    heartbeat_age_s: "float | None" = None
    newest_log_age_s: "float | None" = None
    failure_hits: list = dataclasses.field(default_factory=list)
    success_marker: bool = False
    start_age_s: float = 0.0
    silence_s: float = 600.0


@dataclasses.dataclass
class TextVerdict:
    status: str
    reason: str = ""
    detail: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class TextWatchConfig:
    run_dir: Path
    watchdog_root: Path
    silence_s: float = 600.0
    poll_s: float = 30.0
    max_ticks: "int | None" = None
    heartbeat_timeout_s: float = DEFAULT_HEARTBEAT_TIMEOUT_S
    vanish_grace_s: float = DEFAULT_VANISH_GRACE_S
    alerts_path: "Path | None" = None
    triage_root: "Path | None" = None


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _age_s(path: "Path | None", now: float | None = None) -> "float | None":
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    return max(0.0, (now if now is not None else time.time()) - st.st_mtime)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _tail_text(path: Path, limit: int = 65536) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return data[-limit:].decode("utf-8", errors="replace")


def take_text_snapshot(cfg: TextWatchConfig, now: float | None = None) -> TextSnapshot:
    now = now if now is not None else time.time()
    rd = Path(cfg.run_dir)
    pid = None
    pid_alive = None
    try:
        pid = int((rd / "pid").read_text().strip())
        pid_alive = _pid_alive(pid)
    except (OSError, ValueError):
        pass
    exit_code = None
    try:
        exit_code = int((rd / "exit_code").read_text().strip())
    except (OSError, ValueError):
        pass
    start_age = 0.0
    try:
        start_epoch = time.mktime(time.strptime(
            (rd / "start_iso").read_text().strip(), "%Y-%m-%dT%H:%M:%SZ")) \
            - time.timezone
        start_age = max(0.0, now - start_epoch)
    except (OSError, ValueError, OverflowError):
        pass
    hb_age = _age_s(rd / "heartbeat", now)
    ages = [a for name in ("stdout", "stderr")
            if (a := _age_s(rd / name, now)) is not None]
    newest_log_age = min(ages) if ages else None
    stderr_txt = _tail_text(rd / "stderr")
    failure_hits = []
    if re.search(r"Traceback \(most recent call last\)|Segmentation fault|"
                 r"OutOfMemory|SIGKILL", stderr_txt):
        failure_hits.append({"pattern": "crash_signature", "line_no": 1})
    return TextSnapshot(
        taken_iso=_now_iso(), pid=pid, pid_alive=pid_alive,
        exit_code=exit_code, heartbeat_age_s=hb_age,
        newest_log_age_s=newest_log_age, failure_hits=failure_hits,
        success_marker=bool((rd / "success_marker").exists()),
        start_age_s=start_age, silence_s=float(cfg.silence_s))


def evaluate_text_verdict(snapshot: Any, *, proxy_log: "str | Path | None",
                          silence_s: float,
                          heartbeat_timeout_s: float,
                          now: float | None = None
                          ) -> "tuple[TextVerdict, dict[str, Any]]":
    """返回 (verdict, liveness 证据)；text 模式下 SILENCE 永不作为退出判据。"""
    exit_code = getattr(snapshot, "exit_code", None)
    pid_alive = getattr(snapshot, "pid_alive", None)
    hb_age = getattr(snapshot, "heartbeat_age_s", None)
    log_age = getattr(snapshot, "newest_log_age_s", None)
    if log_age is None:
        log_age = getattr(snapshot, "start_age_s", 0.0)
    failure_hits = getattr(snapshot, "failure_hits", None) or []
    if exit_code == 0:
        raw = TextVerdict("SUCCESS", "rc0")
    elif failure_hits:
        raw = TextVerdict("DEATH", "failure_keyword")
    elif exit_code is not None and exit_code != 0:
        raw = TextVerdict("DEATH", "exit_code", {"exit_code": exit_code})
    elif pid_alive is False and exit_code is None:
        raw = TextVerdict("DEATH", "process_vanished")
    elif hb_age is not None and hb_age > heartbeat_timeout_s:
        raw = TextVerdict("DEATH", "heartbeat_timeout",
                          {"heartbeat_age_s": round(hb_age, 1)})
    elif log_age is not None and log_age > silence_s:
        raw = TextVerdict("SILENCE", "log_mtime_stale",
                          {"log_age_s": round(float(log_age), 1)})
    else:
        raw = TextVerdict("PENDING")
    hb_fresh = bool(hb_age is not None and hb_age <= heartbeat_timeout_s)
    p_age = _age_s(Path(proxy_log) if proxy_log else None, now)
    proxy_fresh = bool(p_age is not None and p_age <= silence_s)
    live = {
        "heartbeat_age_s": hb_age,
        "heartbeat_fresh": hb_fresh,
        "proxy_age_s": p_age,
        "proxy_fresh": proxy_fresh,
        "raw_status": raw.status,
        "raw_reason": raw.reason,
    }
    if raw.status == "SILENCE":
        if hb_fresh or proxy_fresh:
            return TextVerdict("PENDING", "text_liveness_active", live), live
        return TextVerdict("PENDING", "text_silence_no_exit",
                           {**live, "silence_reason": raw.reason}), live
    return raw, live


def _write_alert(cfg: TextWatchConfig, snap: Any, verdict: TextVerdict,
                 *, kind: str) -> None:
    ts = _now_iso()
    alerts = cfg.alerts_path or (cfg.watchdog_root / "alerts.jsonl")
    triage_root = cfg.triage_root or (cfg.watchdog_root / "triage_bundles")
    alerts.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    bundle = triage_root / (
        f"{cfg.run_dir.name}-{ts.replace(':', '').replace('-', '')}-"
        f"{os.getpid()}-{uuid.uuid4().hex[:6]}")
    try:
        bundle.mkdir(parents=True, exist_ok=True, mode=0o700)
        snap_dict = dataclasses.asdict(snap) if dataclasses.is_dataclass(snap) \
            else {k: getattr(snap, k, None) for k in (
                "pid", "pid_alive", "exit_code", "heartbeat_age_s",
                "newest_log_age_s", "start_age_s")}
        (bundle / "snapshot.json").write_text(
            json.dumps({"snapshot": snap_dict, "verdict": dataclasses.asdict(
                verdict) if dataclasses.is_dataclass(verdict) else str(verdict)},
                ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
        (bundle / "log_tails.txt").write_text(
            "===== stdout tail =====\n" + _tail_text(cfg.run_dir / "stdout") +
            "\n===== stderr tail =====\n" + _tail_text(cfg.run_dir / "stderr") +
            "\n", encoding="utf-8")
        for f in bundle.iterdir():
            f.chmod(0o600)
    except OSError:
        pass
    record = {
        "schema": "simpraxis.product.text_watch_alert.v1", "ts": ts,
        "kind": kind, "run_name": cfg.run_dir.name,
        "run_dir": str(cfg.run_dir), "reason": verdict.reason,
        "detail": verdict.detail, "pid": getattr(snap, "pid", None),
        "exit_code": getattr(snap, "exit_code", None),
        "heartbeat_age_s": getattr(snap, "heartbeat_age_s", None),
        "newest_log_age_s": getattr(snap, "newest_log_age_s", None),
        "bundle_dir": str(bundle),
    }
    try:
        with alerts.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        alerts.chmod(0o600)
    except OSError:
        pass


def run_text_watch_loop(run_dir: "str | Path", watchdog_root: "str | Path", *,
                        proxy_log: "str | Path | None" = None,
                        silence_s: float | None = None,
                        poll_s: float = 30.0,
                        max_ticks: "int | None" = None,
                        heartbeat_timeout_s: "float | None" = None,
                        stop_event: Any | None = None,
                        snapshot_fn: "Callable[[Any], Any] | None" = None,
                        alert_fn: "Callable[..., Any] | None" = None,
                        sleep_fn: "Callable[[float], None] | None" = None
                        ) -> int:
    cfg = TextWatchConfig(
        run_dir=Path(run_dir), watchdog_root=Path(watchdog_root),
        silence_s=float(silence_s if silence_s is not None else 600.0),
        poll_s=float(poll_s), max_ticks=max_ticks,
        heartbeat_timeout_s=float(heartbeat_timeout_s if heartbeat_timeout_s
                                  is not None else DEFAULT_HEARTBEAT_TIMEOUT_S),
        vanish_grace_s=float(os.environ.get(
            "SIMPRAXIS_WATCHDOG_VANISH_GRACE_S", str(DEFAULT_VANISH_GRACE_S))),
        alerts_path=Path(watchdog_root) / "alerts.jsonl",
        triage_root=Path(watchdog_root) / "triage_bundles",
    )
    snap_fn = snapshot_fn or take_text_snapshot
    alert = alert_fn or _write_alert
    sleep = sleep_fn or time.sleep
    ticks = 0
    silence_alerted = False
    while True:
        snap = snap_fn(cfg)
        verdict, live = evaluate_text_verdict(
            snap, proxy_log=proxy_log, silence_s=float(cfg.silence_s),
            heartbeat_timeout_s=float(cfg.heartbeat_timeout_s))
        if verdict.status == "SUCCESS":
            return EXIT_OK
        if verdict.status == "DEATH":
            if verdict.reason == "process_vanished":
                sleep(cfg.vanish_grace_s)
                snap = snap_fn(cfg)
                verdict, live = evaluate_text_verdict(
                    snap, proxy_log=proxy_log, silence_s=float(cfg.silence_s),
                    heartbeat_timeout_s=float(cfg.heartbeat_timeout_s))
            if verdict.status == "SUCCESS":
                return EXIT_OK
            alert(cfg, snap, verdict, kind="death")
            return EXIT_DEATH
        if verdict.status == "SILENCE":
            if not silence_alerted:
                alert(cfg, snap, verdict, kind="silence")
                silence_alerted = True
        elif verdict.reason == "text_silence_no_exit":
            if not silence_alerted:
                alert(cfg, snap, TextVerdict("SILENCE", verdict.reason, live),
                      kind="silence")
                silence_alerted = True
        ticks += 1
        if cfg.max_ticks is not None and ticks >= int(cfg.max_ticks):
            return EXIT_PENDING
        if stop_event is not None:
            if stop_event.wait(cfg.poll_s):
                return EXIT_PENDING
        else:
            sleep(cfg.poll_s)


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(prog="simpraxis product text-watch")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--watchdog-root", required=True)
    ap.add_argument("--proxy-log", default="")
    ap.add_argument("--silence-s", type=float, default=600.0)
    ap.add_argument("--poll-s", type=float, default=15.0)
    ap.add_argument("--max-ticks", type=int, default=None)
    ap.add_argument("--heartbeat-timeout-s", type=float, default=None)
    ns = ap.parse_args(argv)
    return run_text_watch_loop(
        ns.run_dir, ns.watchdog_root, proxy_log=ns.proxy_log or None,
        silence_s=ns.silence_s, poll_s=ns.poll_s, max_ticks=ns.max_ticks,
        heartbeat_timeout_s=ns.heartbeat_timeout_s)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
