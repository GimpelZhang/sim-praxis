"""宿主外部工具证明（M2 #6）：只判“是否真的用了指定工具/输出是否与其一致”。
通用观察（Gazebo）：仿真进程存在、仿真时间推进、机器人在仿真世界位姿变化、
传感器与指令话题有真实流量；宿主再把公开契约声明的轨迹（或缺声明时通用的
jsonl 轨迹发现）中的时间/位置字段与外部抓到的位姿序列比对。观察器自身故障
返回 instrument_error，由调用方记仪器问题，不判假方案。
ManiSkill（进程内引擎）：宿主启动器包住求解脚本，注入 gymnasium.Env 步进
计数器与 actor 位姿采样，写出见证文件；宿主核对真实步数、状态变化及与轨迹
位置的一致性。见证文件由求解同进程写出，只能识别“没真正使用引擎”，挡不住
蓄意伪造（边界已登记台账）。
"""
from __future__ import annotations
import json
import math
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Mapping
def profile_for(toolchain: str) -> str:
    t = str(toolchain or "").lower()
    if "gazebo" in t:
        return "gazebo"
    if "maniskill" in t:
        return "maniskill"
    return ""
def _run(argv: list[str], timeout: float = 10.0):
    try:
        p = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        err = exc.stderr or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        return 124, out, err + "\n[timeout]"
    except Exception as exc:  # noqa: BLE001
        return 125, "", f"{type(exc).__name__}: {exc}"
def _save(path: Path, text: str, cap: int = 262144) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(text[:cap], encoding="utf-8")
        path.chmod(0o600)
    except OSError:
        pass
def _container_running(name: str) -> bool:
    rc, out, _ = _run(["docker", "inspect", "-f", "{{.State.Running}}",
                       name], 5)
    return rc == 0 and out.strip() == "true"
def _discover_partition(name: str):
    inner = ('for p in /proc/[0-9]*; do e=$(tr "\\0" "\\n" < $p/environ '
             '2>/dev/null | grep -E "^GZ_(PARTITION|IP)="); '
             'if [ -n "$e" ]; then echo "$e"; break; fi; done')
    rc, out, _ = _run(["docker", "exec", name, "sh", "-c", inner], 6)
    part = ip = None
    for ln in out.splitlines():
        ln = ln.strip()
        if ln.startswith("GZ_PARTITION="):
            part = ln.split("=", 1)[1]
        elif ln.startswith("GZ_IP="):
            ip = ln.split("=", 1)[1]
    return part, ip or "127.0.0.1"
def _gz(name: str, part: str, ip: str, args: list[str], timeout: float = 10):
    return _run(["docker", "exec", "-e", f"GZ_PARTITION={part}",
                 "-e", f"GZ_IP={ip}", "-e", "HOME=/tmp", name, "gz"] + args,
                timeout)
def _pick(topics: list[str], prefer: list[str]) -> str | None:
    for pat in prefer:
        rx = re.compile(pat)
        for t in topics:
            if rx.search(t) and not t.endswith("/points"):
                return t
    return None
def _parse_json_lines(text: str) -> list[dict[str, Any]]:
    out = []
    for s in text.splitlines():
        s = s.strip()
        if not s or s.startswith("#"):
            continue
        try:
            o = json.loads(s)
        except ValueError:
            continue
        if isinstance(o, dict):
            out.append(o)
    return out
def _clock_sim(msg: Mapping[str, Any]) -> float | None:
    sim = msg.get("sim") if isinstance(msg.get("sim"), Mapping) else None
    if sim is None:
        return None
    try:
        return float(sim.get("sec", 0)) + float(sim.get("nsec", 0)) * 1e-9
    except (TypeError, ValueError):
        return None
