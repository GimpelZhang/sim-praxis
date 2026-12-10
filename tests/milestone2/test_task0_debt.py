#!/usr/bin/env python3
"""Phase 2 Task0 零付费验收（Phase_2_Plan_detailed.md v1.2 §Task0 + 附录 A）。

测试名与附录 A 表逐项对应；另含 §3.2 附录 B 分流项 S-1/S-2/S-7/S-10 机判。
全部 monkeypatch / 临时库 / 断网 env，0 付费、0 触网。fixture 字串刻意保持
「明显是夹具」形状，不含任何真实凭据。
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
import types
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from litellm.exceptions import ServiceUnavailableError

import orchestrator.gateway.router as R
from orchestrator.agent_runner import AgentRunner, RunSpec
from orchestrator.common.callcache import request_fingerprint
from orchestrator.common.clock import (
    parse_ts_iso_lenient,
    parse_ts_iso_strict,
    utc_now_iso_z,
)
from orchestrator.common.secrets import contains_secret, redact_text, scan_text
from orchestrator.direction.inputs import parse_track1, parse_track2
from orchestrator.feishu_gateway.cards import md_escape
from orchestrator.feishu_gateway.store import PendingStore
from orchestrator.gateway import quota_ledger as ql
from orchestrator.gateway.quota_ledger import (
    QUOTA_PAUSE_SCHEMA_V2_KEYS,
    QuotaLedger,
    billing_context,
)
# Task0b：S-7 analyze_q2 load_frame 断言随实现迁入 KB 内容层
# （solutions/track2_questions/02_lidar_weather/tests/test_analyze_q2_contract.py
# ::test_s7_load_frame_missing_file_and_key），引擎仓不再 import 已删的
# sandbox.track2 包。
from tests.milestone1.test_agent_runner import (
    CONVERGING_SCRIPT,
    FakeVector,
    _write_workdir,
)

REPO = Path(__file__).resolve().parents[2]

#: 冻结输入扩编的不可变父提交（评审 L5-04）。原先比 ``HEAD:{rel}``，一旦
#: 扩展内容被提交进 HEAD，``new.startswith(old)`` 就退化为「自己是不是自己的
#: 前缀」而恒真、失去约束力。此处钉死 task0 扩编提交（4a14fd9）的**父提交**
#: 2d0fe6d（task1 输入固化、扩编前的原始 6 条），它永远指向旧版字节，
#: 让「前 2 条未被改写」这一断言在提交后仍可判真假。
BASELINE_PARENT_SHA = "2d0fe6dfbbfb3be0ee82fd3b0b293779a36df364"

# ---------- 共享网关夹具（合成传输，0 触网） ----------

DEFAULT_IDS = {
    "macro_ideation": "deepseek-v4.1-flash",
    "coding_debug": "glm-5.3-flash",
    "visual_rollout": "ark-code-latest",
}


@pytest.fixture()
def bill_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_LLM_TOKEN", "task0-billing-fixture-key-0001")
    monkeypatch.setenv("SIMPRAXIS_LLM_BASE_URL",
                       "https://ark.cn-beijing.volces.com/api/coding")
    monkeypatch.setenv("SIMPRAXIS_PHASE1_ROOT", str(tmp_path / "phase1"))
    monkeypatch.setenv("SIMPRAXIS_PHASE2_ROOT", str(tmp_path / "phase2"))
    monkeypatch.setenv("SIMPRAXIS_GATEWAY_STATE", str(tmp_path / "gwstate"))
    oq = tmp_path / "open-questions.md"
    oq.write_text("# Open Questions\n\n- 夹具占位\n", encoding="utf-8")
    monkeypatch.setenv("SIMPRAXIS_OPEN_QUESTIONS", str(oq))
    map_path = tmp_path / "stage_models.yaml"
    sm = {s: {"model_id": DEFAULT_IDS[s],
              "capabilities": ["text", "vision"] if s == R.VISION_STAGE else ["text"],
              "purpose": "t"} for s in R.STAGES}
    map_path.write_text(yaml.safe_dump({
        "meta": {"schema_version": "1.0", "endpoint": "anthropic-messages",
                 "base_url_env": "ANTHROPIC_BASE_URL"},
        "stage_models": sm}, allow_unicode=True, width=4096), encoding="utf-8")
    return {"tmp": tmp_path, "map": map_path}


def _gateway(env, transport=None, raw_transport=None, **kw):
    return R.ModelGateway(stage_models_path=env["map"], sleep=lambda s: None,
                          transport=transport, raw_transport=raw_transport,
                          ledger=QuotaLedger(), **kw)


def _litellm_resp(content="ok", *, in_tok=7, out_tok=3, cache_read=None,
                  cache_create=None, model="glm-5.3-flash"):
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=content))],
        model=model,
        usage=types.SimpleNamespace(
            input_tokens=in_tok, output_tokens=out_tok,
            cache_read_input_tokens=cache_read,
            cache_creation_input_tokens=cache_create))


def _rows(tmp):
    p = tmp / "phase2/quota/ledger.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def _int_rows(tmp):
    return [r for r in _rows(tmp) if isinstance(r.get("seq"), int)]


def _blocked(tmp):
    return [r for r in _rows(tmp) if r.get("event") == "preflight_blocked"]


# ---------- 附录 A：clock ----------

def test_clock_z_format_and_parse():
    z_re = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"
    now = utc_now_iso_z()
    assert __import__("re").match(z_re, now), now

    strict = parse_ts_iso_strict("2026-10-12T08:00:00Z")
    assert strict.tzinfo is timezone.utc
    for bad in ("2026-10-12T08:00:00+0800", "2026-10-12T08:00:00+00:00",
                "2026-10-12 08:00:00Z", "2026-10-12T08:00:00.0Z", ""):
        with pytest.raises(ValueError):
            parse_ts_iso_strict(bad)

    # 同一 UTC 瞬时三态：Z / +0000 / +0800（含冒号形式）
    ref = datetime(2026, 10, 12, 8, 30, 0, tzinfo=timezone.utc)
    s_z = parse_ts_iso_lenient("2026-10-12T08:30:00Z")
    s_0 = parse_ts_iso_lenient("2026-10-12T08:30:00+0000")
    s_8 = parse_ts_iso_lenient("2026-10-12T16:30:00+0800")
    s_8c = parse_ts_iso_lenient("2026-10-12T16:30:00+08:00")
    assert {d.astimezone(timezone.utc) for d in (s_z, s_0, s_8, s_8c)} == {ref}
    with pytest.raises(ValueError):
        parse_ts_iso_lenient("2026-10-12T08:30:00")


# ---------- 附录 A：ledger tz 归一迁移 ----------

def _load_normalize_module():
    path = REPO / "scripts" / "milestone2" / "normalize_ledger_tz.py"
    spec = importlib.util.spec_from_file_location("task0_normalize_ledger_tz", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _synthetic_ledger_29_rows() -> list[dict]:
    """29 行脱敏合成账：24 整数 seq + 5 行 seq=null；18 +0800 / 11 +0000。"""
    tz8 = timezone(timedelta(hours=8))
    rows: list[dict] = []
    n_0800 = n_0000 = 0
    for i in range(1, 30):
        # 前 18 行 +0800，后 11 行 +0000
        if i <= 18:
            dt = datetime(2026, 10, 10, 8 + (i % 12), 5, i % 60, tzinfo=tz8)
            ts = dt.strftime("%Y-%m-%dT%H:%M:%S%z")
            n_0800 += 1
        else:
            dt = datetime(2026, 10, 11, (i - 18) % 12, 7, i % 60,
                          tzinfo=timezone.utc)
            ts = dt.strftime("%Y-%m-%dT%H:%M:%S%z")
            n_0000 += 1
        blocked = i > 24  # 最后 5 行模拟 preflight_blocked（seq=null）
        rows.append({
            "ts_iso": ts, "event": "preflight_blocked" if blocked else "call",
            "stage": "coding_debug", "model": "fixture-model",
            "thread_id": "", "task": 4, "batch_id": "T0-FIXTURE",
            "seq": None if blocked else i - 0,  # 1..24 连续整数
            "global_used_after": (i - 5) if not blocked else 24,
            "ok": True, "err": None,
        })
    assert (n_0800, n_0000) == (18, 11)
    return rows


def test_normalize_ledger_tz_idempotent_and_preserves(tmp_path):
    mod = _load_normalize_module()
    ledger = tmp_path / "quota" / "ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    before = _synthetic_ledger_29_rows()
    ledger.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in before),
        encoding="utf-8")
    raw_before = ledger.read_bytes()

    # 1) dry-run：统计 29 行待改，文件字节不动
    stats = mod.normalize(ledger, apply=False)
    assert (stats["total"], stats["plus_0800"], stats["plus_0000"],
            stats["already_z"], stats["changed"]) == (29, 18, 11, 0, 29)
    assert ledger.read_bytes() == raw_before
    assert list(tmp_path.rglob("*.bak-tz-*")) == []

    # 2) apply：备份存在（0600）；行数/seq 多重集/其余字段全等；同一 UTC 瞬时
    stats2 = mod.normalize(ledger, apply=True)
    assert stats2["changed"] == 29 and stats2["backup"]
    backup = Path(stats2["backup"])
    assert backup.is_file()
    assert (backup.stat().st_mode & 0o777) == 0o600

    after = [json.loads(l) for l in ledger.read_text().splitlines()]
    assert len(after) == 29
    seq_before = Counter(json.dumps(r.get("seq"), sort_keys=True) for r in before)
    seq_after = Counter(json.dumps(r.get("seq"), sort_keys=True) for r in after)
    assert seq_after == seq_before
    for old, new in zip(before, after):
        assert {k: v for k, v in old.items() if k != "ts_iso"} == \
               {k: v for k, v in new.items() if k != "ts_iso"}
        assert new["ts_iso"].endswith("Z")
        assert (parse_ts_iso_lenient(old["ts_iso"]).astimezone(timezone.utc)
                == parse_ts_iso_strict(new["ts_iso"]))
    # 抽样：+0800 16:xx 换算为同日 UTC 08:xx（同盘可对账）
    sample = after[0]
    assert sample["ts_iso"][11:13] == f"{int(before[0]['ts_iso'][11:13]) - 8:02d}"

    # 3) 幂等：再跑零变化、零新增备份
    stats3 = mod.normalize(ledger, apply=True)
    assert stats3["changed"] == 0 and stats3["backup"] is None
    assert list(tmp_path.rglob("ledger.jsonl.bak-tz-*")) == [backup]


# ---------- 附录 A：非 root compose/Dockerfile 配置 ----------

def test_nonroot_compose_config():
    compose = yaml.safe_load((REPO / "sandbox/docker-compose.yml").read_text())
    svc = compose["services"]["sim-sandbox"]
    # compose 显式 user（删此行即回退 Phase 1 root 行为）
    assert svc["user"] == "${SIMPRAXIS_UID:-1000}:${SIMPRAXIS_GID:-1000}"
    env = svc["environment"]
    assert env["HF_HOME"] == "/home/agent/.cache/huggingface"
    assert env["SIMPRAXIS_RUN_DIR"] == "/home/agent/runs"
    # 环境值里不得再有 /root
    for k, v in env.items():
        assert "/root" not in str(v), f"{k}={v} 仍指向 /root"
    targets = {m.split(":")[-1] for m in svc["volumes"]}
    assert "/home/agent/runs" in targets
    assert not any(t.startswith("/root") for t in targets), targets

    for name in ("Dockerfile", "Dockerfile.task8"):
        df = (REPO / "sandbox/docker" / name).read_text()
        assert "ARG UID=1000" in df and "ARG GID=1000" in df
        assert "useradd" in df and "agent" in df
        assert "/home/agent/.cache/huggingface" in df
        # 回退性：镜像默认 USER 仍是 root（不允许出现生效的 USER 指令）
        active_user = [ln.strip() for ln in df.splitlines()
                       if ln.strip().startswith("USER ")]
        assert active_user == [], f"{name} 不得切默认 USER：{active_user}"

    ep = (REPO / "sandbox/docker/entrypoint.sh").read_text()
    assert 'id -u' in ep                       # 存在 root/非 root 分支
    assert "[ -O " in ep                      # 非 root 只清自己属主的锁
    # 非 root 分支不得无条件 rm X99 锁；1777 锁目录由 Dockerfile 构建期准备
    assert "chmod 1777 /tmp/.X11-unix" in (
        REPO / "sandbox/docker/Dockerfile").read_text()


# ---------- 附录 A：P3 归档 + S-1 AST 白名单 ----------

PENDING_WRITE_ALLOWLIST: dict[str, set[int]] = {
    # 唯一合法生产发送闸门（H-5 claim + 重发 upsert）
    # Task0 后 Task3 前的位移：871→877（upsert）、949→955（标准 Gate2 claim）；
    # Task3 新增 1107（双媒体 Diff Gate2 的 H-4 claim，同一占位协议第二发送闸门）。
    # QA-2（2026-10-17）插入观察窗常量/方法与两请求器三态裁决，纯位移：
    # 877→947（upsert）、955→1031（标准 Gate2 claim）、1107→1197（Diff claim）；
    # _claim_loss_action 内只有 get_pending 读，无新增写闸门（AST 全仓扫描对账）。
    # R-LOW-2（2026-10-19，commit 1c6a2af）双活裁定窗状态翻转即放弃接管 +
    # 发送前 fresh 重读，纯位移：947→959（upsert）、1031→1043（标准 Gate2 claim）、
    # 1197→1220（Diff Gate2 claim）；无新增写闸门——AST 全仓扫描
    # （grep -rn '\.claim_pending(\|\.upsert_pending(' orchestrator scripts
    # memory_flywheel，排除 tests/）仍只有 client.py 三处 +
    # probes/probe_c_form.py:115 + scripts/milestone1/q2_human_gate.py:484。
    # R-LOW-3（2026-10-19）发送序列内 fresh 复查 + attach 0 行孤儿告警：
    # 新增 _attach_ids_or_warn/_fresh_pending_or_abort 两私有方法（attach 走
    # UPDATE 不进本白名单），纯位移：959→1003（upsert）、1043→1089
    # （标准 Gate2 claim）、1220→1299（Diff Gate2 claim）；grep 对账同上，
    # 无新增 .claim_pending/.upsert_pending 调用。
    # Task6（2026-10-19，同一原子提交）：ascent 接缝新增两个合法发送闸门——
    # request_gate1_ascent_approval 的 upsert（1438）与
    # request_gate2_diff4_approval 的 claim（1508，H-4 占位协议的第三发送
    # 闸门：四媒体严格顺序 + 一张 diff4 卡）；import 加行使老三处纯位移：
    # 1003→1009（标准 Gate1 upsert）、1089→1095（标准 Gate2 claim）、
    # 1299→1305（Task3 Diff claim）。attach 仍走 UPDATE 不进本白名单。
    # Task6 M2（2026-10-20，同一原子提交）：__init__ 加 require_approval_notes
    # 关键字（+2 行）、import 加 APPROVAL_EMPTY_TOAST（+1）、_handle_card 在
    # 打回空意见分支后插入批准空意见拦截分支（注释+分支共 +19 行），五处写
    # 闸门全部纯位移 +22：1009→1031（标准 Gate1 upsert）、1095→1117（标准
    # Gate2 claim）、1305→1327（Task3 Diff claim）、1438→1460（Task6 ascent
    # Gate1 upsert）、1508→1530（Task6 diff4 Gate2 claim）。新分支只 toast
    # 不落库（mark_decided 不可达），grep 对账无新增写闸门。
    # Task7 libero（2026-10-26，攢批第 71 条）：request_gate1_libero_approval
    # 新增第五个发送闸门（upsert 1510，与 ascent Gate1 同一占位协议——
    # 重挂不重发/打回归档重开/No Fake Approval 全继承）；import 两行 +
    # 新方法使老五处位移：1031→1033、1117→1119、1327→1329、1460→1462、
    # 1530→1580。grep 对账（同上口径排除 tests/）恰六处，无第七处旁路。
    # Task8 fluid（2026-10-26，攢批第 74 条）：request_gate1_fluid_approval
    # 新增第六个发送闸门（upsert 1561，与 libero/ascent Gate1 同一占位协议——
    # 重挂不重发/打回归档重开/No Fake Approval 全继承，D-5 时零卡片）；import
    # 两行 + 新方法使老六处纯位移：1033→1035、1119→1121、1329→1331、
    # 1462→1464、1510→1512、1580→1631。grep 对账（同上口径排除 tests/）
    # 恰七处（client.py 七处 + probe_c_form.py:115 + q2_human_gate.py:484），
    # 无第八处旁路；attach_message_ids 仍走 UPDATE 不进白名单。
    # 2026-11-14 代码评审 CR-25：Gate1 家族补 claim 守卫，新增
    # ``_gate1_claim_or_wait``（client.py:1095 一处 claim），四个 Gate1 变体
    # 统一走它；原七处纯位移。写入点仍是「一 Gate1/Stage 一 upsert + 一
    # claim」，无新增旁路（AST 全仓扫描证，八处全部落在闸门方法内）。
    "orchestrator/feishu_gateway/client.py": {
        1095, 1155, 1241, 1451, 1587, 1638, 1690, 1760},
    # 表单探针（人工取证工具，probes/ 在契约豁免内，仍钉死行号）
    "orchestrator/feishu_gateway/probes/probe_c_form.py": {115},
    # Phase 1 封存的人工 HITL 操作脚本（既有调用点冻结，禁止漂移）
    # Task0a 在 run() 前插入 _offgraph_learning_writer，449 → 467（纯位移，
    # 无新增 claim/upsert；diff 已人工核对）
    # Task0b optics_model 改经 resolver stage（stage_optics_model 插入），
    # 467 → 484（纯位移，无新增 claim/upsert；diff 已人工核对）
    "scripts/milestone1/q2_human_gate.py": {484},
    # Phase 2.7 Task5 真人演练脚本（计划 §T5.4-F，AC-T5-3）：与
    # q2_human_gate.py 同性质——人工取证工具，自建独立 pending 库
    # （`<证据目录>/drill_pending.sqlite`），不触生产台账/生产 pending 库；
    # 发送闸门只有一处（演练卡 upsert，170），无 claim/upsert 旁路。
    # 行号随 Task5 演练 fixture 补第三 Stage 纯位移（170 → 180）；写入点只有
    # 这一处，性质不变。
    "scripts/phase27/drill_roadmap_cards.py": {180},
    # Phase 2.7 Task6 VLA 战役驱动（计划 §T6.4-B，AC-T6-2/5）：与
    # q2_human_gate.py / drill_roadmap_cards.py 同性质——人工取证驱动，
    # pending 库自建在战役证据目录（`runs/<thread>/pending.sqlite`），不触
    # 生产台账/生产 pending 库。发送闸门只有一处（StageGate._reopen_round
    # 的 upsert，570：Gate1 路线图 + 每 Stage 的 Gate2 卡都走这里，重挂不
    # 重发/打回归档重开/No Fake Approval 全继承 gateway 的既有协议），
    # 无 claim/upsert 旁路（AST 全仓扫描证）。
    "scripts/phase27/run_libero_vla_stage.py": {570},
}


def _calls_by_attr(root_rel: str):
    """yield (relpath, lineno, attr) for every .upsert_pending(/.claim_pending( 调用。"""
    for py in REPO.rglob("*.py"):
        rel = py.relative_to(REPO).as_posix()
        if rel.startswith((".git/", "docs/")) or "__pycache__" in rel:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("upsert_pending", "claim_pending"):
                yield rel, node.lineno, node.func.attr


def test_s1_pending_write_ast_allowlist():
    offenders = []
    for rel, lineno, attr in _calls_by_attr(str(REPO)):
        if rel.startswith("tests/"):
            continue  # 测试自身任意使用
        allowed = PENDING_WRITE_ALLOWLIST.get(rel, set())
        if lineno not in allowed:
            offenders.append(f"{rel}:{lineno} .{attr}(")
    assert not offenders, (
        "pending_gates 写入旁路：除白名单 (path,lineno) 外不得出现 upsert/claim 调用：\n"
        + "\n".join(offenders))
    # 白名单自身必须真实存在（防文件变动后白名单变空头支票）
    for rel, lines in PENDING_WRITE_ALLOWLIST.items():
        found = {ln for r, ln, _ in _calls_by_attr(str(REPO)) if r == rel}
        assert lines <= found, f"{rel} 白名单行 {lines - found} 已不存在"


def test_p3_archive_chokepoint(tmp_path):
    store = PendingStore(tmp_path / "pending.db")
    t, g = "t0-reject-rounds", 1

    # claim 占位闸门：首次 True，并发第二次 False
    assert store.claim_pending(t, g, task_title="Q?") is True
    assert store.claim_pending(t, g) is False
    # 占位行补卡消息（生产由发送成功后回填）
    store.attach_message_ids(t, g, card_message_id="om-round1")

    # 第一轮真人 reject
    assert store.mark_decided(
        t, g, decision="reject_with_comments", source="card_form",
        human_notes="意见一：必须加域随机化边界") is True
    assert store.decision_exists(t, g, "reject_with_comments") is True
    assert store.decision_exists(t, g, "approve") is False

    # 归档：DECIDED 行带旧 card_message_id 整体进 history、主表消失
    assert store.archive_decided(t, g) is True
    assert store.get_pending(t, g) is None
    hist = store.list_history(t, g)
    assert len(hist) == 1
    assert hist[0]["status"] == "DECIDED"
    assert hist[0]["card_message_id"] == "om-round1"
    assert "意见一" in hist[0]["human_notes"]
    # H-5：归档后 UNION 并查仍认该终态（防二次推送绕过）
    assert store.decision_exists(t, g, "reject_with_comments") is True
    # PENDING 不存在，新一轮 claim 放行
    assert store.claim_pending(t, g) is True
    store.attach_message_ids(t, g, card_message_id="om-round2")
    assert store.mark_decided(
        t, g, decision="reject_with_comments", source="p2p_text",
        human_notes="意见二：补充接触阻尼区间") is True
    assert store.archive_decided(t, g) is True

    hist2 = store.list_history(t, g)
    assert [h["card_message_id"] for h in hist2] == ["om-round1", "om-round2"]
    assert "意见一" in hist2[0]["human_notes"]
    assert "意见二" in hist2[1]["human_notes"]
    assert {h["status"] for h in hist2} == {"DECIDED"}
    assert store.get_pending(t, g) is None
    store.close()


# ---------- 附录 A：tokens 列 + seq 语义 ----------

def test_ledger_tokens_columns_and_seq_semantics(bill_env, monkeypatch):
    tmp = bill_env["tmp"]
    ql.write_approval(batch_id="T0-CACHE", task=4, stage="coding_debug",
                      approved=12, beyond_normal=False, note="Task0 夹具批次")

    # (a) cache 两列入账（取不到才是 None；此处显式给值必须落账）
    def transport_cache(**kw):
        return _litellm_resp("补丁", in_tok=10, out_tok=4,
                             cache_read=7, cache_create=1)

    gw = _gateway(bill_env, transport=transport_cache)
    with billing_context(task=4, batch_id="T0-CACHE", thread_id="t0-tok"):
        gw.call("coding_debug", [{"role": "user", "content": "fix"}])
    rows = _int_rows(tmp)
    assert len(rows) == 1
    for col in ("tokens_cache_read", "tokens_cache_create"):
        assert col in rows[0]
    assert rows[0]["tokens_cache_read"] == 7
    assert rows[0]["tokens_cache_create"] == 1
    assert (rows[0]["tokens_in"], rows[0]["tokens_out"]) == (10, 4)
    assert rows[0]["ts_iso"].endswith("Z")  # P2：新行严格 UTC Z

    # (b) 内部 HTTP 重试 3 次仍只 1 整数行
    attempts = {"n": 0}

    def transport_retry(**kw):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ServiceUnavailableError(
                "503 unavailable", "anthropic", "glm-5.3-flash", None)
        return _litellm_resp()

    gw2 = _gateway(bill_env, transport=transport_retry)
    with billing_context(task=4, batch_id="T0-CACHE"):
        gw2.call("coding_debug", [{"role": "user", "content": "fix2"}])
    assert attempts["n"] == 3
    assert len(_int_rows(tmp)) == 2

    # (c) preflight 拦截（无批次凭据）：seq=null，不占整数行
    gw3 = _gateway(bill_env, transport=lambda **kw: pytest.fail("不得触网"))
    with billing_context(task=4, batch_id="T0-NO-SUCH"):
        with pytest.raises(R.GatewayPausedError):
            gw3.call("coding_debug", [{"role": "user", "content": "x"}])
    assert len(_int_rows(tmp)) == 2
    blocked = _blocked(tmp)
    assert len(blocked) == 1 and blocked[0]["seq"] is None

    # (d) 发网前失败（缺网关凭据）：同样 seq=null
    monkeypatch.delenv("SIMPRAXIS_LLM_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    gw4 = _gateway(bill_env, transport=lambda **kw: pytest.fail("不得触网"))
    with billing_context(task=4, batch_id="T0-CACHE", thread_id="t0-nocred"):
        with pytest.raises(R.MissingGatewayCredentialError):
            gw4.call("coding_debug", [{"role": "user", "content": "y"}])
    assert len(_int_rows(tmp)) == 2
    blocked2 = _blocked(tmp)
    assert len(blocked2) == 2 and all(r["seq"] is None for r in blocked2)

    # (e) callcache 命中：0 账行（真网关 + 真 runner，miss 一次后 kill-9 重放）
    # 传输全替身不触网；(d) 的 delenv 只验缺凭据路径，这里恢复夹具 token。
    monkeypatch.setenv("SIMPRAXIS_LLM_TOKEN", "task0-billing-fixture-key-0001")
    _runner_cache_hit_zero_rows(tmp, bill_env["map"])
    assert len(_int_rows(tmp)) == 3  # 只有 miss 那一轮新增 1 行


def _runner_cache_hit_zero_rows(tmp, map_path):
    """miss 实呼 1 账行；同 spec run_idx 重放命中缓存：0 新增账行。"""
    from orchestrator.common.callcache import CallReplay

    thread = "t0-cache-hit"
    wd = _write_workdir(tmp / "wd1", CONVERGING_SCRIPT)
    patch = json.dumps({"patches": [{"path": "fix.txt", "old": "NEEDS_FIX",
                                     "new": "PATCHED"}]})
    gw = R.ModelGateway(
        stage_models_path=map_path, sleep=lambda s: None,
        transport=lambda **kw: _litellm_resp(patch, in_tok=11, out_tok=5),
        ledger=QuotaLedger())
    cache = CallReplay(tmp / "replay_cache")

    def spec():
        return RunSpec(thread_id=thread, workdir=wd,
                       cmd=[sys.executable, str(wd / "script.py")],
                       telemetry_relpath="telemetry.json",
                       batch_id="T0-CACHE", billing_task=4, run_idx=1)

    r1 = AgentRunner(gw, FakeVector(), evidence_root=tmp / "ev",
                     call_cache=cache)
    rec = r1.run(spec())
    assert rec["status"] == "ok" and rec["coding_round"] == 1
    before_rows = len(_int_rows(tmp))
    assert before_rows == 3  # 前置两成功账行 + 本次 miss 一行

    # kill-9 形态：撤掉补丁效果与成功产物，缓存与证据保留
    (wd / "telemetry.json").unlink()
    (wd / "fix.txt").write_text("NEEDS_FIX", encoding="utf-8")
    r2 = AgentRunner(gw, FakeVector(), evidence_root=tmp / "ev",
                     call_cache=cache)
    rec2 = r2.run(spec())
    assert rec2["status"] == "ok" and rec2["coding_round"] == 1
    assert len(_int_rows(tmp)) == before_rows  # 命中：0 新增账行
    assert (wd / "fix.txt").read_text() == "PATCHED"


# ---------- 附录 A：callcache 指纹 ----------

def test_callcache_fingerprint_includes_stage_model():
    fp = request_fingerprint("同一句 prompt", None, {"max_tokens": 64},
                             stage="coding_debug", model="m-a")
    assert fp == request_fingerprint(
        "同一句 prompt", None, {"max_tokens": 64},
        stage="coding_debug", model="m-a")
    other_stage = request_fingerprint("同一句 prompt", None, {"max_tokens": 64},
                                      stage="macro_ideation", model="m-a")
    other_model = request_fingerprint("同一句 prompt", None, {"max_tokens": 64},
                                      stage="coding_debug", model="m-b")
    other_extra = request_fingerprint("同一句 prompt", None, {"max_tokens": 96},
                                      stage="coding_debug", model="m-a")
    assert len({fp, other_stage, other_model, other_extra}) == 4
    # 缺 stage/model（旧调用形态）也不得与带身份的指纹碰撞
    legacy = request_fingerprint("同一句 prompt", None, {"max_tokens": 64})
    assert legacy != fp


# ---------- 附录 A：冻结输入扩编 ----------

def test_freeze_inputs_extended():
    t1 = parse_track1()
    t2 = parse_track2()
    # 锁内适配（Task0）：计划 v1.2 写「7/6 条」，~/文档 原件实测两份均为 6 条，
    # 按逐字保真原则固化 6/6（不自造第 7 条），偏差已在 inputs.py 与 Task0 报告登记。
    # 锁内适配（RSI-S2-B2，2026-12-10）：用户扩充 track_2 至 11 题（单一真值
    # ~/文档/track_2_samples.txt；计划 RSI_S2B2 §0/AC-01 要求同步入仓并归档旧六题）。
    # 新文件以旧六题为字节前缀（前缀断言不变），题数/索引随 11 题更新。
    assert len(t1) == 6 and len(t2) == 11
    assert [e["index"] for e in t1] == list(range(1, 7))
    assert [e["index"] for e in t2] == list(range(1, 12))
    assert [e["name"] for e in t1] == [
        "ManiSkill", "mujoco", "Gazebo", "LIBERO", "RoboCasa", "IsaacLab-Arena"]
    for e in t2:
        assert len(e["question"]) >= 20

    # 前 2 条与扩编前父提交字节一致：旧文件去掉行尾空白行后必须是新文件的前缀。
    # 基线钉死不可变父提交 sha（非活 HEAD），断言才不会随提交自指恒真（L5-04）。
    for rel in ("inputs/tracks/track_1_samples.txt",
                "inputs/tracks/track_2_samples.txt"):
        old = subprocess.run(
            ["git", "show", f"{BASELINE_PARENT_SHA}:{rel}"], cwd=REPO,
            capture_output=True, check=True).stdout.rstrip(b"\n")
        new = (REPO / rel).read_bytes()
        assert old, f"{BASELINE_PARENT_SHA}:{rel} 为空，前缀比较无意义"
        assert len(old) < len(new), (
            f"{rel} 未扩编（基线应与新文件后缀有实质差异，否则前缀断言空洞）")
        assert new.startswith(old), (
            f"{rel} 前 2 条与基线 {BASELINE_PARENT_SHA} 版本出现字节差异")
    # 首行标题保留
    assert (REPO / "inputs/tracks/track_1_samples.txt").read_text().splitlines()[0] \
        == "Track 1: tools"


# ---------- 附录 A：md_escape 行首枚举 ----------

def test_md_escape_line_start_enum_and_pipe():
    assert md_escape("1. x").startswith("1\\. ")
    assert "\\." in md_escape("12. y")
    assert md_escape("- x").startswith("\\- ")
    assert md_escape("+ x").startswith("\\+ ")
    assert md_escape("| a |").startswith("\\|")
    # 换行后的行首同样转义
    out = md_escape("上文\n- b\n+ c\n| d |\n10. e")
    assert "\n\\- b" in out and "\n\\+ c" in out
    assert "\n\\| d " in out and "\n10\\. e" in out
    # 非行首结构字符不被过杀
    assert md_escape("a-b+c|d") == "a-b+c|d"
    assert md_escape("版本1. 说明") == "版本1. 说明"  # 不在行首的数字点不转义


# ---------- 附录 A：Phase 2 独立新账 ----------

def test_quota_phase2_independent_ledger(tmp_path, monkeypatch):
    p1 = tmp_path / "phase1"
    p2 = tmp_path / "phase2"
    (p1 / "quota").mkdir(parents=True)
    phase1_ledger = p1 / "quota/ledger.jsonl"
    sentinel = json.dumps({"seq": 99, "ts_iso": "2026-10-16T00:00:00+0000"})
    phase1_ledger.write_text(sentinel + "\n", encoding="utf-8")
    # 只读绊网：Phase 1 封存账及其目录在测试期不可写
    os.chmod(phase1_ledger, 0o400)
    os.chmod(p1 / "quota", 0o500)
    try:
        monkeypatch.setenv("SIMPRAXIS_PHASE1_ROOT", str(p1))
        monkeypatch.setenv("SIMPRAXIS_PHASE2_ROOT", str(p2))
        ledger = QuotaLedger()
        row1 = ledger.record("coding_debug", task=4, batch_id="T0-INDEP",
                              ok=True, model="fixture-model",
                              tokens_in=1, tokens_out=1)
        assert row1["seq"] == 1 and row1["ts_iso"].endswith("Z")
        QuotaLedger().record("coding_debug", task=4, batch_id="T0-INDEP",
                             ok=False, model="fixture-model",
                             err="fixture failure")
        new_path = p2 / "quota/ledger.jsonl"
        assert new_path.is_file()
        new_rows = [json.loads(l) for l in new_path.read_text().splitlines()]
        assert [r["seq"] for r in new_rows] == [1, 2]
        # Phase 1 封存账字节不动（新代码从未以写方式打开）
        assert phase1_ledger.read_text() == sentinel + "\n"
        assert not (p1 / "quota/counters.json").exists()
        assert not (p1 / "quota/approvals").exists()
    finally:
        os.chmod(p1 / "quota", 0o700)
        os.chmod(phase1_ledger, 0o600)


# ---------- S-2：密钥正则单一源 10+10 样本 ----------

S2_POSITIVES = [
    "hf_" + "a" * 20,
    "ghp_" + "b" * 20,
    "nvapi-" + "c" * 20,
    "ark-a" + "-" * 20,
    "sk-" + "d" * 24,
    "AKIA" + "0" * 16,
    "xoxb-" + "e" * 10,
    "-----BEGIN RSA PRIVATE KEY-----\n夹具\n-----END RSA PRIVATE KEY-----",
    # S-2 新堵盲区：JSON/env dump 形态（name 后带收尾引号）
    '{"access_token" : "' + "g" * 30 + '"}',
    "api_key='" + "f" * 30 + "'",
    "cli_" + "a" * 16,
]

S2_NEGATIVES = [
    "api_key='short'",
    'api_key="' + "z" * 23 + '"',                 # 23 字符，差 1
    'api_key="' + "z" * 30 + "'",                 # 左右引号不一致（\5 反向引用拒绝）
    'password = "' + "z" * 40 + '"',              # 名字不在密钥名集
    "hf_" + "a" * 19,                             # 差 1 字符
    "ghx_" + "b" * 20,                            # gh 后字母非法
    "sk-" + "d" * 23,                             # 差 1
    "AKIA" + "0" * 15,                            # 差 1 hex
    "xoxx-" + "e" * 10,                           # baprs 之外字母
    '{"token": "' + "g" * 40 + '"}',              # 裸 token 名不匹配
]


def test_s2_secret_patterns_positive_negative_samples():
    for i, sample in enumerate(S2_POSITIVES):
        hits = scan_text(sample)
        assert hits, f"正例 {i} 漏报：{sample[:40]}"
        assert contains_secret(sample)
    for i, sample in enumerate(S2_NEGATIVES):
        assert not scan_text(sample), f"负例 {i} 误报：{sample[:40]}"
        assert not contains_secret(sample)
    # redact 宽模式保留键名前缀（含新 JSON 形态的收尾引号与冒号空白）
    red = redact_text('{"access_token" : "' + "g" * 30 + '"}')
    assert red.startswith('{"access_token" : "') and "g" * 30 not in red
    # 严格口径与 shell 扫描同源（scan_secrets.sh 第 9 ERE 注释已声明同源）
    shell = (REPO / "scripts/verification/scan_secrets.sh").read_text()
    assert "access[_-]?token" in shell


# ---------- S-7：Task0b 起随 analyze_q2.py 迁入 KB 内容层 ----------
# 同名测试 test_s7_load_frame_missing_file_and_key 现位于
# solutions/track2_questions/02_lidar_weather/tests/test_analyze_q2_contract.py
# （在 KB 仓内随内容层 CI/手动 pytest 运行，引擎仓默认套件不再覆盖已删实现）。


# ---------- S-10：未分类重试等待预算 / 文本块信任 / .call_cache 落点枚举 ----------

def test_s10_unclassified_retry_uses_shared_wait_budget(bill_env):
    tmp = bill_env["tmp"]
    ql.write_approval(batch_id="T0-UNC", task=4, stage="coding_debug",
                      approved=4, beyond_normal=False, note="Task0 夹具")

    def boom(**kw):
        raise RuntimeError("未分类故障（夹具）")

    # max_total_wait=0：未分类错误的唯一一次重试也必须先过共享等待预算
    gw = _gateway(bill_env, transport=boom, max_attempts=50, max_total_wait=0.0)
    with billing_context(task=4, batch_id="T0-UNC"):
        with pytest.raises(R.GatewayError, match="等待预算"):
            gw.call("coding_debug", [{"role": "user", "content": "z"}])
    rows = _int_rows(tmp)
    assert len(rows) == 1 and rows[0]["ok"] is False  # 预算熔断按重试耗尽记一行
    assert not (tmp / "gwstate/quota_pause.json").exists()  # 上游故障不写配额暂停


def test_s10_text_block_trust_only_typed_text_blocks():
    body = {"content": [
        {"type": "text", "text": "A"},
        {"type": "thinking", "thinking": "不得当答案"},
        {"type": "tool_use", "id": "x", "text": "SHOULD_NOT_APPEAR"},
        "裸字符串块也不算",
        {"type": "text", "text": "B"},
    ]}
    assert R._message_text(body) == "AB"
    assert "SHOULD_NOT_APPEAR" not in R._message_text(body)

    resp = types.SimpleNamespace(choices=[types.SimpleNamespace(
        message=types.SimpleNamespace(content=[
            {"type": "text", "text": "C"},
            {"type": "thinking", "thinking": "x"},
        ]))])
    assert R._litellm_text(resp) == "C"
    assert R._message_text({"content": "纯字符串原样返回"}) == "纯字符串原样返回"
    assert R._message_text({"content": None}) == ""


CALL_CACHE_ALLOWLIST = {
    # Phase 2 Task2：RunSpec.max_coding_rounds 字段+注释纯位移（417→421），
    # 无新增 CallReplay 落点。
    # Task6 拆块出生（seq42-47 锁内适配，用户 2026-10-20 裁决）：ChunkSpec/
    # ChunkPromptContext/RunSpec 新字段 + 逐块校验/渲染模块级代码插入后纯位移
    # （421→632）；拆块路径复用同一 _replay_cache 构造点，无新增落点。
    # seq48 生产首验块0 冗长截断：CHUNK_MAX_CODE_CHARS 常量+机器校验+合同
    # 提示注入（+7），复审 NIT 超长 raise 折行（再 +1）后纯位移（632→641，
    # +8 行全在构造点之前），仍无新增落点。
    # 2026-10-21 守卫回提 20000→26000：值行同行改数字不增行，溯源注释 2 行
    # 扩为 7 行（净 +5）全在构造点之前，纯位移（641→646）；拆块路径仍复用
    # 唯一 _replay_cache 构造点，无新增落点。
    # 2026-10-21 run4 sentinel 围栏接缝：围栏常量/正则/扫描器/_extract_chunk
    # 模块级代码插入（含 docstring/注释，净 +169 行）全在构造点之前，纯位移
    # （646→815）；拆块路径仍复用唯一 _replay_cache 构造点，无新增落点。
    # 2026-10-21 三签修复：MAJOR-1 重名不回显（+3 注释/折行）+ LOW-1 围栏行
    # 尾类收紧注释（+3）全在构造点之前，纯位移（815→821）；LOW-4 注释改述
    # 刻意保持等行数，无新增落点。
    # 2026-10-22 run5 定向二拆：CHUNK_CLOSED_SPLIT_MAX_CHARS 常量、
    # ChunkBirthError.detail 构造器、_classify_closed_body 模块级纯函数、
    # _count_round_fragment_files 静态助手、run() 出生/失败分支接缝代码插入
    # （含 docstring/注释，净 +99 行）全在构造点之前，纯位移（821→920）；
    # 二拆是同一 raw 上的确定性本地计算，0 新增网关调用路径，无新增落点。
    # 2026-10-22 run6 sentinel 末位闸：ast 21 名子集 import/三函数纯 AST
    # 守卫/rc0 缺产物机器注记接缝（含 docstring/注释，净 +124 行）全在构造点
    # 之前，纯位移（920→1044）；拆块路径仍复用唯一 _replay_cache 构造点，
    # 0 新增网关调用路径，无新增落点。
    # 2026-10-23 run7 宿主托底：redact_for_model 包 import、STDERR_ONLY_TAIL_
    # CHARS/hook 常量、_detect_workdir_hook_pollution 助手、run() 卫生预检与
    # timeline 新键接缝（含 docstring/注释，净 +34 行）全在构造点之前，纯位移
    # （1044→1078）；shim 不经网关、0 新增 CallReplay 落点。
    # 2026-10-24 run7b 锚点反馈：PatchAnchorError 异常、_ANCHOR_* 常量与
    # chr 码表、_neutralize/_anchor_note/_append_anchor_feedback/
    # _coding_cap_reason helper、三 staging 投影函数（§3.2 整轮内存化）
    # 接缝（含 docstring/注释）全在构造点之前，初版纯位移（1078→1245）；
    # 锚点拒绝复用唯一 _replay_cache 构造点（同 raw 0 二次计费），0 新增
    # CallReplay 落点、0 新增网关调用路径（冻结规格 v1.0.1 §9.1）。
    # 同日行预算对账：非冻结注释/docstring/换行收紧后构造点纯位移
    # 1245→1207（冻结字面块逐字不动，净增行 +203→+146），语义零改。
    # 2026-10-24 run7b 提交 B（rc0 批次结构闸；锁内适配（批次结构闸，冻结
    # 设计 v1.0.1 E1，用户 2026-10-23「评审改闸后重跑」裁决，协议口径修正
    # 同源 Phase_1 L505②））：RunSpec 新字段 + 模型面六 helper/常量块插在
    # 两 appender 邻接空位、主循环扫描接线，唯一构造点纯位移 1207→1325；
    # 0 新增 CallReplay 落点、0 新增网关调用/kwargs 形变。
    # 2026-10-24 v1.4 修复环双通道（设计 .omc/handoffs/task6-ide-repair-
    # protocol-design.md §2.1-2.4）：PatchTransportError/围栏扫描器/三闸/
    # transport 反馈/函数源码注入/双通道 system 模块级与函数级代码插入
    # （含 docstring/注释）全在构造点之前，纯位移（1325→1846）；修复环
    # 复用同一构造点（同 raw 0 二次计费），runner 侧 0 新增落点。
    # 2026-10-24 三签 REVISE：MAJOR-1 JSON 候选剥离 helper/字段 + MAJOR-2
    # type-is 透传注释/P3-2 注释均在构造点之前，纯位移（1846→1882），
    # 0 新增落点。
    # 2026-10-25 Option 2（run25 host-shim 拓扑墙反馈入编码环，用户裁决
    # 「选择 option 2」，锁内适配）：RunSpec.shim_topology_check 字段、
    # _SHIM_* 常量/helper、扫描接线与 ChunkSpec 分层 docstring 改述全在
    # 构造点之前，纯位移（1882→1921，+37+2 行）；修复环复用同一构造点，
    # 0 新增 CallReplay 落点。
    # 攢批90：kimi-k3.1-pro 强制 temperature=1 锁内适配注释插入（+7 行）在
    # 构造点之前，纯位移（1921→1928），0 新增落点。
    # 攢批92（T8-D2 取证）：TEMPERATURE 1→0.6 注释扩写（probe E 单次出生
    # 截断取证）+ CODING_THINKING 常量（+10 行）全在构造点之前，纯位移
    # （1928→1938）；thinking 只改调用 kwargs/指纹，0 新增落点。
    # 攢批93：task8_fluid 挂 ChunkSpec 是 graph 侧改动，runner 本体零位移。
    # 攢批94（Task8 流体 coding 站增强召回）：CodingRecallSpec dataclass +
    # RunSpec.coding_recall 字段、_kb_block 参数化、_CODING_HINT_NOISE_RE/
    # _clean_coding_hint、_build_messages extra_kb 段与 run() 检索/透传接线
    # 全在构造点之前（含 docstring/注释，净 +86 行），纯位移（1938→2024）；
    # 额外检索是 VectorEngine.query_kb 本地嵌入调用，0 新增 CallReplay 落点。
    # 攢批95（Task8 流体 run8 非帧根因不可见实测墙）：FULL_SOURCE_* 预算常量、
    # _collect_full_source、RunSpec.repair_full_source、_build_messages 全文段
    # 与 run() 收集/透传接线全在构造点之前（净 +81 行），纯位移（2024→2105）；
    # 全文是 workdir 内只读注入，0 新增 CallReplay 落点/网关调用。
    # 攢批97（Task8 流体 run_2 跨 workdir 信息墙）：PRIOR_REF_* 预算常量、
    # _collect_prior_refs、RunSpec.repair_prior_refs、_build_messages 上一 run
    # 只读参考段与 run() 收集/透传接线全在构造点之前（净 +83 行），纯位移
    # （2105→2188）；跨 workdir 只读，0 新增落点/网关调用，补丁仍锁 workdir。
    # 攢批100（run_4 异名锚点 0 命中两连拒）：_replace_anchor_manifest +
    # collector anchors + 全文段白名单渲染全在构造点之前（净 +48 行），
    # 纯位移（2188→2236）；0 新增 CallReplay 落点/网关调用。
    # 攢批101（run_4 空 traceback 墙）：RunSpec.full_source_relpaths +
    # collector extra_relpaths 播种 + task8 工厂入口播种（净 +19 行），
    # 纯位移（2236→2255）；0 新增落点/网关调用。
    # 2026-10-29 评审修单 M-A：coding_call_cache_key 键形单一源纯函数
    # （含 docstring）插在常量区、构造点之前，纯位移（2255→2272，+17 行）；
    # 两处 cache_key f-string 改调同一函数，0 新增落点/网关调用，键串逐字节不变。
    # Phase 2.5 Task4（LEAD 方案 A）：RunSpec 五字段 + __post_init__ 插入
    # （+35 行）纯位移 2272→2307，构造表达式逐字未改；agentic 第六落点见下。
    # Phase 2.6 Task3（§T3.4-K）：RunSpec 第 6 个 agentic 字段 agentic_config
    # （+5 行含溯源注释，全在构造点之前）纯位移 2307→2312；构造表达式
    # CallReplay(phase1_root() / ".call_cache") 逐字未改，0 新增落点。
    # 2026-11-14 代码评审 CR-02/CR-21（子进程环境白名单 + 进程组 kill/有界
    # 输出，+85 行，全在构造点之前）纯位移 2312→2397；复核补丁（渲染后端
    # 环境变量，+45 行）再位移 2397→2442；构造表达式逐字未改，0 新增落点、
    # 0 新增网关调用。
    ("orchestrator/agent_runner/runner.py", 2442),
    # 2026-10-24 v1.4 transport probe（设计 §2.6）：NEW 模块自带第 5 落点——
    # run_probe 默认 CallReplay(phase1_root()/.call_cache)（第 5 处，设计
    # §2.6 缓存键契约逐字；测试注入 tmp CallReplay 零触生产缓存）。
    # 2026-10-25 仪器保真修复（PROBE_SYSTEM 镜像生产 begin 示例，seq=121
    # FAIL 诊断；critic MINOR-1 注释措辞修）：模块头注释+文案扩容纯位移
    # （162→177），0 新增落点。
    ("orchestrator/agent_runner/transport_probe.py", 177),
    # Task0b：ENGINE_SCENARIOS template→solution_id + resolver.stage 插入后
    # 纯位移（task7 330→331、task8 424→428），无新增 CallReplay 落点。
    # Task4：frames.contact_window_plan 并行接缝注入纯位移
    # （task7 331→340、task8 428→431），无新增 CallReplay 落点。
    # Task6：make_evaluate_seam 加参 + active-only 视觉闸插入，skip 分支不
    # 构造 CallReplay，落点仍为唯一一处（431→475 纯位移），无第六落点。
    ("orchestrator/graph/task7.py", 340),
    ("orchestrator/graph/task8.py", 475),
    # Phase 2 Task1：S-5 有意关闭——macro 方向步加调用级重放
    # （key macro_{thread}_r{round}_a{attempt}，同一 phase1 .call_cache）。
    # Phase 2 Task2：ascent_claims 校验+批判段注入纯位移（422→506），落点不变。
    # 攢批89：glm-5.3 强制思考锁内适配注释+MACRO_TIMEOUT_S 常量插入纯位移
    # （506→522），0 新增落点。
    # Phase 2.5 Task6：planner 四路召回接缝（planner import、PLANNER_SECTION_*
    # 常量、_POLICY_REQUIREMENT、三段题面 builder、build_planner_first_messages）
    # 全在构造点之前，纯位移（522→727，+205 行）；规划路径复用同一 macro
    # _replay_cache 构造点（每候选轮 1 次 macro 调用，键形 macro_ 不变），
    # 0 新增 CallReplay 落点、0 新增网关调用路径。
    ("orchestrator/direction/setter.py", 727),
    # Phase 2.5 Task4（AC-T4-13，LEAD 2026-10-29 方案 A 裁决）：agentic
    # 组合根适配器的默认缓存落点——同一 phase1_root()/.call_cache 目录，
    # 键空间独立（agentic-v2- 前缀，与 coding_/macro_ 零交集）；测试注入
    # tmp CallReplay 零触生产缓存。第六落点。同批未提交窗口内模块头 docstring
    # 措辞修订纯位移（151→152，+1 行），构造表达式逐字未改，0 新增落点。
    # 2026-10-30 T4 评审返修 M5：只读 seq 读取器 build_seq_provider +
    # quota_ledger 导入块插入，纯位移（152→190，+38 行），0 新增落点。
    # Phase 2.6 Task0（T0.4-G，D26-21）：build_seq_provider 增 ledger 形参、
    # docstring 扩写与惰性命名空间回退（phase25→phase26，防「读错账把实呼记成
    # 缓存命中」），全部在构造点之前，纯位移（190→197，+7 行）；构造表达式
    # 逐字未改，0 新增落点、0 新增网关调用。
    # Phase 2.6 Task3（F1–F4）：TOOL_NAMES 10→12、expr 授予解析与
    # agentic_config 类型校验全部插在构造点之前（+32 行），纯位移
    # 197→229；构造表达式逐字未改，0 新增落点。
    # Phase 2.7 Task0（锁内适配 L-8）：build_seq_provider 缺省命名空间随活跃账
    # 换期（phase26→phase27，phase26 已封存）+ docstring 多 1 行，全部在构造点
    # 之前，纯位移（229→230）；构造表达式逐字未改，0 新增落点、0 新增网关调用。
    # Phase 2.7 Task3（D3-7）：默认 CallReplay 处的键空间注释由 2 行扩为 4 行
    # （agentic-v2-/v3-/v4- 三纪元前缀分隔，说明 v4 键空间天然为空），全在构造点
    # 之前，纯位移（230→232）；构造表达式 `CallReplay(phase1_root() / ".call_cache")`
    # 逐字未改，0 新增落点、0 新增网关调用。
    # Phase 2.8.1 T3（P281-3，计划 §7.2）：`run_agentic_for_runspec` 新增
    # ``ledger`` 关键字 + 「显式账本必须显式隔离缓存」守卫（+9 行），
    # ``build_seq_provider`` docstring 补 Phase 2.8.1 段（+4 行）与换期注释
    # （+3 行）——全部在构造点之前，纯位移（232→252）；构造表达式
    # `CallReplay(phase1_root() / ".call_cache")` 逐字未改，0 新增落点、
    # 0 新增网关调用（AC-P281-3-03 另以行为断言锁死该路径）。
    # RSI-R0 T1（锁内适配）：`build_seq_provider` 缺省账再换期 phase281 → rsi_r0
    # （docstring +4 行、注释 +2 行），全在构造点之前，纯位移（252→257）；
    # 构造表达式逐字未改，0 新增落点、0 新增网关调用。
    ("orchestrator/agentic/wiring.py", 257),
    # Phase 2.8.1 T4（P281-4，计划 §8.5.4 / AC-P281-4-10）：实验 Trial 流水线
    # 的**第七落点**——每 Trial 一个独享缓冲目录 `<trial>/call_cache/`
    # （构造表达式 `CallReplay(base / "call_cache")`，`base` 即该 Trial 目录）。
    # 这一处与其余六处的**形态不同是设计要求**，不是漏改：AC-P281-4-10 要求
    # 「两个 Trial 的缓存目录不同、同名 key 不串」，把它指向全局
    # `phase1_root()/.call_cache` 会让跨 Trial 缓存命中（STOP-10）。
    # 故本落点由 CALL_CACHE_ARG_FORMS 单独钉形态（见下），其余六处的
    # 「必须落在 Phase 1 封存目录」断言不变。
    # Phase 2.8.1 T6（P281-6，计划 §10）：`_DryRunGateway` 罐头自证、`_deliver_birth`、
    # `_repro` 容器形态、`backfill_contract` 接线四段（含 docstring/注释，净 +67 行）
    # 全在构造点之前，纯位移（898→965）；构造表达式 `CallReplay(base / "call_cache")`
    # 逐字未改，0 新增 CallReplay 落点、0 新增网关调用路径（干跑走的是同一构造点）。
    # Phase 2.8.1 T7b（P281-7b，A7-8/A7-10）：`run_trial(batch_id=…)` 票号贯通
    # （`_ensure_approval` 分支 + docstring，+9 行，A7-8 `b2d9f52`）与
    # `_build_runspec(batch_id=)` / `TrialBudget(batch_id=)` / 两处
    # `telemetry.observed(..., batch_id=)`（+10 行，A7-10 `c6bfa9c`）全在构造点
    # 之前，纯位移（965→984，+19 行）；构造表达式 `CallReplay(base / "call_cache")`
    # 逐字未改，0 新增 CallReplay 落点、0 新增网关调用路径。
    # **教训（本行踩到）**：这两次提交都没同步改本表，冷跑套
    # `test_s10_call_cache_landing_sites_enumerated` 红（差集恰是 965 vs 984）。
    # 改 `trial_harness.py` 任何构造点之前的行都必须同步这张表。
    # 2026-11-14 代码评审 CR-05（复现件清理，+17 行在构造点之前）纯位移
    # 984 → 1001；构造表达式逐字未改，0 新增落点。
    ("orchestrator/benchmark/phase281/trial_harness.py", 1001),
}


#: 每个落点允许的构造实参**形态**（2026-11-07 Phase 2.8.1 T4 起分型）。
#: 缺省（未列在此表的落点）：必须是 `phase1_root()/.call_cache` —— 禁新开
#: 第二**全局**落点。列在此表的落点按**逐字形态**钉死，既不许退化成全局
#: 目录（跨 Trial 命中），也不许换成别的局部路径（旁路 Trial 隔离）。
CALL_CACHE_ARG_FORMS = {
    "orchestrator/benchmark/phase281/trial_harness.py": "base / 'call_cache'",
}


def test_s10_call_cache_landing_sites_enumerated():
    found = {}
    for py in REPO.rglob("*.py"):
        rel = py.relative_to(REPO).as_posix()
        if rel.startswith("tests/") or "__pycache__" in rel:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "CallReplay":
                found[(rel, node.lineno)] = ast.unparse(node.args[0])
    assert set(found) == CALL_CACHE_ALLOWLIST, (
        "生产 CallReplay 落点只允许这七处："
        f"{sorted(set(found) ^ CALL_CACHE_ALLOWLIST)}")
    # 形态分型（Phase 2.8.1 T4 起）：六处全局落点必须显式落在 Phase 1 封存的
    # phase1_root()/.call_cache（禁新开第二全局落点）；表内特殊的第七处按
    # 逐字形态钉死（实验 Trial 独享目录，禁退化成全局/别的局部路径）。
    for (rel, lineno), arg_src in found.items():
        expected = CALL_CACHE_ARG_FORMS.get(rel)
        if expected is not None:
            assert arg_src == expected, (rel, lineno, arg_src)
            continue
        assert "phase1_root()" in arg_src and ".call_cache" in arg_src, arg_src


# ---------- quota_pause v2 schema 冻结（12 键 + 写件断言） ----------

def test_quota_pause_v2_schema_freeze(tmp_path, monkeypatch):
    assert len(QUOTA_PAUSE_SCHEMA_V2_KEYS) == 12
    assert len(set(QUOTA_PAUSE_SCHEMA_V2_KEYS)) == 12  # 无重复键

    tpl = json.loads((REPO / "scripts/milestone2"
                      / "quota_pause_schema_v2.template.json").read_text())
    assert tpl["schema_version"] == 2
    assert tuple(tpl["keys"]) == QUOTA_PAUSE_SCHEMA_V2_KEYS  # 键序也锁
    assert "QUOTA_PAUSE_SCHEMA_V2_KEYS" in tpl["freeze_rule"]
    assert "0600" in tpl["install"]
    # 仓库内模板必须保持空白签收（真签收件在仓外 phase2/quota，绝不入 git）
    assert tpl["user_signoff"]["signed_by"] == ""
    assert tpl["user_signoff"]["decision"] == ""

    # 写件路径实测：写出的 quota_pause.json 键集与键序恰为 12 键常量
    monkeypatch.setenv("SIMPRAXIS_GATEWAY_STATE", str(tmp_path / "gwstate"))
    state = ql._write_budget_pause(
        "task_hard_cap", {"task": 4, "task_used": 24, "task_hard_cap": 24},
        stage="coding_debug", scope="task", affected_stages=["coding_debug"])
    assert tuple(state) == QUOTA_PAUSE_SCHEMA_V2_KEYS
    written = json.loads((tmp_path / "gwstate/quota_pause.json").read_text())
    assert tuple(written) == QUOTA_PAUSE_SCHEMA_V2_KEYS
    assert written["schema_version"] == 2 and written["scope"] == "task"


# ---------- Task6 单任务硬顶自批提顶（§6.3，2026-10-16 用户自主授权） ----------

def test_task6_cap_98_to_106_and_hard_cap_122_to_128_phase2():
    """Task6 局部硬顶八次自批提顶（授权依据：2026-10-16 用户预算自主授权 +
    Phase_2_Plan_detailed.md §6.3）：前六次 16→24→40→48→56→80→86、
    HARD_CAP 80→104→112 的完整溯源见 git 历史（commits
    df1c0a9/7a03a05/f918239/2835189/1ac430d/32bb213 及 T6-B5/6/7/9
    控制票），此处只钉当前值。
    第七次（2026-10-22，run5 定向二拆）：run4 三次出生全败于 n=6 体积合同
    ——sentinel 通道 11/11 正常，但闭合块实测 19492/18029/20141 chars 全部
    越过 18000 单片窗（run4 三次失败点，无一次进入语法轴）。用户裁决
    「接缝加固后 run4」收口为 run5：引擎侧新增 _classify_closed_body
    确定性纯函数，对 18001–36000 的多行闭合件机器二拆（0 新增网关调用
    路径——分类是同一 raw 返回后的本地计算，class3 原文在调用点已缓存，
    重放 0 重付）；模型面仅 H1 一行 bullet 改写，n=6/32768/温度/种子/Q1
    界全部不动。重挂信封 21 seq（与 run4 同口径：出生最坏 3×6=18+出生后
    至多 2 轮单补丁修复+kill-9 重放 1）：ledger 实况 106 行/100 seq，
    task6 已用 76（61 ok + 15 ok=false，ok=false 同样烧 seq）→
    76+21=97≤98（余量 1）；全局 100+21=121≤122（余量 1）。
    故 task6 86→98、HARD_CAP 112→122（全局硬顶第三次提）；
    NORMAL_BUDGET 60 不动；4·7·8 任务顶不动；CHUNK_MAX_CODE_CHARS 18000
    单片窗不动，新增 CHUNK_CLOSED_SPLIT_MAX_CHARS=36000 行政顶
    （=2×18000；算术定义域上界 36001，唯一点 {18000}）。
    控制票 T6-B10-run5-frag 21 额 beyond_normal，LEAD 自批（常量先于票
    落地：write_approval 硬门 used+approved>HARD_CAP 需新值在位）。
    第八次（2026-10-22，run6 付费 r1）：G4 召回活探针实证 run5 终态
    human_failure 节点 2026-10-22T06:00:41Z 追加真实学习行 24681e47…
    （与 ledger seq107 同秒 coding_debug ok），缓存键同而指纹含 learning
    渲染块，r1 六块必 miss——零付费重放前提证伪，矛盾即结论（硬规则 7，
    禁删学习行/伪造指纹）；kb 面 6/6 逐字节相等，漂移仅 learning 一进一出
    （设计终稿 task6-sentinel-seam-design.md §15.8.3/LEAD 裁决 4）。run6
    改付费 r1，新票 T6-B10-run6-paid-r1 批 19 额 beyond_normal（最坏信封
    6 r1 付费重出+6 r2 拆块重生+6 r3+1 kill-9 节点重放）。账实 113 行/
    int-seq 107/task6 83（68 ok+15 ok=false）：全局 107+19=126≤128
    （余量 2）、task6 83+19=102≤106（余量 4）、批次 0+19=19 恰顶。
    故 task6 98→106、HARD_CAP 122→128（全局硬顶第四次提）；常量先于票
    落地。非模型变更、硬规则 1 不触发，模型 ID、NORMAL_BUDGET 60、
    4·7·8 任务顶、CHUNK_MAX_CODE_CHARS 18000/CHUNK_CLOSED_SPLIT_MAX_CHARS
    36000、n=6、温度、种子、Q1 界全部不动。旧第七次值 98/122（票
    T6-B10-run5-frag、算术 100+21=121≤122、76+21=97≤98）作为 git 历史
    保留在本段叙述里——算术随真实提顶平移，非放水。
    第九次（2026-10-25，run8 修复环 v1.4 首跑）：探针 T6-B12 两实呼
    （seq121 仪器缺陷 FAIL + 保真修复后 seq122 PASS）后账实 int-seq 122/
    task6 98；新票 T6-B13-run8 approved=8 beyond_normal（镜像 run7 信封：
    5 coding 轮帽+2 节点重放 miss+1 储备），122+8=130 越旧顶 128 须抬顶。
    三门算术：全局 122+8=130≤136、task6 98+8=106≤106（恰顶）、批次 0+8=8
    恰顶；常量先于票落地。授权链：规则 2（含提高项目总预算）+ 用户当次
    报备确认（run8 启动方案含 128→136）。task6 顶 106 不动，只提全局门。
    第十次（2026-10-25，run8 烧满续跑；同日第九次后数小时）：T6-B13-run8
    实跑烧满——seq123-128 V2 出生 round1 六 chunk 全 ok 但组装闸顶层
    def/class 重名硬失败（applied=[]，整轮重生），round2 chunk0/1
    （seq129/130）后批 8/8 用满且 task6 恰顶 106/106，chunk2 preflight
    双触顶（reason=task_hard_cap，seq=None blocked 行占批不占实呼），
    GatewayPausedError 原样穿透 rc=1（cli 设计不包装成 human_failure），
    线程形状干净（latest=KEEP/ns0=5/writes=1）。续跑：resume 重启
    agent_run run_idx=1，callcache r1_round1_chunk0-5 + r1_round2_chunk0-1
    指纹命中确定性重放（0 实呼），新付费自 round2 chunk2（seq131）起。
    新票 T6-B14-run8b approved=8（round2 余 4 chunk+exec 修复至多 2+储备 2）。
    三门算术：全局 130+8=138≤148、task6 106+8=114≤118、批次 0+8=8 恰顶。
    故 task6 106→118、HARD_CAP 136→148（全局硬顶第五次提）；常量先于票
    落地。非模型变更、硬规则 1 不触发，模型 ID、NORMAL_BUDGET 60、
    4·7·8 任务顶、CHUNK 窗、n=6、温度、种子、Q1 界全部不动。
    第十一次（2026-10-25，run8c 烧满续跑；同日第十次后约一小时）：
    T6-B14-run8b 烧满 8——r1 全命中重放 0 实呼，seq131-133 round2 c2-c4
    （c4 本地围栏校验拒 → 整轮重生），seq134-138 round3 c0-c4，c5 写 req
    后批顶拦。T6-B15-run8b2 approved=4：seq139-142 却为 round1 重生
    c0-c3 指纹失配重付（run8b 命中 ∧ run8c 失配 ∧ 所有可见输入逐一比对
    全同，矛盾三角未破；对照件快照 anomaly_run8c_round1_repay_*），
    c4 写 req 后 task_hard_cap 118>=118 拦停。引擎侧实证：chunked birth
    每块 prompt 经 previous_code 携带前序块提取码，c0 重付后 c1-c4
    级联失配（同索引体积差 +241/+3464/+2883/+7989 字节非单调，恰符
    前块响应长度波动）；c0 首笔根因留 run8d 新旧 req 字节 diff 定位。
    新票 T6-B16-run8d approved=18（A 预测 c0-c3 命中+c4/c5 收尾 2+
    round2/3 整轮重生 ≤12+exec 修复 ≤2+储备 ≤2）。三门算术：全局
    142+18=160≤168、task6 118+18=136≤138（打满后余 2）、批次 0+18=18
    恰顶。故 task6 118→138、HARD_CAP 148→168（全局硬顶第六次提）；
    常量先于票落地。非模型变更、硬规则 1 不触发，模型 ID、NORMAL_BUDGET
    60、4·7·8 任务顶、CHUNK 窗、n=6、温度、种子、Q1 界全部不动。
    第十二次（2026-10-25，run9 烧满续跑；同日第十一次后数小时）：V2
    出生后 exec 死点逐层推进——run8d round4 runpy 重入修 NameError
    run_batch、round5 transport 拒帽尽；倒带 run9（V2 在世免重生）修复环
    五轮烧满 T6-B17-run9 approved=5（seq155-159：r1 tool-call 残片
    transport 拒、r2-r5 四段补丁全 applied，V2 84398→90580B，exec 末次
    死点 KeyError in_swing——gait 状态机缺键，仿真已真跑 ~400 FPS 数秒，
    修复环确在收敛），5 轮帽尽 human_failure rc=3（设计内终态）。
    run10 票 approved=5 若不抬顶，第 4 笔写后 task_used=138 即触
    138>=138 拦、实际只能烧 3 笔；全局 159 距 168 亦仅余 9，run11 必再
    触。新票 T6-B18-run10 approved=5 beyond_normal，预扩三轮修复帽信封
    15（run10/11/12 各 5；V2 在世免重生、evaluate 零视觉实呼、每轮独立
    票）。三门算术：全局 159+15=174≤176、task6 135+15=150≤152（打满后
    余 2）、批次 0+5=5 恰顶。故 task6 138→152、HARD_CAP 168→176（全局
    硬顶第七次提）；常量先于票落地。非模型变更、硬规则 1 不触发，模型
    ID、NORMAL_BUDGET 60、4·7·8 任务顶、CHUNK 窗、n=6、温度、种子、
    Q1 界全部不动。
    第十三至十六次（2026-10-25，run12/15/18/21 烧满或卫生拦停续跑；同日
    十二次后连续四提，raise 提交 f25a4c3/5e6dc99/4484552/953a8a4 当时漏更
    本用例，本提交按平移协议补齐断言+溯源）：run12 烧满 152→167/176→190
    （十三）、run15 卫生预检拦停 167→182/190→205（十四）、run18 烧满
    182→197/205→220（十五）、run21 批次首次 exit 0 197→212/220→235（十六）。
    run22-24 推进至 run24 突破（seq227-229：telemetry schema v1+9 局物理
    序列全非零+evaluate），run25 撞 host-shim 拓扑墙惰停（0 实呼 delta=0）；
    终态账实 int-seq 229/task6 205。run26 票 T6-B34 approved=5：229+5=234
    ≤235（余 1）、205+5=210≤212（余 2）、批次 0+5=5 恰顶——当前顶下唯一
    剩余槽，run27 前须第十七次自批抬顶。常量先于票落地。非模型变更、硬
    规则 1 不触发，模型 ID、NORMAL_BUDGET 60、4·7·8 任务顶、CHUNK 窗、
    n=6、温度、种子、Q1 界全部不动。旧第十二次值 152/176 与算术 159+15/
    135+15 随真实提顶下线——算术随真实提顶平移，非放水。
    第十七次（2026-10-26，run26 后；配套全局硬顶第十二提）：run26 是
    Option 2 首次实跑（894aa77 反馈入编码环），5 轮 req 全含拓扑反馈、
    模型侧 4/5 轮响应格式劣化（r1 锚点 miss、r2 工具调用 XML、r4 重复
    循环、r5 空 patches），seq230-234 五笔全 ok 烧满修复帽，rc=3
    human_failure；终态账实 int-seq 234/task6 210。同日完成拓扑墙定源
    诊断（strace execve 逐字节取证 diag_topo_run26：import genesis →
    mujoco.glfw → glfw 包底 _load_library spawn `python -c` ctypes 版本
    探针恒 +1 条 site=idle label=-c，模型侧不可满足）并落 LEAD 宿主平台
    托底（PYGLFW_LIBRARY，攒批第 66 条）。run27 票 T6-B35 approved=5：
    234+5=239≤250（余 11）、210+5=215≤227（余 12）、批次 0+5=5 恰顶。
    故 task6 212→227、HARD_CAP 235→250（预扩三轮修复帽 15：234+15=249
    ≤250 余 1、210+15=225≤227 余 2）。常量先于票落地。非模型变更、硬
    规则 1 不触发，模型 ID、NORMAL_BUDGET 60、4·7·8 任务顶、CHUNK 窗、
    n=6、温度、种子、Q1 界全部不动。旧第十六次值 212/235 随真实提顶下线。
    第十八次（2026-10-26，Task7 Stage1 run2 熔断后续跑；配套全局硬顶第
    十三提 250→265、task7 顶 16→24）：Task7 B 线首启（攢批71 CLI 接线+
    攢批72 compose env 插值修复）。run1 真人 Gate1 批后 5 轮出生爬墙
    （libero.envs→libero.libero.envs→easydict→gym→gym 版本→robosuite
    mujoco 关节类型断言真兼容墙），RunSpec 帽尽 human_failure（学习行
    42b7de2b）；run2 seq242 ok 后触 T7-M1 批次帽 3/3 熔断
    （batch_budget_reached，GatewayPausedError rc=1 线程形状干净）。
    账实 int-seq 242/task7 8。续跑票 T7-M2(macro 3)+T7-C2(coding 8)=11。
    三门算术：全局 242+11=253≤265（余 12）、task7 8+11=19≤24（余 5）、
    批次 0+N 恰顶。常量先于票/恢复落地。非模型变更、硬规则 1 不触发，
    模型 ID、NORMAL_BUDGET 60、4·6·8 任务顶、CHUNK 窗、n=6、温度、种子、
    Q1 界全部不动。旧第十七次值 212/250 随真实提顶下线。
    本用例钉死当前提顶值、Phase 2 覆盖 Phase 1 的并集语义、全局双门
    （常态 60 门十次提顶始终未动），以及 run5/run6 冻结文件 sha256。
    0 联网。
    """
    import hashlib

    from orchestrator.agent_runner.runner import (
        CHUNK_CLOSED_SPLIT_MAX_CHARS,
        CHUNK_MAX_CODE_CHARS,
    )
    from orchestrator.gateway.quota_ledger import (
        HARD_CAP,
        NORMAL_BUDGET,
        PHASE2_TASK_CAPS,
        TASK_HARD_CAPS,
    )

    # 单块机器窗钉位（run4 26000→18000，字符口径），run5 不动；run5 新增
    # 闭合件二拆行政顶 36000=2×18000，防值漂移。
    assert CHUNK_MAX_CODE_CHARS == 18000
    assert CHUNK_MAX_CODE_CHARS != 26000       # run3 旧窗随 n=6 接缝下线
    assert CHUNK_CLOSED_SPLIT_MAX_CHARS == 36000
    assert CHUNK_CLOSED_SPLIT_MAX_CHARS == 2 * CHUNK_MAX_CODE_CHARS
    assert PHASE2_TASK_CAPS == {4: 24, 6: 227, 7: 76, 8: 140}
    # Phase 2 字典覆盖 Phase 1 并集语义：task=6 当前顶 227（第十七次自批）；
    # task=4 仍为 24（覆盖 Phase 1 的 8）；task=7 当前顶 76（第二十五次自批
    # 68→76，2026-10-27 r25 重生修复环续窗，T7-C11 8/8 熔断后续窗票 T7-C12
    # 67+8=75≤76）；task=8 当前顶 140（第三十七次自批 122→140，2026-10-28
    # run_5 C7：用户裁决「C7合同强化后再战」，T8-C11 出生最坏 12+8=20，
    # 115+20=135≤140）。
    assert TASK_HARD_CAPS[6] == 227
    assert TASK_HARD_CAPS[6] != 212           # 十六次旧顶随第十七次提顶下线
    assert TASK_HARD_CAPS[6] != 197           # 十五次旧顶随第十六次提顶下线
    assert TASK_HARD_CAPS[6] != 182           # 十四次旧顶随第十五次下线
    assert TASK_HARD_CAPS[6] != 167           # 十三次旧顶随第十四次下线
    assert TASK_HARD_CAPS[6] != 152           # 十二次旧顶随第十三次下线
    assert TASK_HARD_CAPS[6] != 138           # run9 旧顶保持下线
    assert TASK_HARD_CAPS[6] != 118           # run8c 旧顶保持下线
    assert TASK_HARD_CAPS[6] != 106           # run8 首跑旧顶保持下线
    assert TASK_HARD_CAPS[6] != 98            # run5 旧顶保持下线
    assert TASK_HARD_CAPS[4] == 24
    assert TASK_HARD_CAPS[7] == 76 and TASK_HARD_CAPS[8] == 140
    assert TASK_HARD_CAPS[8] != 122           # 第三十五次旧顶随第三十七次自批下线（run_5 C7 哨兵/峰值合同强化，122→140；第三十六次 T8-C10 未抬顶）
    assert TASK_HARD_CAPS[8] != 98            # 第三十三次旧顶随第三十五次自批下线（run_5 合同 v2 单体运动学壶，98→122）
    assert TASK_HARD_CAPS[8] != 82            # 第三十二次旧顶随第三十三次自批下线（run_4 C6 触批次帽+攢批100 锚点白名单，82→98）
    assert TASK_HARD_CAPS[8] != 72            # 第三十一次旧顶随第三十二次自批下线（D10 二次熔断后用户裁决再授权 run_4 换打法 72→82）
    assert TASK_HARD_CAPS[8] != 66            # 第二十八次旧顶随第三十一次自批下线（D10 真人还案 run_3 续窗 66→72）
    assert TASK_HARD_CAPS[8] != 40            # 第二十七次旧顶随第二十八次自批下线（攢批95 续窗 40→66）
    assert TASK_HARD_CAPS[8] != 16            # task8 M2 原始顶随第二十七次自批下线（fluid Stage1 16→40）
    assert TASK_HARD_CAPS[7] != 68            # 二十四次旧 task7 顶随第二十五次下线
    assert TASK_HARD_CAPS[7] != 60            # 二十二次旧 task7 顶随第二十四次下线
    assert TASK_HARD_CAPS[7] != 52            # 二十一次旧 task7 顶随第二十二次下线
    assert TASK_HARD_CAPS[7] != 44            # 二十次旧 task7 顶随第二十一次下线
    assert TASK_HARD_CAPS[7] != 36            # 十九次旧 task7 顶随第二十次下线
    assert TASK_HARD_CAPS[7] != 24            # 十八次旧 task7 顶随第十九次下线
    assert TASK_HARD_CAPS[7] != 16            # 十七次旧 task7 顶随第十八次下线
    # 顺带钉死全局双门：常态 60 始终未动；硬顶 380 是第二十八次自批
    # （2026-10-28 Task8 fluid run8 帽尽 + 攢批95 全文可见续窗，350→380；
    # 此前 350 为第二十七次，310 为第二十三次，290 为第十九次，2026-10-26
    # 十三至十九次连续七提 176→190→205→220→235→250→265→290）后的值。
    assert NORMAL_BUDGET == 60
    assert HARD_CAP == 450
    assert HARD_CAP != 430                    # 三十五次旧全局顶随第三十七次自批下线（run_5 C7 哨兵/峰值合同强化，430→450；第三十六次 T8-C10 未抬顶）
    assert HARD_CAP != 406                    # 三十三次旧全局顶随第三十五次自批下线（run_5 合同 v2 单体运动学壶，406→430；第三十四次 T8-C8 未抬顶）
    assert HARD_CAP != 390                    # 三十二次旧全局顶随第三十三次自批下线（run_4 C6 14 呼触批次帽，攢批100 续窗 390→406）
    assert HARD_CAP != 380                    # 二十八次旧全局顶随第三十二次自批下线（D10 二次熔断后再授权 run_4 换打法 380→390）
    assert HARD_CAP != 350                    # 二十七次旧全局顶随第二十八次下线（攢批95 续窗 350→380）
    assert HARD_CAP != 310                    # 二十三次旧全局顶随第二十七次下线（Task8 fluid 310→350）
    assert HARD_CAP != 290                    # 十九次旧全局顶随第二十三次下线
    assert HARD_CAP != 265                    # 十八次旧全局顶随第十九次下线
    assert HARD_CAP != 250                    # 十七次旧全局顶随第十八次下线
    assert HARD_CAP != 235                    # 十六次旧全局顶随第十七次下线
    assert HARD_CAP != 220                    # 十五次旧全局顶随第十六次下线
    assert HARD_CAP != 205                    # 十四次旧顶随第十五次下线
    assert HARD_CAP != 190                    # 十三次旧顶随第十四次下线
    assert HARD_CAP != 176                    # 十二次旧顶随第十三次下线
    assert HARD_CAP != 168                    # 十一次旧全局顶保持下线
    assert HARD_CAP != 148                    # run8c 旧顶保持下线
    assert HARD_CAP != 136                    # run8 首跑旧顶保持下线
    assert HARD_CAP != 128                    # 第九次前旧顶保持下线
    assert HARD_CAP != 122                    # run5 旧全局顶保持下线
    assert HARD_CAP != 104                    # run3 旧全局顶保持下线
    # run27 信封算术对账（全局 239≤265 余 26/task6 215≤227 余 12/批次 5 恰顶）：
    # 账实 int-seq 234/task6 210（run26 T6-B34 五笔全 ok 终态，rc=3
    # human_failure）；第十七次抬顶后预扩三轮修复帽 15（234+15=249≤265、
    # 210+15=225≤227）。第十八/十九次抬顶只动全局门与 task7 顶，task6 顶不动，
    # run27 算术继续成立（HARD_CAP 随第十九次到 290）。
    assert 234 + 5 <= HARD_CAP == 450
    assert 210 + 5 <= TASK_HARD_CAPS[6] == 227
    # Task7 Stage1 run2k 修复环续窗信封算术（第二十四次自批，task7 60→68，
    # HARD_CAP 310 不动）：账实 int-seq 293/task7 59（绿缝 seq287-290 四连 ok +
    # r23 T7-C10 三连 ok=291/292/293，seq293 applied 补丁脚本 12894→21052B；
    # r23 亡于 T7-C10 3/3 batch pause，非断流）。task7 触 60 即 task_hard_cap
    # 不可恢复（G-11），故先抬顶再续。续窗票 T7-C11（coding 8）。三门：全局
    # 293+8=301≤310 余 9、task7 59+8=67≤76 余 10、批次 0+8 恰顶。
    assert 293 + 8 <= HARD_CAP == 450
    assert 59 + 8 <= TASK_HARD_CAPS[7] == 76
    # Task7 Stage1 r25 重生修复环续窗信封算术（第二十五次自批，task7 68→76，
    # HARD_CAP 310 不动）：攢批82 倒带重生 r25——seq299 round1 一次生出 servo
    # 合同脚本、round2 整文件重生成撞 32768 输出顶 transport reject、round3
    # 围栏修好 BDDL goal 解析（seq301 applied）；exec2 跑 7.3MB 视频后 task8
    # env 构造撞 MuJoCo "resource not found link0_vis_2.obj"（文件实存，真因
    # =默认 RLIMIT_NOFILE=1024 fd 耗尽，0 付费容器 ulimit -n 65535 复现全套
    # RC=0 五件套）。round4 preflight 撞 T7-C11 8/8 batch pause。账实
    # int-seq 301/task7 67。续窗票 T7-C12（coding 8）。三门：全局
    # 301+8=309≤310 余 1、task7 67+8=75≤76 余 1、批次 0+8 恰顶。
    assert 301 + 8 <= HARD_CAP == 450
    assert 67 + 8 <= TASK_HARD_CAPS[7] == 76
    # Task8 fluid run8 帽尽 + 攢批95 全文可见续窗信封算术（第二十八次自批，
    # HARD_CAP 350→380、task8 40→66，2026-10-28）：run8 seq330–334 五轮
    # 空转（三轮重复守卫补丁+两轮「先读文件」散文被通道拒），根因函数
    # build_kitchen_scene 非 traceback 帧、±8 行片段永不可见；攢批95
    # opt-in 修复轮全文注入后续窗。账实 int-seq 334/task8 26。续窗票
    # T8-C2-stage1（coding 24 beyond_normal）。三门：全局 334+24=358≤380
    # 余 22、task8 26+24=50≤66 余 16、批次 0+24 恰顶。
    assert 334 + 24 <= HARD_CAP == 450
    assert 26 + 24 <= TASK_HARD_CAPS[8] == 140  # 历史信封（当时顶 66）随当前顶对账
    # Task8 fluid D10 真人还案 run_3 续窗信封算术（第三十一次自批，task8
    # 66→72，HARD_CAP 380 不动，2026-10-28）：Gate2 连续 2 次真人打回 D10
    # 熔断（run10 静止 0.003、C4 真倾倒 0.258 未达 0.85 + 壶杯穿模/漏桌）→
    # 用户 AskUserQuestion 显式裁决「带约束续跑 run_3」→ update_state(as_node=
    # gate2) 还案（探针 /tmp/remand_probe PASS：反事实 fork，不删任何 reject
    # 事件/真人 notes，counter 2→1 重路由 agent_run；下次再 reject 仍 D10）。
    # 新 workdir run_3 走 n=6 出生 + 8 修复最坏 14。账实 int-seq 365/task8 57。
    # 续窗票 T8-C5-stage1（coding 14 beyond_normal）。三门：全局
    # 365+14=379≤390 余 11、task8 57+14=71≤82 余 11、批次 0+14 恰顶。
    assert 365 + 14 <= HARD_CAP == 450
    assert 57 + 14 <= TASK_HARD_CAPS[8] == 140  # 历史信封（当时顶 72）随当前顶对账
    # Task8 fluid D10 二次熔断后「再授权 run_4（换打法）」信封算术（第三十二
    # 次自批，HARD_CAP 380→390、task8 72→82，2026-10-28）：卡#1 静止
    # 0.003 / 卡#2 真倾倒 0.258 穿模漏桌 / 卡#3 静止 0.0「不如上一轮」三次真人
    # reject，还案 one-shot 耗尽、D10 二次熔断（零新付费 seq 恒 375）→ 用户
    # AskUserQuestion 显式裁决「再授权 run_4（换打法）」。换的杠杆＝攢批99
    # 运动学构造性合同（真倾倒 θ_max≥120°/流出停留≥0.5s、壶嘴对口 ρ≤0.035、
    # 嘴高 1.025–1.07、壶杯解析间隙≥0.012）+ 出生前纯 CPU kinematic_precheck
    # （违规结构化 FAILURE，近零成本反馈）；非模型变更、85%/WJ/D10 不放宽。
    # run_4 仍走新 workdir n=6 出生+8 修复最坏 14。账实 int-seq 375/task8 67。
    # 续窗票 T8-C6-stage1（coding 14 beyond_normal）。三门：全局
    # 375+14=389≤390 余 1、task8 67+14=81≤82 余 1、批次 0+14 恰顶。
    assert 375 + 14 <= HARD_CAP == 450
    assert 67 + 14 <= TASK_HARD_CAPS[8] == 140  # 历史信封（当时顶 82）随当前顶对账

    # Task8 fluid run_4 C6 批次帽熔断续窗信封算术（第三十三次自批，
    # HARD_CAP 390→406、task8 82→98，2026-10-28）：run_4 出生环 round1 六块
    # 拼装 ast.parse 失败 0 落盘（6 呼），round2 六块重拼成功 47KB（6 呼），
    # 攢批99 纯 CPU kinematic_precheck 在 scene.build 前开火（z_max=1.0736
    # 超 1.07 仅 3.6mm，零 GPU 证人值）；round3/4 两修复呼模型把攢批97 注入的
    # 上一 run 参考脚本异架构名当 func= 锚点（create_scene/set_source_pose，
    # 磁盘实为 build_kitchen_scene/vessel_pose_at），0 命中两连拒。14 呼
    # seq376–389 触 C6 批次帽 batch_budget_reached（零越界；+1 preflight_blocked
    # seq=null）。攢批100 机器注入现存锚点白名单；进程重启后 run_idx 仍 4、
    # 同 workdir 入口已存在→修复模式不重出生。账实 int-seq 389/task8 81。
    # 续窗票 T8-C7-stage1（coding 16 beyond_normal）。三门：全局
    # 389+16=405≤406 余 1、task8 81+16=97≤98 余 1、批次 0+16 恰顶。
    assert 389 + 16 <= HARD_CAP == 450
    assert 81 + 16 <= TASK_HARD_CAPS[8] == 140

    # Task8 fluid run_4 C8 空 traceback 修复环信封算术（第三十四次自批，
    # 顶不抬，2026-10-28）：T8-C7 6/6 全 ok 后 batch_budget_reached 干净自刹
    # （seq390-395 全为攢批100 缺口实证：结构化 kinematic_precheck FAILURE 空
    # traceback 致全文段/锚点白名单缺席，模型抄 run_3 异名锚 func 0 命中补丁
    # 整拒，脚本零变化）。攢批101 修空帧墙（_collect_full_source
    # extra_relpaths 播种入口，工厂注入 FLUID_ENTRYPOINT；空元组行为逐字节
    # 不变）。续窗票 T8-C8-stage1（coding 8 beyond_normal）。账实
    # int-seq 397/task8 89（seq396-397 两连 ok 补丁 applied，入杯率 0.0115
    # 仍败——结构散架非补丁可救），T8-C8 余 6 未用随批次封账。三门历史：
    # 395+8=403≤406 余 3、87+8=95≤98 余 3、批次 0+8。
    assert 395 + 8 <= HARD_CAP == 450
    assert 87 + 8 <= TASK_HARD_CAPS[8] == 140  # 历史信封（当时顶 98）随当前顶对账

    # Task8 fluid D10 三次熔断后 run_5 合同 v2 信封算术（第三十五次自批，
    # HARD_CAP 406→430、task8 98→122，2026-10-28）：卡#4 真人 reject
    # 「红色薄板飞起/插入杯里，没有液体流动，入杯率很差」（rowid25 card_form
    # 操作员 open_id 实证）→ D10 三次熔断。根因取证：壶=五块独立非 fixed Box、
    # gs.constraints 1.3.3 不存在，drive_vessel_pose 的 .parts 回退只驱一块，
    # 余四块被 SPH 打飞。用户 AskUserQuestion 两次裁决「再授权 run_5（我先出
    # 方案）」+「批准，按方案执行」（书面方案 ~/文档/Task8_run5_plan_2026-10-28.md：
    # C1 程序化 trimesh 单体空心壶+gs.morphs.Mesh(decompose_nonconvex=True)
    # 一次 add_entity、C2 绕嘴铰链 fixed 运动学、C3 慢动力学、C4 v1 不等式
    # 全保留、C5 双自检 kinematic_precheck+sim_blowout；85%/WJ/D10 不放宽，
    # 卡#5 真人裁；再 reject 建议诚实负结果结案）。账实 int-seq 397/task8 89。
    # 续窗票 T8-C9-stage1（coding 20 beyond_normal = 出生最坏 12〔n=6 拼装
    # 失败重拼 6〕+8 修复帽）。三门：397+20=417≤430 余 13、
    # 89+20=109≤122 余 13、批次 0+20 恰顶。
    assert 397 + 20 <= HARD_CAP == 450
    assert 89 + 20 <= TASK_HARD_CAPS[8] == 140

    # Task8 fluid run_5 首战熔断与 callcache 重放事故（第三十六次自批，顶不抬，
    # 2026-10-28）：合同 v2 首战 T8-C9 13 呼（seq398-410）模型自写壶网格非流形
    # is_watertight=False，kinematic_precheck 出生前拦截，8 轮帽熔断。纯 checkpoint
    # 倒带+新票 resume 因 (thread,run,round)+请求指纹未变被 callcache 字节级重放
    # （13 键 75s、0 实呼、脚本 cmp 一致、第二次同文终态）——教训：倒带必须改输入
    # 指纹才是真重出生。用户 AskUserQuestion 裁决「C6合同强化后再战」：攢批103
    # （f0b7042）合同第 5/8 条加边流形判据（每无向边恰两面，1=边界边、≥3=非流形
    # 边计数见证），只给 what 不给拓扑 how。续窗票 T8-C10-stage1（coding 14
    # beyond_normal）。三门历史：410+14=424≤430 余 6、102+14=116≤122 余 6、
    # 批次 0+14。实际 seq411-423 13/14 ok 后第三次机判 8 轮帽熔断（见下条）。
    assert 410 + 14 <= HARD_CAP == 450
    assert 102 + 14 <= TASK_HARD_CAPS[8] == 140  # 历史信封（当时顶 122）随当前顶对账

    # Task8 fluid run_5 C6 三熔断后 C7 信封算术（第三十七次自批，
    # HARD_CAP 430→450、task8 122→140，2026-10-28）：C6 杠杆实证有效——失败模式
    # 从非流形（首战三面共边）两级跳到开口壳（2304 边界边）再过拓扑墙，模型自行
    # 实现逐边计数自检，修复轮补丁多样非字节卡死；末轮仅剩两数值/测量条款：
    # clearance_min=-1.0（模型自写间隙探针 line 537 分支返哨兵值，非真实负间隙，
    # 测量代码缺陷被误读为几何违规）+ angular_speed_max=86.54>80（smoothstep
    # 峰值=1.5×均值，150°/2.6s 须 ≥2.82s）。零 GPU/零物理帧/卡#5 未发。用户
    # AskUserQuestion 裁决「C7合同强化后再战」：攢批104 合同只加两条 what 判据
    # （见证量禁哨兵/非物理负值——-1 即测量缺陷须修测量不调参；角速度按逐帧数值
    # 导数峰值判、时间设计按峰值留余量），rehang+第四次出生。账实 int-seq
    # 423/task8 115。续窗票 T8-C11-stage1（coding 20 beyond_normal=出生最坏
    # 12+8 修复帽）。三门：423+20=443≤450 余 7、115+20=135≤140 余 5、批次
    # 0+20 恰顶。T8-C10 票 note 自述停手条件由用户本次裁决显式解除（仅此一战）；
    # 再机判熔断且未到卡#5 即停手报用户、不四提。
    assert 423 + 20 <= HARD_CAP == 450
    assert 115 + 20 <= TASK_HARD_CAPS[8] == 140

    # run5 钉死 task6.py/task6_v2_prompts.py 两图文件零改动；run6 引擎提交
    # 额外钉死证据包脚本 build_evidence_pack.py 零改动（引擎面只许动
    # runner.py，证据打包脚本不许顺手改）。
    # run7（2026-10-23，冻结规格 task6-run7-host-shim-design.md v1.1a）：
    # task6.py 经规格钦点改动（RUN_CODING_CAP 3→5、prelude 工厂注入、
    # Gate2 shim 证据闸），冻结哈希随合法改动平移到 run7 终态；另两个冻结
    # 文件（prompts/证据包脚本）run7 仍零改动，哈希一字不动。
    # run7b 提交 B（2026-10-24，锁内适配（批次结构闸，冻结设计 v1.0.1
    # 勘误 E1，用户 2026-10-23「评审改闸后重跑」裁决，协议口径修正同源
    # Phase_1 L505②）：§3.3 钦点 task6 工厂传 batch_schema_check=True，
    # 适用块内 run7 平移协议——仅 task6.py 一值平移到提交 B 终态实测 sha256
    # （run7 值 3c53a627… → 44db236b…），prompts/证据包脚本两值一字不动；
    # 断言形状保持逐字节 sha256 硬钉（最强形式，非放水）。
    # 2026-10-25 Option 2（run25 host-shim 拓扑墙反馈入编码环，用户裁决
    # 「选择 option 2,继续工作」，锁内适配）：task6.py 经合法改动
    # （scan_shim_topology_gate 包装器 + 工厂 shim_topology_check=True
    # 接线，+24 行零删除），冻结哈希随合法改动平移到 Option 2 终态实测
    # sha256（44db236b… → c112a745…），prompts/证据包脚本两值一字不动；
    # 断言形状保持逐字节 sha256 硬钉（最强形式，非放水）。
    # 2026-10-26 run26 诊断（strace execve 取证 diag_topo_run26，锁内适配
    # （宿主平台托底））：-c 源＝pyGLFW 包底对包内 libglfw.so 的
    # `python -c` ctypes 版本探针（import genesis→mujoco→glfw 恒触发，
    # V1 同链路，模型侧不可满足 idle==2）；task6 工厂 env_extra 注入
    # PYGLFW_LIBRARY 直指包内 x11 libglfw.so 短路探针（断言 9+2 一字不动），
    # 冻结哈希平移到该终态实测 sha256（c112a745… → ba2fb372…），
    # prompts/证据包脚本两值一字不动；断言形状保持逐字节 sha256 硬钉。
    # 2026-11-28 评审 L2-02（锁内适配，No Fake Approval）：_opinion_payload
    # 对 source="cli" 且 operator_open_id 为空的意见 fail-loud（卡片/p2p
    # 两通道不变）。该安全修复落在 task6.py 冻结件内，哈希随合法改动平移到
    # 新终态实测 sha256（ba2fb372… → 392d44af…），prompts/证据包脚本两值
    # 一字不动；断言形状保持逐字节 sha256 硬钉（最强形式，非放水）。
    repo_root = Path(__file__).resolve().parents[2]
    frozen = {
        "orchestrator/graph/task6.py":
            "392d44af6720b8a6346a6eb0faacf71f16ef98daf1cafa5511a41c38ec9a9889",
        "orchestrator/graph/task6_v2_prompts.py":
            "e8055fe3ed72ee6049e396e376b298fd36a783b12c82317e511ad72fb72f38d0",
        "scripts/milestone1/build_evidence_pack.py":
            "c5e260d3fa65eae31f0b8b26b56e3ecdb5d27bc9f42d7bb4f355ff0d688c519d",
    }
    for rel, want in frozen.items():
        got = hashlib.sha256((repo_root / rel).read_bytes()).hexdigest()
        assert got == want, f"{rel} run5 冻结期被改动：{got}"