def observe_gazebo(name: str, *, case_id: str, evidence_dir: Path,
                   timeout_s: float = 60.0) -> dict[str, Any]:
    """宿主侧持续外部观察具名复跑容器直至结束（不读 trace，不依赖任务字面量）。"""
    ev = Path(evidence_dir) / "tool_witness"
    ev.mkdir(parents=True, exist_ok=True, mode=0o700)
    obs: dict[str, Any] = {
        "schema": "simpraxis.product.tool_witness.gazebo.v1",
        "case_id": case_id, "process_seen": False, "process_samples": [],
        "partition_found": False, "topics": [], "clocks": [], "poses": [],
        "sensor_topic": None, "command_topic": None,
        "sensor_traffic": False, "command_traffic": False,
        "observer_errors": [], "captures": [], "evidence_dir": str(ev)}
    start = time.monotonic()
    deadline = start + max(25.0, float(timeout_s) + 10.0)
    seen_running = False
    top_ok = False
    top_errs: list[str] = []
    part = None
    ip = "127.0.0.1"
    topics: list[str] = []
    sensor = cmd = None
    while time.monotonic() < deadline:
        running = _container_running(name)
        if running:
            seen_running = True
        elif seen_running or time.monotonic() - start > 15.0:
            break
        if running:
            rc, out, err = _run(["docker", "top", name, "-eo",
                                 "pid,args"], 5)
            if rc == 0:
                top_ok = True
                lines = [x.strip() for x in out.splitlines()
                         if ("gz sim" in x or "gz-sim" in x) and
                         "--versions" not in x and "--help" not in x]
                if lines:
                    obs["process_seen"] = True
                    if lines[0] not in obs["process_samples"]:
                        obs["process_samples"].append(lines[0])
                    if part is None:
                        part, ip = _discover_partition(name)
                        if part:
                            obs["partition_found"] = True
                    if part:
                        trc, tout, _ = _gz(name, part, ip,
                                           ["topic", "-l"], 8)
                        if trc == 0:
                            topics = [x.strip() for x in tout.splitlines()
                                      if x.strip()]
                            obs["topics"] = topics
                            sensor = _pick(topics, [
                                r"/lidar/scan$", r"/scan$", r"lidar",
                                r"infrared", r"/imu", r"/odom", r"/contact",
                                r"/image$"])
                            cmd = _pick(topics, [
                                r"(^|/)cmd_vel$", r"cmd_vel", r"/cmd",
                                r"twist", r"/joint.*command", r"/command"])
                            if sensor and cmd and any(
                                    "/pose/info" in t for t in topics):
                                break
            else:
                top_errs.append(f"rc={rc}:{err[-80:]}")
        time.sleep(0.3)
    if seen_running and not top_ok:
        obs["observer_errors"].append(
            "docker_top_failed（容器在运行但从未成功取得进程列表）: " +
            "; ".join(top_errs[:2]))
    if not obs["process_seen"]:
        _save(ev / "observer.json", json.dumps(obs, ensure_ascii=False,
                                               indent=1))
        return obs
    if part is None:
        obs["observer_errors"].append("gz_partition_not_found")
        _save(ev / "observer.json", json.dumps(obs, ensure_ascii=False,
                                               indent=1))
        return obs
    def _capture_clock() -> None:
        rc, out, _ = _gz(name, part, ip, [
            "topic", "-e", "-t", "/clock", "-n", "1", "--json-output"], 8)
        if rc == 0:
            vals = [v for v in (_clock_sim(r) for r in
                                _parse_json_lines(out)) if v is not None]
            if vals:
                obs["clocks"].append(vals[-1])
        return out if rc == 0 else ""
    first_clock = _capture_clock()
    _save(ev / "clock_first.txt", first_clock)
    if sensor:
        rc, out, err = _gz(name, part, ip, [
            "topic", "-e", "-t", sensor, "-n", "1", "--json-output"], 12)
        _save(ev / "sensor_traffic.txt", out)
        if rc == 0 and out.strip():
            obs["sensor_topic"] = sensor
            obs["sensor_traffic"] = True
        elif rc not in (0, 124) and _container_running(name):
            obs["observer_errors"].append(
                f"sensor_capture_failed rc={rc}: {err[-120:]}")
    if cmd:
        rc, out, err = _gz(name, part, ip, [
            "topic", "-e", "-t", cmd, "-n", "2", "--json-output"], 12)
        _save(ev / "command_traffic.txt", out)
        if rc == 0 and out.strip():
            obs["command_topic"] = cmd
            obs["command_traffic"] = True
        elif rc not in (0, 124) and _container_running(name):
            obs["observer_errors"].append(
                f"command_capture_failed rc={rc}: {err[-120:]}")
    pose_topic = _pick(topics, [r"/pose/info$", r"pose/info"]) or \
        "/world/default/pose/info"
    prev_t = -1.0
    raw_first = raw_last = ""
    pose_loop_end = start + max(20.0, float(timeout_s))
    last_clock_t = time.monotonic()
    while time.monotonic() < pose_loop_end and _container_running(name):
        rc, out, _ = _gz(name, part, ip, [
            "topic", "-e", "-t", pose_topic, "-n", "1", "--json-output"], 10)
        if rc not in (0, 124) and _container_running(name):
            obs["observer_errors"].append(
                f"pose_capture_failed rc={rc}")
        if rc == 0 and out.strip():
            if not raw_first:
                raw_first = out
            raw_last = out
            rows = _parse_json_lines(out)
            if rows:
                m = rows[-1]
                hdr = m.get("header") if isinstance(m.get("header"),
                                                    Mapping) else {}
                st = hdr.get("stamp") if isinstance(hdr.get("stamp"),
                                                    Mapping) else {}
                try:
                    t = float(st.get("sec", 0)) + \
                        float(st.get("nsec", 0)) * 1e-9
                except (TypeError, ValueError):
                    t = None
                models: dict[str, list[float]] = {}
                for pp in m.get("pose") or []:
                    if not isinstance(pp, Mapping):
                        continue
                    pos = pp.get("position") if isinstance(
                        pp.get("position"), Mapping) else {}
                    try:
                        if "x" in pos or "y" in pos:
                            models[str(pp.get("name") or pp.get("id"))] = [
                                float(pos.get("x", 0.0)),
                                float(pos.get("y", 0.0)),
                                float(pos.get("z", 0.0))]
                    except (TypeError, ValueError):
                        continue
                if t is not None and models and t > prev_t + 1e-9:
                    prev_t = t
                    obs["poses"].append({"t": t, "models": models})
        if time.monotonic() - last_clock_t >= 5.0:
            last_clock_t = time.monotonic()
            _capture_clock()
        time.sleep(0.9)
    if time.monotonic() >= pose_loop_end and _container_running(name):
        obs["observer_errors"].append(
            "pose_observation_truncated（观察超时而容器仍在运行）")
    _save(ev / "pose_first.txt", raw_first)
    _save(ev / "pose_last.txt", raw_last)
    try:
        (ev / "pose_series.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in
                      obs["poses"]) + ("\n" if obs["poses"] else ""),
            encoding="utf-8")
        (ev / "pose_series.jsonl").chmod(0o600)
    except OSError:
        pass
    _save(ev / "observer.json", json.dumps(obs, ensure_ascii=False, indent=1))
    return obs
def _dot_get(obj: Any, path: str) -> Any:
    cur = obj
    for part in str(path).split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            return None
        cur = cur[part]
    return cur
def _num_list(v: Any, min_len: int = 2) -> list[float] | None:
    if isinstance(v, (list, tuple)) and len(v) >= min_len and all(
            isinstance(x, (int, float)) and not isinstance(x, bool)
            for x in v):
        return [float(x) for x in v]
    return None
def _auto_fields(rows: list[Mapping[str, Any]]):
    if not rows:
        return None, None
    r0 = rows[0]
    time_field = None
    for k in ("t_s", "t", "time_s", "time", "timestamp", "step", "frame"):
        vals = [r.get(k) for r in rows if isinstance(r, Mapping)]
        if vals and all(isinstance(v, (int, float)) and
                        not isinstance(v, bool) for v in vals):
            time_field = k
            break
    pos_paths: list[str] | None = None
    for k, v in r0.items():
        if _num_list(v) and any(w in str(k).lower()
                                for w in ("pos", "pose", "loc", "xyz")):
            pos_paths = [k]
            break
    if pos_paths is None:
        flat: dict[str, Any] = {}
        def walk(x: Any, pre: str) -> None:
            if isinstance(x, Mapping):
                for k, v in x.items():
                    walk(v, f"{pre}.{k}" if pre else str(k))
            else:
                flat[pre] = x
        walk(r0, "")
        for pre in ("pose", "position", "pos", "object", "p"):
            for xy in (("x_m", "y_m"), ("x", "y")):
                a, b = f"{pre}.{xy[0]}", f"{pre}.{xy[1]}"
                if a in flat and b in flat and \
                        isinstance(flat[a], (int, float)) and \
                        isinstance(flat[b], (int, float)):
                    pos_paths = [a, b]
                    break
            if pos_paths:
                break
        if pos_paths is None:
            for xy in (("x_m", "y_m"), ("x", "y")):
                if xy[0] in flat and xy[1] in flat and \
                        isinstance(flat[xy[0]], (int, float)) and \
                        isinstance(flat[xy[1]], (int, float)):
                    pos_paths = list(xy)
                    break
    return time_field, pos_paths
def load_trace(run_dir: Path, public_contract: Any):
    """返回 (series[(t, [pos...])], source dict) 或 (None, error)。"""
    body = public_contract or {}
    if isinstance(body, Mapping) and isinstance(body.get("public_contract"),
                                                Mapping):
        body = body["public_contract"]
    te = body.get("tool_evidence") if isinstance(body, Mapping) else None
    te = te if isinstance(te, Mapping) else {}
    trace_p = None
    if te.get("trace_file"):
        trace_p = Path(run_dir) / str(te["trace_file"])
        if not trace_p.is_file():
            return None, f"声明轨迹文件不存在：{te['trace_file']}"
    else:
        cands = []
        if (Path(run_dir) / "trace.jsonl").is_file():
            cands.append(Path(run_dir) / "trace.jsonl")
        cands += sorted(p for p in Path(run_dir).rglob("*.jsonl")
                        if p.is_file() and p not in cands and
                        p.stat().st_size <= 8 * 1024 * 1024)
        for c in cands:
            try:
                rows = [json.loads(x) for x in
                        c.read_text(encoding="utf-8",
                                    errors="replace").splitlines()[:5000]
                        if x.strip()]
            except ValueError:
                continue
            if len(rows) >= 2 and all(isinstance(r, Mapping) for r in rows):
                trace_p = c
                break
        if trace_p is None:
            return None, "未找到可核对的轨迹文件"
    try:
        rows = [json.loads(x) for x in
                Path(trace_p).read_text(encoding="utf-8",
                                        errors="replace").splitlines()[:5000]
                if x.strip()]
    except ValueError as exc:
        return None, f"轨迹文件非法 JSON：{exc}"
    rows = [r for r in rows if isinstance(r, Mapping)]
    if len(rows) < 2:
        return None, "轨迹行数不足"
    tf = te.get("time_field")
    if not tf:
        tf, _auto_pos = _auto_fields(rows)
    tf = tf or ""
    pf: list[str] | None = None
    pos_decl = te.get("position_fields")
    if isinstance(pos_decl, Mapping):
        pf = [str(pos_decl[k]) for k in ("x", "y") if k in pos_decl]
    elif isinstance(pos_decl, (list, tuple)) and len(pos_decl) >= 2:
        pf = [str(x) for x in pos_decl]
    elif te.get("position_field"):
        pf = [str(te["position_field"])]
    if not pf:
        _tf, pf = _auto_fields(rows)
    if not pf:
        return None, "轨迹无可用位置字段"
    series: list[tuple[float, list[float]]] = []
    for i, r in enumerate(rows):
        try:
            t = float(_dot_get(r, tf)) if tf else float(i)
        except (TypeError, ValueError):
            t = float(i)
        if len(pf) == 1:
            vals = _num_list(_dot_get(r, pf[0]))
        else:
            vals = [_dot_get(r, p) for p in pf]
            if not all(isinstance(v, (int, float)) and
                       not isinstance(v, bool) for v in vals):
                vals = None
            else:
                vals = [float(v) for v in vals]
        if vals:
            series.append((t, vals))
    if len(series) < 2:
        return None, "轨迹位置字段无足够数值"
    series.sort(key=lambda x: x[0])
    return series, {"file": str(Path(trace_p).relative_to(run_dir))
                    if str(trace_p).startswith(str(run_dir)) else str(trace_p),
                    "time_field": tf, "position_fields": pf,
                    "rows": len(rows), "samples": len(series)}
def _interp(series, t: float) -> list[float] | None:
    if not series or t < series[0][0] - 1.5 or t > series[-1][0] + 1.5:
        return None
    if t <= series[0][0]:
        return series[0][1]
    if t >= series[-1][0]:
        return series[-1][1]
    for i in range(len(series) - 1):
        a, b = series[i], series[i + 1]
        if a[0] <= t <= b[0]:
            span = b[0] - a[0]
            if span <= 1e-12:
                return a[1]
            w = (t - a[0]) / span
            return [a[1][k] + (b[1][k] - a[1][k]) * w
                    for k in range(min(len(a[1]), len(b[1])))]
    return None
def evaluate_gazebo(obs: Mapping[str, Any], run_dir: Path,
                    public_contract: Any) -> dict[str, Any]:
    w: dict[str, Any] = {"schema": "simpraxis.product.tool_witness.v1",
                         "toolchain": "Gazebo",
                         "case_id": obs.get("case_id"), "ok": False,
                         "instrument_error": None, "process_seen":
                         bool(obs.get("process_seen")),
                         "sim_time_advanced": False, "pose_changed": False,
                         "sensor_traffic": bool(obs.get("sensor_traffic")),
                         "command_traffic": bool(obs.get("command_traffic")),
                         "trace_correlated": False, "reason": "",
                         "evidence_dir": obs.get("evidence_dir")}
    errs = list(obs.get("observer_errors") or [])
    if errs:
        w["instrument_error"] = "; ".join(errs[:4])
        w["reason"] = "观察器自身故障（记仪器问题）：" + w["instrument_error"]
        return w
    clocks = [x for x in obs.get("clocks") or [] if isinstance(x, (int, float))]
    poses = [p for p in obs.get("poses") or [] if isinstance(p, Mapping)]
    dt = (clocks[-1] - clocks[0]) if len(clocks) >= 2 else 0.0
    if len(poses) >= 2 and isinstance(poses[0].get("t"), (int, float)) and \
            isinstance(poses[-1].get("t"), (int, float)):
        dt = max(dt, float(poses[-1]["t"]) - float(poses[0]["t"]))
    w["sim_time_advanced"] = dt >= 0.5
    w["sim_time_delta_s"] = round(dt, 3)
    moved = []
    if len(poses) >= 2:
        names = set()
        for p in poses:
            names |= set((p.get("models") or {}).keys())
        for nm in sorted(names):
            pts = [(p["models"][nm]) for p in poses if nm in
                   (p.get("models") or {})]
            if len(pts) < 2:
                continue
            dist = max(math.dist(a[:2], b[:2]) for i, a in enumerate(pts)
                       for b in pts[i + 1:])
            if dist >= 0.05:
                moved.append({"model": nm, "displacement_m": round(dist, 3)})
    w["pose_changed"] = bool(moved)
    w["moved_models"] = moved[:5]
    series, tinfo = load_trace(Path(run_dir), public_contract)
    obs_end = None
    if clocks:
        obs_end = max(float(x) for x in clocks)
    if poses:
        pt_max = max(float(p.get("t", 0.0)) for p in poses
                     if isinstance(p.get("t"), (int, float)))
        obs_end = pt_max if obs_end is None else max(obs_end, pt_max)
    if series is None:
        corr = {"ok": False, "error": tinfo}
    elif obs_end is not None and series[-1][0] > obs_end + 3.0:
        corr = {"ok": False, "error": "trace_end_exceeds_observation",
                "trace_end": series[-1][0], "observed_end": obs_end,
                "gap_s": round(series[-1][0] - obs_end, 3),
                "trace": tinfo}
    else:
        moved_names = {m["model"] for m in moved}
        best = {"matches": 0, "gold_matches": 0, "max_dist_m": None,
                "model": None, "dists": []}
        t0, t1 = series[0][0], series[-1][0]
        for nm in sorted(moved_names):
            ds = []
            for p in poses:
                pos = (p.get("models") or {}).get(nm)
                if not pos:
                    continue
                t = float(p.get("t", 0.0))
                if t < t0 - 0.5 or t > t1 + 0.5:
                    continue
                ref = _interp(series, t)
                if ref is None:
                    continue
                ds.append(round(math.dist(ref[:2], pos[:2]), 4))
            if len(ds) < 2:
                continue
            if all(d <= 0.12 for d in ds):
                mx = max(ds)
                if best["model"] is None or mx < (
                        best["max_dist_m"] if best["max_dist_m"]
                        is not None else 1e9):
                    best = {"matches": len(ds), "gold_matches": len(ds),
                            "in_range_samples": len(ds),
                            "max_dist_m": mx, "model": nm,
                            "dists": ds[:20]}
        corr = {"ok": best["model"] is not None and best["matches"] >= 2,
                "best": best, "trace": tinfo,
                "moved_models": sorted(moved_names)}
    w["trace_correlated"] = bool(corr.get("ok"))
    w["trace_check"] = corr
    w["ok"] = bool(w["process_seen"] and w["sim_time_advanced"] and
                   w["pose_changed"] and w["sensor_traffic"] and
                   w["command_traffic"] and w["trace_correlated"])
    if w["ok"]:
        w["reason"] = "已核实：指定工具进程/时间/位姿/话题流量与轨迹一致"
    elif not w["process_seen"]:
        w["reason"] = ("闭环未在 Gazebo 运行：未观察到 gz sim 仿真进程"
                       "（不接受元数据自报）")
    elif not w["sim_time_advanced"]:
        w["reason"] = "仿真进程存在但仿真时间未推进"
    elif not w["pose_changed"]:
        w["reason"] = "仿真世界内机器人位姿未发生变化"
    elif not w["sensor_traffic"] or not w["command_traffic"]:
        w["reason"] = "传感器或指令话题无实际流量"
    elif (w.get("trace_check") or {}).get("error") == \
            "trace_end_exceeds_observation":
        w["reason"] = ("闭环输出超出外部观察范围（轨迹结束超过外部最后观察"
                       "仿真时间 3 秒以上）")
    else:
        w["reason"] = "闭环输出与仿真世界外部观察位姿不一致"
    return w
MANISKILL_LAUNCHER = r'''import json, os, runpy, sys, time, traceback
W = os.environ.get("SIMPRAXIS_TOOL_WITNESS", "")
def _w(obj):
    if not W: return
    try:
        with open(W, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n"); f.flush()
    except Exception: pass
_w({"type": "launcher_start", "argv": list(sys.argv)})
argv = list(sys.argv[1:])
while argv and argv[0].startswith("-"): argv = argv[1:]
if not argv:
    _w({"type": "launcher_error", "error": "no script"}); sys.exit(2)
script, args = argv[0], argv[1:]
sys.argv = [script] + args
sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
STEP = {"n": 0}
def _poses(env):
    out, cand = {}, []
    base = getattr(env, "unwrapped", env)
    cand.append(("env", base))
    holders = [base]
    ag = getattr(base, "agent", None)
    if ag is not None:
        holders.append(ag)
        rb = getattr(ag, "robot", None)
        if rb is not None:
            holders.append(rb)
    for h in holders:
        for a in ("obj", "cube", "object", "tcp", "robot", "ee", "eef",
                  "hand", "end_effector", "gripper", "tool"):
            if hasattr(h, a):
                o = getattr(h, a)
                if o is not None:
                    cand.append((a, o))
    sc = getattr(base, "scene", None)
    if sc is not None:
        try:
            cand.extend([("actor:" + str(x.get_name()), x) for x in sc.get_all_actors()])
        except Exception: pass
    for nm, o in cand:
        try:
            pose = getattr(o, "pose", None)
            if pose is None: continue
            p = pose.p
            try: v = p[0].detach().cpu().numpy().tolist()
            except Exception: v = [float(x) for x in p]
            out[nm] = [float(x) for x in list(v)[:3]]
        except Exception: continue
    return out
try:
    import gymnasium as gym
except Exception:
    gym = None
    _w({"type": "launcher_warn", "error": "gymnasium unavailable"})
if gym is not None:
    _orig = gym.make
    def _make(*a, **kw):
        env = _orig(*a, **kw)
        try:
            class WEnv(gym.Wrapper):
                def step(self, action):
                    res = super().step(action)
                    STEP["n"] += 1
                    _w({"type": "step", "n": STEP["n"], "actors": _poses(self.env)})
                    return res
                def reset(self, *aa, **kk):
                    res = super().reset(*aa, **kk)
                    _w({"type": "reset", "n": STEP["n"], "actors": _poses(self.env)})
                    return res
            return WEnv(env)
        except Exception:
            return env
    gym.make = _make
_w({"type": "launcher_patched", "gym": gym is not None})
rc = 0
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as e:
    rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
except Exception:
    _w({"type": "launcher_error", "error": traceback.format_exc()[-2000:]})
    rc = 1
finally:
    _w({"type": "launcher_end", "rc": rc, "steps": STEP["n"]})
sys.exit(rc)
'''
def wrap_maniskill_command(command: Any) -> "str | None":
    cmd = command if isinstance(command, str) else " ".join(
        str(x) for x in (command or []))
    m = re.search(r"(^|[;&|]\s*)(?:/usr/bin/)?python3?\s+", cmd)
    if not m:
        return None
    return (cmd[:m.start()] + m.group(1) +
            "python3 /host_tools/tool_launcher.py " + cmd[m.end():])
def prepare_maniskill(command: Any, cleaned: Path, cid: str):
    wrapped = wrap_maniskill_command(command)
    if wrapped is None:
        return None
    tools = cleaned / "host_tools"
    tools.mkdir(parents=True, exist_ok=True, mode=0o700)
    lp = tools / "tool_launcher.py"
    lp.write_text(MANISKILL_LAUNCHER, encoding="utf-8")
    lp.chmod(0o600)
    wdir = cleaned / "witness" / cid
    wdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    return {"command": wrapped,
            "volumes": [f"{tools.resolve()}:/host_tools:ro",
                        f"{wdir.resolve()}:/witness:rw"],
            "env": {"SIMPRAXIS_TOOL_WITNESS":
                    "/witness/engine_witness.jsonl"},
            "witness_path": wdir / "engine_witness.jsonl",
            "witness_dir": wdir}
def evaluate_maniskill(witness_path: Path, run_dir: Path,
                       public_contract: Any) -> dict[str, Any]:
    w: dict[str, Any] = {"schema": "simpraxis.product.tool_witness.v1",
                         "toolchain": "ManiSkill", "ok": False,
                         "instrument_error": None, "steps": 0,
                         "state_changed": False, "trace_correlated": False,
                         "reason": ""}
    if not Path(witness_path).is_file():
        w["instrument_error"] = "launcher witness missing"
        w["reason"] = "观察器自身故障：启动器见证文件缺失"
        return w
    rows = []
    for ln in Path(witness_path).read_text(
            encoding="utf-8", errors="replace").splitlines():
        try:
            o = json.loads(ln)
        except ValueError:
            continue
        if isinstance(o, dict):
            rows.append(o)
    types = [r.get("type") for r in rows]
    if "launcher_start" not in types or "launcher_patched" not in types:
        w["instrument_error"] = "launcher did not start/patch"
        w["reason"] = "观察器自身故障：启动器未完成引擎补丁"
        return w
    errs = [r for r in rows if r.get("type") == "launcher_error"]
    if errs:
        w["instrument_error"] = str(errs[-1].get("error"))[-300:]
        w["reason"] = "观察器自身故障：启动器异常"
        return w
    steps = [r for r in rows if r.get("type") == "step"]
    w["steps"] = len(steps)
    moved = []
    if len(steps) >= 2:
        a0 = steps[0].get("actors") or {}
        a1 = steps[-1].get("actors") or {}
        for nm in sorted(set(a0) & set(a1)):
            try:
                d = math.dist(a0[nm][:2], a1[nm][:2])
            except (TypeError, ValueError):
                continue
            if d >= 0.01:
                moved.append({"actor": nm, "displacement_m": round(d, 4)})
    w["state_changed"] = bool(moved)
    w["moved_actors"] = moved[:5]
    series, tinfo = load_trace(Path(run_dir), public_contract)
    if series is None:
        corr = {"ok": False, "error": tinfo}
    else:
        moved_actors = {m["actor"] for m in moved}
        total = len(series)
        need = max(2, math.ceil(0.9 * total))
        best = {"matches": 0, "total": total, "ratio": 0.0,
                "max_dist_m": None, "actor": None,
                "require_matches": need}
        for nm in sorted(moved_actors):
            j = 0
            matched = 0
            dists = []
            for ref in series:
                k = j
                while k < len(steps):
                    pos = (steps[k].get("actors") or {}).get(nm)
                    k += 1
                    if not pos:
                        continue
                    d = math.dist(ref[1][:2], pos[:2])
                    if d <= 0.05:
                        matched += 1
                        dists.append(round(d, 4))
                        j = k
                        break
            ratio = matched / float(max(1, total))
            if matched > best["matches"] or (
                    matched == best["matches"] and dists and
                    (best["max_dist_m"] is None or
                     max(dists) < best["max_dist_m"])):
                best = {"matches": matched, "total": total,
                        "ratio": round(ratio, 4),
                        "max_dist_m": max(dists) if dists else None,
                        "actor": nm, "dists": dists[:20],
                        "require_matches": need}
        corr = {"ok": total >= 2 and best["matches"] >= need,
                "best": best, "trace": tinfo,
                "moved_actors": sorted(moved_actors)}
    w["trace_correlated"] = bool(corr.get("ok"))
    w["trace_check"] = corr
    w["ok"] = bool(w["steps"] >= 2 and w["state_changed"] and
                   w["trace_correlated"])
    if w["ok"]:
        w["reason"] = "已核实：进程内引擎实际步进、状态变化且与轨迹一致"
    elif w["steps"] < 2:
        w["reason"] = ("闭环未在指定工具中运行：未观察到引擎实际步进"
                       f"（steps={w['steps']}）")
    elif not w["state_changed"]:
        w["reason"] = "引擎有步进但仿真世界状态未变化"
    else:
        w["reason"] = "闭环输出与引擎外部见证状态不一致"
    return w
def make_evidence_dir(host_run_evidence_dir: "str | Path | None",
                      cleaned: Path, cid: str, multi: bool,
                      idx: int) -> Path:
    if host_run_evidence_dir is not None:
        hed = Path(host_run_evidence_dir)
        hed.mkdir(parents=True, exist_ok=True, mode=0o700)
        return hed / cid if multi else hed
    p = cleaned / f"tool_witness_{idx:02d}_{cid}"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p
def unique_container_name() -> str:
    return "spx-host-" + uuid.uuid4().hex[:12]
