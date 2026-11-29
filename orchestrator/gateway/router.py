#!/usr/bin/env python3
"""SimPraxis 统一模型网关（火山方舟 Anthropic Messages 兼容端点 /api/coding）。

三阶段（orchestrator/gateway/stage_models.yaml 是仓库内唯一允许写模型 ID 的地方；
供应变化时 v4.2 决策 3：执行者必须先 STOP→inventory 清点→请示用户，获批后才改该文件
model_id 并跑 --validate-models，禁止自行换 ID/换供应商/猜 ID，禁止把 ID 写进代码）：
  macro_ideation  方向探索与可行性调研（默认 deepseek-v4.1-flash）
  coding_debug    环境适配与代码编写（默认 glm-5.3-flash）
  visual_rollout  闭环仿真评估与视频审阅（默认 ark-code-latest，视觉 2026-10-12 实证）

凭据（scripts/00_env.sh 已做形状校验）：SIMPRAXIS_LLM_BASE_URL / SIMPRAXIS_LLM_TOKEN，
未导出时回退读 ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN；Bearer 与 x-api-key 两种
鉴权均已实证 200，本文件运行期用 Bearer。

CLI 退出码（--validate-models）：0=三 stage 全绿；2=不可重试错误/配置错误/视觉断言
失败/重试耗尽（m2：含构造器失败，stderr 单行，不裸 traceback）；3=配额长熔断窗口内
（PAUSED_WAITING_QUOTA，--ignore-pause 人工恢复）。失败时证据落新时间戳目录
FAILURE.json 且 latest 不移动（m4）。

失败语义：
- 瞬时限流（429）/5xx/连接错误：先尊重 Retry-After（响应头/错误体秒数，两传输层一致；
  v4.1 m3），无该头再指数退避；
- 配额耗尽（m9：优先判 Messages 信封 error.type/error.code——type/code 明示
  rate_limit 的即使 message 含 quota 字样也按瞬时限流；无结构字段才退回全文正则
  匹配 quota/balance/欠费/余额）：立即写长熔断状态并抛 GatewayPausedError；退避预算
  耗尽同样转长熔断（默认 10 分钟）；
- 404/400/model-not-found/回显名漂移：立即抛 NonRetryableError，消息必须给 SWAP_HINT
  请示指引（v4.2 决策 3：STOP→inventory 清点（日期版本如 glm-5-3-flash-260828 仅作
  建议）→报用户批准后才改 stage_models.yaml 的 model_id 并重跑 --validate-models；
  获批前禁止改 YAML、禁止换供应商、禁止猜 ID；重验批次预算外另计、逐次记录）；
- 401/403：立即失败零重试，不与配额混淆；400 同样不可重试；
- model_id 为 null 的 stage：构造期要求 open_question 锚点（逐字在
  .omc/plans/open-questions.md），调用抛 StageUnresolvedError，不触网；
  --validate-models 对其报告 SKIP-DUE-TO-NULL。
- 视觉：Ark 实测最小边 14px（8px 报 InvalidParameter: Image dimensions are too
  small）；校验图为 stdlib 现场生成的 32x32 纯色 PNG，不引用任何外部资产。

三条出口共用同一退避/熔断分类层：
- 运行期 call()（仅文本 stage）：litellm completion，model="anthropic/<id>"
  （Phase 1 LangGraph 用）；macro/coding 永不发 image block，入口即拒；
- 运行期 call_visual()（硬规则1 唯一视觉入口，stage 硬绑 visual_rollout）：
  requests 直 POST /v1/messages（与视觉校验同传输，2026-10-12 实证 200）；
- --validate-models：requests 直 POST /v1/messages，以便如实记录 http_status 与
  响应 type=message（litellm 标准化后不透出这两个字段）。
Task3（§1.5/§6.3）：构造传 ledger= 时 call/call_visual 统一 preflight+记账
（BillingGate + billing_context，ContextVar 透传 task/batch/thread），
一次逻辑调用至多一行整数 seq，内部重试不双计数；ledger=None 不碰账本。
若 litellm anthropic/ provider 对 Ark 非 Claude 浮动别名不兼容（§18 开放问题），
允许把文本运行期路径也切到直 POST，但必须复用本文件同一分类/退避/熔断层，断言不放宽。

状态文件：$SIMPRAXIS_GATEWAY_STATE/quota_pause.json（0600）。日志经脱敏过滤器，
绝不输出 token 或认证头。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
import os
import random
import re
import signal
import struct
import sys
import threading
import time
import uuid
import zlib
from pathlib import Path
from typing import Any, Callable

# 锁内适配（Task2 首次实呼取证 2026-10-14，litellm==1.99.4 / py3.10）：
# litellm.experimental_pass_through 直接 `from typing import NotRequired`
# （3.11+ 才有）；生产链里此前靠 transformers 等前置包偶然回填，裸导入即崩。
# 硬规则8 不松 pinned 版本——这里在 import litellm 前做确定性 typing 回填。
if sys.version_info < (3, 11):
    import typing as _typing
    import typing_extensions as _typing_ext
    for _name in ("NotRequired", "Required"):
        if not hasattr(_typing, _name) and hasattr(_typing_ext, _name):
            setattr(_typing, _name, getattr(_typing_ext, _name))
    del _typing, _typing_ext, _name

import litellm
import requests
import yaml

from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.fsutil import atomic_write_text, ensure_private_dir
from orchestrator.common.runtime_paths import (
    gateway_state_dir,
    gateway_state_path,
)
from orchestrator.common.secrets import redact_text

# 锁内适配（Task2 首次实呼取证 2026-10-14，litellm==1.99.4 / pydantic==2.11.10）：
# types.utils 的 Message/Delta.reasoning_items 引用 ChatCompletionReasoningItem
# （TypedDict），其 summary 字段是字符串前向引用 "ChatCompletionReasoningSummaryTextBlock"；
# litellm 在 utils 命名空间只导入了 Item 未导入 Block，pydantic 2.11 严格 model_rebuild
# 时在该命名空间找不到名字 → ModelResponse() 构造即 PydanticUserError（响应对象在
# 发网前构造，故该失败 0 计费，ledger seq=1 为保守记账）。
# 修复不动版本：把 Block 注入 utils 命名空间后强制重建 Message/Delta。
import litellm.types.llms.openai as _litellm_oai_types
import litellm.types.utils as _litellm_utils
if not hasattr(_litellm_utils, "ChatCompletionReasoningSummaryTextBlock"):
    _litellm_utils.ChatCompletionReasoningSummaryTextBlock = (
        _litellm_oai_types.ChatCompletionReasoningSummaryTextBlock)
    _litellm_utils.Message.model_rebuild(force=True)
    _litellm_utils.Delta.model_rebuild(force=True)

# 锁内适配（2026-10-27 Task8 fluid，T8-D2 账外取证，攢批92）：
# 方舟 /api/coding anthropic-messages shim 上的 kimi-k3.1-pro 为强制思考模型
# ——不传 thinking 时全部输出预算耗在思考（生产出生 prompt 流式实证 792s/
# 32758 事件/正文 0 字/stop=max_tokens；seq313 楔死、seq314 五次 HTTP200
# 空回答）；thinking={"type":"disabled"} + temperature=0.6 时小调用 1.9s
# 出正文，但完整出生 prompt 下模型把规划独白改走 text 通道（probe E：
# 605.1s/126682 字/stop=max_tokens，补丁未开始即截断——单次出生结构性不可行，
# 流体出生走 runner n=6 拆块通道；证据见
# quota/approvals/T8-D2-kimi-wedge.json 与 task8_diag/kimi_probe/）。
# litellm 1.99.4 按模型成本图名门控 thinking 透传白名单（get_supported_openai_params
# →supports_reasoning），未在册别名收到 thinking= 会被静默丢弃（本地 mock
# 抓包证实：裸 kwarg 上线体无 thinking）。register_model 是 litellm 官方
# 自定义模型扩展点；注册后 mock 抓包确认 disabled/enabled 两形态均逐字上线。
# 只登记能力位，不改任何 model_id（硬规则 1 不触发）。
def _register_ark_reasoning_aliases() -> None:
    litellm.register_model({
        "kimi-k3.1-pro": {
            "litellm_provider": "anthropic",
            "mode": "chat",
            "supports_reasoning": True,
            "supports_function_calling": False,
            "supports_vision": False,
            "max_tokens": 32768,
        },
    })


_register_ark_reasoning_aliases()

from litellm.exceptions import (
    APIConnectionError,
    AuthenticationError,
    BadRequestError,
    InternalServerError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout as LiteLLMTimeout,
)

litellm.drop_params = True
litellm.suppress_debug_info = True

STAGE_MODELS_PATH = Path(__file__).with_name("stage_models.yaml")
STAGES = ("macro_ideation", "coding_debug", "visual_rollout")
VISION_STAGE = "visual_rollout"

# D-8 thinking 接受性诊断（plan L123/L543/L559）：只点名 macro/coding 两个
# 文本 stage（硬规则1：macro/coding 视觉未测，探针绝不携带 image block）。
DIAG_THINKING_STAGES = ("macro_ideation", "coding_debug")
DIAG_THINKING_SCHEMA = "simpraxis.diag_thinking.v1"
DEFAULT_BASE_URL = "https://ark.cn-beijing.volces.com/api/coding"
ANTHROPIC_VERSION = "2023-06-01"
#: 供应商（tokenhub/opencode 兼容路由）2026-11-28 起要求 `x-opencode-session`：
#: 缺失即 400 MissingSessionID「cannot be routed efficiently」。此头**不含凭据**，
#: 只做请求级路由粘滞；每次调用一个新 id（不落盘、不入日志）。
OPENCODE_SESSION_HEADER = "x-opencode-session"


def _opencode_session_id() -> str:
    return f"simpraxis-{uuid.uuid4().hex[:16]}"
PAUSE_FILENAME = "quota_pause.json"
VALIDATE_DIRNAME = "model_validate"
MIN_IMAGE_EDGE = 14  # Ark 实测：8px 报 InvalidParameter，14px 通过（2026-10-12）
REPO_ROOT = Path(__file__).resolve().parents[2]

# 404/400/回显名漂移时的处置流程（v4.2 决策 3：禁止自行换 ID / 换供应商 / 现场猜 ID）
SWAP_HINT = (
    "【停止并请示用户（v4.2 决策 3）】模型 ID 被供应侧拒绝（404/400）或回显名漂移："
    "立即 STOP，先跑 python -m orchestrator.gateway.inventory_models 清点（不计费），"
    "把建议的同家族日期版本（如 glm-5-3-flash-260828）与证据（错误原文、inventory 行、"
    "回显对照）报给用户；用户明确批准前禁止改 orchestrator/gateway/stage_models.yaml 的 "
    "model_id、禁止换供应商、禁止现场猜 ID。获批后只改该文件对应 stage 的 model_id，"
    "并重跑 python -m orchestrator.gateway.router --validate-models；"
    "换供重验批次在计划 8 次付费预算之外，另计并逐次记入 Milestone 记录。"
)

def redact(text: str) -> str:
    # G-8：正则单一事实源在 orchestrator/common/secrets.py（与证据包扫描同源，
    # 含 AKIA/xox/PEM/kv 赋值等完整形态）；历史 ***REDACTED*** 口径与「前缀保留」
    # 行为由该模块保持，此处只做委托，禁止在 router 另持一份易漂移的正则。
    return redact_text(text)


# G-8：formatException 是 logging.Formatter 的方法（Filter 上不存在），
# 只依赖传入的 exc_info、无内部状态，模块级共享一个实例即可。
_EXC_FORMATTER = logging.Formatter()


class _RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        # G-8：异常 traceback 同样可能携带凭据（如鉴权头回显进异常 message）。
        # 先把 formatException 的结果脱敏写入 exc_text，再清 exc_info 引用——
        # logging.Formatter 见到 exc_text 已存在就不会用未脱敏的 exc_info 重渲染。
        if record.exc_info:
            record.exc_text = redact(_EXC_FORMATTER.formatException(record.exc_info))
            record.exc_info = None
        return True


logger = logging.getLogger("simpraxis.gateway")
logger.setLevel(logging.INFO)
if not any(isinstance(f, _RedactingFilter) for f in logger.filters):
    logger.addFilter(_RedactingFilter())


class GatewayError(RuntimeError):
    """网关基类异常。"""


class NonRetryableError(GatewayError):
    """400/401/403/404 等重试无意义的错误：立即失败，与配额暂停严格区分（m12）。"""


class StageUnresolvedError(GatewayError):
    """stage model_id 为 null（未实证能力）：不发起任何网络调用。"""

    def __init__(self, stage: str, open_question: str):
        self.stage = stage
        self.open_question = open_question
        super().__init__(f"stage={stage} model_id 为 null（未实证），open_question={open_question}")


class GatewayPausedError(GatewayError):
    """配额长熔断：在 resume_at_epoch 之前调用方不应再发起请求。"""

    def __init__(self, state: dict):
        self.state = state
        super().__init__(f"GATEWAY PAUSED stage={state.get('stage')} "
                         f"until {state.get('resume_at_iso')} reason={state.get('reason')}")


class PauseStateCorruptError(GatewayError):
    """熔断状态文件存在但损坏（G-14）：区别于「不存在」，fail-closed 拒绝触网。"""


class MissingGatewayCredentialError(GatewayError):
    """凭据环境变量缺失（G-2）：不发网、不占整数 seq，只留 seq=null blocked 审计行。"""


def preflight_mark(exc: BaseException) -> BaseException:
    """给**发网前**抛出的异常打相位标记（``exc.preflight = True``）后原样返回。

    为什么相位必须由抛出点声明：``NonRetryableError`` 与 ``GatewayPausedError``
    在发网**之后**同样会抛（404/401/403/400/未分类 HTTP、429 配额熔断，见
    ``_chat_loop``），而这两种情形在账本里已经有**整数 seq 的 ok=false 行**。
    消费侧若按异常类型猜相位，就会把一次真实的付费 POST 记成「零 POST / $0」
    （2026-11-10 票六评审 HIGH：会话侧 ``candidate.presend_exception_types``
    曾按类型判定，方向与 T5 事故相反但同属证据伪造）。故此处只做一件事：
    凡是**一个字节都还没发出去**的拒绝路径，抛出时打标；发网后的路径一律不打。
    """
    try:
        setattr(exc, "preflight", True)
    except Exception:  # noqa: BLE001 —— 属性不可写的异常对象宁可不标也不误标
        pass
    return exc


class EmptyResponseError(GatewayError):
    """HTTP 200 但正文为空（content 缺失/仅 thinking，G-12）：重试耗尽后显式失败，
    禁止按 ok=true 记账。关联 2026-10-16 test_04 空答事故（空答诱发额外实呼而
    上一轮账行显示成功，事后无法识别）。"""


class HardDeadlineTimeout(GatewayError):
    """单次尝试硬墙钟超时（攢批91，Task8 fluid 战役 seq313 取证）。

    litellm/httpx 的 timeout 是**每次读操作**（read syscall）的截止：
    2026-10-27 seq313 coding 实呼（kimi-k3.1-pro，timeout=600 透传经 py-spy
    与黑盒探针双重确认）在 quickqservice :10900 代理后单次尝试挂死约 50 分钟，
    直到对端 TCP 关闭才以 "Server disconnected without sending a response"
    收尾——响应头未完整期间持续有零散字节到达时，每次成功 recv 都会把
    per-read 计时器重置，600s 墙钟永不触发（slowloris 类）。
    黑盒探针实证（/mnt/artifacts/simpraxis/phase2/task8_diag/，litellm 1.99.4
    /httpcore 1.0.9/httpx 0.28.1）：完全静默（直连与 CONNECT 代理 TLS 各 5/5）
    时 10.0s 精确触发；故补充一条与读活动无关的**整次尝试**墙钟，SIGALRM
    直接在阻塞帧抛错（httpcore finally 照常关连接）。非主线程（生产 CLI
    恒为主线程）无 SIGALRM 可用时降级为仅 per-read，不改变既有语义。
    litellm anthropic 层会把它包成 AnthropicError(500) → InternalServerError，
    走既有 5xx 退避重试，账本语义不变。"""


# ---- 配额长熔断状态（与 v3 同契约，alias 字段改名 stage） ----

def _state_dir() -> Path:
    # Task0：路径解析统一入口在 orchestrator.common.runtime_paths。
    return gateway_state_dir()


def _state_path() -> Path:
    return gateway_state_path()


def load_pause_state(state_path: "Path | None" = None) -> dict | None:
    """读熔断态：文件不存在返回 None；文件损坏（G-14）抛 PauseStateCorruptError。

    历史上损坏被等同「不存在」处理，熔断态文件一旦被截断就 fail-open 触网
    （m9 30 分钟窗口内尤甚），与 ledger 坏行 fail-closed 口径不对称。损坏与
    缺失必须区分：调用方一律拒绝触网并提示人工核查，--ignore-pause 也不删损坏件。

    state_path 缺省走全局 $SIMPRAXIS_GATEWAY_STATE（Phase 1/2 口径，零行为变更）；
    Phase 2.5 独立账命名空间显式传入 phase25 quota/gateway_state/quota_pause.json
    （锁内适配（Phase 2.5 D-1）：暂停态随台账命名空间隔离，逻辑不复制）。
    """
    p = state_path if state_path is not None else _state_path()
    if not p.exists():
        return None
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise PauseStateCorruptError(
            f"熔断状态文件损坏，人工核查（禁止触网、禁止 --ignore-pause 删除）：{p}："
            f"{type(exc).__name__}") from exc
    if not isinstance(state, dict):
        raise PauseStateCorruptError(
            f"熔断状态文件损坏（顶层不是 JSON 对象），人工核查：{p}")
    return state


def is_paused(stage: str | None = None, now: float | None = None,
              *, state_path: "Path | None" = None) -> dict | None:
    p = state_path if state_path is not None else _state_path()
    state = load_pause_state(p)
    if not state:
        return None
    if stage and state.get("stage") not in (stage, "*"):
        return None
    now = time.time() if now is None else now
    resume = state.get("resume_at_epoch")
    if resume is not None:
        # LOW-4：resume_at_epoch 损坏（非数字/NaN 等）曾裸 ValueError/TypeError，
        # 调用栈未捕获时可能 fail-open 触网。统一按熔断件损坏 fail-closed 处理。
        try:
            resume_at = float(resume)
        except (TypeError, ValueError) as exc:
            raise PauseStateCorruptError(
                "熔断状态文件 resume_at_epoch 非数值，人工核查（fail-closed 禁止触网）："
                f"{p}：{resume!r}") from exc
        if resume_at != resume_at:  # NaN：永不成立的过期比较同样按损坏处理
            raise PauseStateCorruptError(
                "熔断状态文件 resume_at_epoch=NaN（永不恢复），人工核查："
                f"{p}")
        if now >= resume_at:
            return None
    return state


# G-3：不允许 --ignore-pause 的 reason（预算/硬顶类；恢复唯一合法路径是
# quota_ledger resume --ticket ... --batch-id ...）。v2 态与 resume_at_epoch=null
# 本身已被结构条件拦截，本集合再兜底 reason 维度。
BUDGET_PAUSE_REASONS = frozenset({
    "global_hard_cap", "batch_budget_reached", "task_hard_cap",
    "consecutive_quota_errors",
})


def pause_ignore_allowed(state: dict) -> "tuple[bool, str]":
    """G-3：判定 --ignore-pause 是否可忽略当前熔断态。

    仅 v1 瞬时限流窗口（无 schema_version=2、resume_at_epoch 非空、reason
    非预算/硬顶类）允许旧的「人工确认后清除」行为。返回 (允许, 拒绝文案)。
    关联 2026-10-16 三次 test_04 误触实呼：validate --ignore-pause 曾无票越过
    预算硬顶，账外实付 4 次。
    """
    reason = str(state.get("reason") or "")
    if state.get("schema_version") == 2:
        return False, (
            f"v2 预算/硬顶熔断（schema_version=2，reason={reason}）不允许 --ignore-pause；"
            "唯一恢复路径：python -m orchestrator.gateway.quota_ledger resume "
            "--ticket <票> --batch-id <新批次凭据>")
    if state.get("resume_at_epoch") is None:
        return False, (
            f"熔断态 resume_at_epoch=null（人工/预算硬停，reason={reason}），"
            "不允许 --ignore-pause；须走 quota_ledger resume --ticket ... --batch-id ...")
    if reason in BUDGET_PAUSE_REASONS:
        return False, (
            f"预算/硬顶类 reason={reason} 不允许 --ignore-pause；"
            "须走 quota_ledger resume --ticket ... --batch-id ...")
    return True, ""


def _epoch_utc_iso_z(epoch: float) -> str:
    """epoch 秒 -> 严格 UTC Z 串（P2：熔断态时间字串与 Phase 2 台账同口径）。"""
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _write_pause_state(stage: str, reason: str, wait_sec: int, *,
                       state_path: "Path | None" = None) -> dict:
    """写熔断态。``state_path`` 缺省走全局 $SIMPRAXIS_GATEWAY_STATE；RSI-R0
    组合根显式传本 campaign 的 gateway_state/quota_pause.json（锁内适配
    （RSI-R0 §6.3）：暂停态随账套隔离——同机旧阶段的陈旧熔断不得拦住 R0，
    R0 的熔断也不得污染旧阶段）。"""
    now = time.time()
    state = {
        "status": "PAUSED_WAITING_QUOTA",
        "stage": stage,
        "reason": redact(reason)[:500],
        "paused_at_epoch": now,
        "paused_at_iso": _epoch_utc_iso_z(now),
        "resume_at_epoch": now + wait_sec,
        "resume_at_iso": _epoch_utc_iso_z(now + wait_sec),
    }
    # G-7：0600 tmp+replace（先 fchmod 后 replace，杜绝 umask 权限窗口），
    # tmp 名带 pid+随机串，并发写者不互踩固定 .json.tmp。
    target = state_path if state_path is not None else _state_path()
    ensure_private_dir(target.parent)
    atomic_write_text(target, json.dumps(state, ensure_ascii=False, indent=2))
    return state


def _clear_stale_pause_state(*, state_path: "Path | None" = None) -> None:
    # G-14：损坏件不许借「过期清理」之名被自动删除；只有确实过期的正常态才清除。
    target = state_path if state_path is not None else _state_path()
    try:
        paused = is_paused(state_path=target)
    except PauseStateCorruptError:
        return
    if paused is None and target.exists():
        target.unlink(missing_ok=True)


_QUOTA_RE = re.compile(
    r"quota|balance|billing|欠费|余额|insufficient\s+(?:credit|balance|quota)|"
    r"resource\s*exhausted|exceed(?:ed|s)?\s+(?:your\s+)?quota|account.*exceeded",
    re.IGNORECASE,
)
_RETRY_AFTER_NUM_RE = re.compile(r"retry[ -]?after[^\d]{0,8}(\d{1,5})", re.IGNORECASE)
_TOO_SMALL_RE = re.compile(r"dimensions?\s*(?:are|is)?\s*too\s*small", re.IGNORECASE)


def _error_body(exc_or_resp: Any) -> dict | None:
    """Messages 错误体：{"type":"error","error":{"type","code","message"}}。"""
    resp = getattr(exc_or_resp, "response", None)
    if resp is None and hasattr(exc_or_resp, "text"):
        resp = exc_or_resp  # 已经是 response 对象
    text = getattr(resp, "text", None)
    if not text:
        return None
    try:
        body = json.loads(text)
        return body if isinstance(body, dict) else None
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def _err_field(body: dict | None, key: str) -> str:
    err = body.get("error") if isinstance(body, dict) else None
    return str(err.get(key, "")) if isinstance(err, dict) else ""


def _error_text(exc: Exception) -> str:
    parts = [str(exc)]
    body = _error_body(exc)
    if body:
        parts.extend([_err_field(body, "type"), _err_field(body, "code"),
                      _err_field(body, "message")])
    return redact(" | ".join(p for p in parts if p))


def _is_quota_text(text: str) -> bool:
    return bool(_QUOTA_RE.search(text or ""))


# m9：Messages 信封 error.type/error.code 的结构化判别词。
# type/code 明示瞬时限流时，即使 message 文本含 "quota" 字样也按瞬时限流处理——
# 供应侧常返回 type=rate_limit_exceeded + 文案 "you exceeded your quota (per minute)"，
# v4 纯文本正则会把它误判成长熔断。
_QUOTA_FIELD_RE = re.compile(
    r"quota|balance|billing|insufficient|欠费|余额|resource[_ .-]?exhausted|account.*exceeded",
    re.IGNORECASE,
)
_RATE_LIMIT_FIELD_RE = re.compile(r"rate[_ -]?limit|too[_ -]?many[_ -]?requests", re.IGNORECASE)


def _quota_decision(etype: str, ecode: str, fallback_text: str) -> bool:
    """结构化字段优先：有 type/code 时只信 type/code；都没有才退回全文正则（m9）。"""
    if etype or ecode:
        joined = f"{etype} {ecode}"
        if _QUOTA_FIELD_RE.search(joined):
            return True
        if _RATE_LIMIT_FIELD_RE.search(joined):
            return False
    return _is_quota_text(fallback_text)


def _is_quota_error(exc: Exception) -> bool:
    body = _error_body(exc)
    return _quota_decision(_err_field(body, "type"), _err_field(body, "code"),
                           _error_text(exc))


def _is_quota_http(body: dict | None, fallback_text: str) -> bool:
    """直 POST 路径的同构分类（body 已解析，fallback_text 是拼接的降级文本）。"""
    return _quota_decision(_err_field(body, "type"), _err_field(body, "code"),
                           fallback_text)


def _retry_after_from_headers(headers: Any) -> int | None:
    if not headers:
        return None
    val = None
    try:
        val = headers.get("retry-after") or headers.get("Retry-After")
    except Exception:  # noqa: BLE001
        val = None
    if val and str(val).isdigit():
        return min(int(val), 1800)
    return None


def _retry_after_sec(exc: Exception) -> int | None:
    val = _retry_after_from_headers(getattr(getattr(exc, "response", None), "headers", None))
    if val is not None:
        return val
    m = _RETRY_AFTER_NUM_RE.search(_error_text(exc))
    return min(int(m.group(1)), 1800) if m else None


def _message_text(body: dict) -> str:
    """Messages 成功体 content 可能是 str 或 content block 列表。"""
    content = body.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text", "")) for b in content
                       if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _litellm_text(resp: Any) -> str:
    try:
        content = resp.choices[0].message.content or ""
    except Exception:  # noqa: BLE001
        return ""
    if isinstance(content, list):
        # S-10/G-12：只信任解析后 type=="text" 的块；tool/thinking/任意 dict 块
        # 不冒充答案文本（与直 POST 的 _message_text 同口径）。
        content = "".join(
            str(b.get("text", "")) for b in content
            if isinstance(b, dict) and b.get("type") == "text")
    return str(content)


def _usage_num(usage: Any, *names: str) -> int | None:
    """usage 对象按候选属性名取非布尔非负整数，取不到/形状不符返回 None（不猜）。"""
    for n in names:
        v = getattr(usage, n, None)
        if type(v) is int and v >= 0:
            return v
    return None


def _dict_usage_num(body: dict, name: str) -> int | None:
    """直 POST usage dict 取数：只认非布尔非负 int，其余 None（不猜不转）。"""
    v = body.get(name)
    return v if type(v) is int and v >= 0 else None


def _litellm_usage(
    resp: Any,
) -> "tuple[int | None, int | None, int | None, int | None]":
    """从 litellm 响应取 token 用量，返回四元组
    (input, output, cache_read, cache_create)。

    前两项取 Anthropic 形态 input_tokens / OpenAI 形态 prompt_tokens；
    cache 两字段只认 Anthropic prompt-caching 正名（cache_read_input_tokens /
    cache_creation_input_tokens），getattr 链取不到即 None，不做别名猜测。
    bool 是 int 子类，一律 type(v) is int 严口径拒绝（与 callcache C2 对称）。
    """
    usage = getattr(resp, "usage", None)
    return (_usage_num(usage, "input_tokens", "prompt_tokens"),
            _usage_num(usage, "output_tokens", "completion_tokens"),
            _usage_num(usage, "cache_read_input_tokens"),
            _usage_num(usage, "cache_creation_input_tokens"))


def _node_contains_image(node: Any) -> bool:
    """递归扫任意嵌套 list/dict（G-1）。

    Anthropic Messages 合法形态中 tool_result 的 content 本身可以是 block 列表：
    ``{"type":"tool_result","content":[{"type":"image",...}]}``；只扫顶层会让
    嵌套图像静默直达视觉未测的 macro/coding（coding 多轮工具把失败截图作为 tool
    观测回灌是仿真排障最自然形态）。任一层级出现 type=="image" 即命中。
    """
    if isinstance(node, dict):
        if node.get("type") == "image":
            return True
        return any(_node_contains_image(v) for v in node.values())
    if isinstance(node, list):
        return any(_node_contains_image(v) for v in node)
    return False


def _messages_contain_image(messages: list[dict[str, Any]]) -> bool:
    """硬规则1 守卫：macro/coding 的 Messages 体任意层级出现 image block 即拒。

    content 可以是字符串或 content block 列表（dict 含 type）；block 内允许
    嵌套（tool_result.content 等），递归覆盖。
    """
    return any(_node_contains_image(msg) for msg in (messages or []))


def _validate_thinking(thinking: Any) -> None:
    """thinking 契约形状校验（攢批92，T8-D2 取证）：非法形状是编程错误，
    在 preflight 之前拒绝，不触网、不占 seq、不记账。

    仅接受 Anthropic-Messages shim 两种形态：
      {"type": "disabled"}（供应侧配 temperature 约束，如 kimi-k3.1-pro 0.6）
      {"type": "enabled", "budget_tokens": <正整数>}（预算是否被 shim 强制
      属供应侧行为，由取证批次逐模型实测——引擎只保证发出去的形状合法）。
    """
    if thinking is None:
        return
    if not isinstance(thinking, dict):
        raise preflight_mark(
            NonRetryableError(f"thinking 必须是 dict 或 None，收到 {type(thinking).__name__}"))
    ttype = thinking.get("type")
    if ttype == "disabled":
        extra = set(thinking) - {"type"}
        if extra:
            raise preflight_mark(
                NonRetryableError(f"thinking disabled 不接受额外键：{sorted(extra)}"))
        return
    if ttype == "enabled":
        budget = thinking.get("budget_tokens")
        if not (isinstance(budget, int) and not isinstance(budget, bool) and budget > 0):
            raise preflight_mark(NonRetryableError(
                "thinking enabled 要求正整数 budget_tokens，"
                f"收到 {budget!r}"))
        extra = set(thinking) - {"type", "budget_tokens"}
        if extra:
            raise preflight_mark(
                NonRetryableError(f"thinking enabled 不接受额外键：{sorted(extra)}"))
        return
    raise preflight_mark(NonRetryableError(
        f"thinking.type 只接受 enabled/disabled，收到 {ttype!r}"))


def _solid_png_b64(rgb: tuple[int, int, int] = (255, 0, 0), size: int = 32) -> str:
    """stdlib 生成 size×size 纯色 RGB PNG（无外部资产；视觉校验的确定性输入）。"""
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    raw = (b"\x00" + bytes(rgb) * size) * size
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode("ascii")


def _open_questions_path() -> Path:
    return Path(os.environ.get("SIMPRAXIS_OPEN_QUESTIONS",
                               str(REPO_ROOT / ".omc" / "plans" / "open-questions.md")))


def _creds() -> tuple[str, str]:
    token = os.environ.get("SIMPRAXIS_LLM_TOKEN") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
    if not token:
        # G-2：专用类型——调用入口据此写 seq=null blocked 审计行
        # （missing_gateway_credential，未发网不占整数 seq），与 call_visual 对称。
        raise preflight_mark(MissingGatewayCredentialError(
            "SIMPRAXIS_LLM_TOKEN/ANTHROPIC_AUTH_TOKEN 未注入："
            "先 source scripts/00_env.sh"))
    base_url = (os.environ.get("SIMPRAXIS_LLM_BASE_URL")
                or os.environ.get("ANTHROPIC_BASE_URL") or DEFAULT_BASE_URL)
    return token, base_url


class ModelGateway:
    def __init__(self,
                 stage_models_path: str | Path = STAGE_MODELS_PATH,
                 max_attempts: int = 5,
                 base_backoff: float = 2.0,
                 max_backoff: float = 60.0,
                 max_total_wait: float = 300.0,
                 quota_pause_sec: int = 1800,
                 sleep: Callable[[float], None] = time.sleep,
                 transport: Callable[..., Any] | None = None,
                 raw_transport: Callable[..., Any] | None = None,
                 ledger: Any = None, *, unguarded: bool = False,
                 pause_state_path: "Path | None" = None,
                 retry_log_path: "Path | str | None" = None,
                 retry_budget: int = 30,
                 retry_on_empty: bool = True):
        self.stage_models_path = Path(stage_models_path)
        self.max_attempts = max_attempts
        self.base_backoff = base_backoff
        self.max_backoff = max_backoff
        self.max_total_wait = max_total_wait
        self.quota_pause_sec = quota_pause_sec
        # RSI-R1-N 加固（2026-11-17，用户裁决「新轮+加固」）：传输类错误的
        # **显式**重试——每次重试逐行落 retry_log，并有轮级预算；空回答
        # （HTTP 200 无正文）默认仍按旧语义重试，R1-N 传 retry_on_empty=False
        # 以免把模型输出问题当成传输问题重发（不补考模型）。
        self._retry_log_path = (Path(retry_log_path)
                                if retry_log_path is not None else None)
        self._retry_budget = int(retry_budget)
        self._retry_on_empty = bool(retry_on_empty)
        self._retry_used = 0
        if self._retry_log_path is not None and self._retry_log_path.is_file():
            try:
                self._retry_used = sum(
                    1 for _ in open(self._retry_log_path, encoding="utf-8"))
            except OSError:
                self._retry_used = 0
        # RSI-R0：暂停态跟随账套（缺省 None = 历史全局路径，行为不变）。
        self._pause_state_path = (Path(pause_state_path)
                                  if pause_state_path is not None else None)
        self._sleep = sleep
        # 测试注入点：transport=litellm.completion 替身；raw_transport=requests.post 替身
        self._transport = transport
        self._raw_transport = raw_transport
        # G-13：账本不再是构造时静默旁路项。无账本默认 fail-closed 拒绝构造，
        # 防止生产新入口忘记挂 QuotaLedger 而账外烧预算；仅 --validate-models
        # （router main，授权账外 4 ping）与全部 monkeypatch 单测可显式
        # unguarded=True。允许位置由 tests/milestone1/test_quota_ledger_hardening.py
        # 的源码红线扫描锁定白名单。
        if ledger is None and not unguarded:
            raise GatewayError(
                "ModelGateway 必须挂 QuotaLedger（ledger=QuotaLedger()）；"
                "仅 --validate-models 与 monkeypatch 单测允许显式 unguarded=True")
        # Task3（§1.5/§6.3）：ledger 非 None 时，call/call_visual 入口统一
        # preflight、出口统一记账；None + unguarded = validate / 单测路径。
        # 惰性导入避免 router ↔ quota_ledger 循环依赖（ledger 单向依赖 router）。
        if ledger is not None:
            from orchestrator.gateway.quota_ledger import BillingGate
            self._billing: "Any" = BillingGate(ledger)
        else:
            self._billing = None
        self.config = self._load_config()

    # ---- 配置（schema + null 锚点；无任何目录成员资格断言） ----

    def _load_config(self) -> dict:
        if not self.stage_models_path.exists():
            raise GatewayError(
                f"stage models 配置不存在：{self.stage_models_path}（Task 2 应直接提交该文件）")
        data = yaml.safe_load(self.stage_models_path.read_text(encoding="utf-8")) or {}
        errors: list[str] = []
        meta = data.get("meta") or {}
        if meta.get("schema_version") != "1.0":
            errors.append('meta.schema_version 必须为 "1.0"')
        if meta.get("endpoint") != "anthropic-messages":
            errors.append('meta.endpoint 必须为 "anthropic-messages"')
        if meta.get("base_url_env") != "ANTHROPIC_BASE_URL":
            errors.append("meta.base_url_env 必须为 ANTHROPIC_BASE_URL")
        sm = data.get("stage_models")
        if not isinstance(sm, dict):
            raise GatewayError("stage_models 缺失或不是映射（三阶段配置不可解析）")
        if set(sm.keys()) != set(STAGES):
            errors.append(f"stage_models 必须恰好包含 {STAGES}，实际={sorted(sm.keys())}"
                          "（旧 planning/coding/vision/reasoning 四别名设计已作废）")
        oq_text = ""
        oq_path = _open_questions_path()
        if oq_path.exists():
            oq_text = oq_path.read_text(encoding="utf-8")
        for stage in STAGES:
            entry = sm.get(stage)
            if not isinstance(entry, dict):
                errors.append(f"{stage}：缺少 stage 条目")
                continue
            mid = entry.get("model_id", "__MISSING__")
            caps = entry.get("capabilities")
            purpose = entry.get("purpose", "")
            if isinstance(mid, str):
                if not mid.strip() or "__" in mid:
                    errors.append(f"{stage}：model_id 仍是占位符，必须填真实 ID 或显式 null")
            elif mid is not None:
                errors.append(f"{stage}：model_id 必须是字符串或 null")
            if not isinstance(caps, list) or not caps or any(
                    c not in ("text", "vision") for c in caps):
                errors.append(f"{stage}：capabilities 必须是 [text]/[text, vision] 子集且非空")
            if not isinstance(purpose, str) or not purpose.strip():
                errors.append(f"{stage}：purpose 必填（说明该阶段职责）")
            if stage == VISION_STAGE and mid is not None and "vision" not in (caps or []):
                errors.append("visual_rollout 非 null 时 capabilities 必须含 vision")
            if mid is None:
                anchor = str(entry.get("open_question", "")).strip()
                if not anchor:
                    errors.append(f"{stage}：model_id 为 null 必须同时提供 open_question 锚点")
                elif anchor not in oq_text:
                    errors.append(
                        f"{stage}：open_question 锚点必须逐字出现在 {oq_path}：{anchor[:40]}…")
        if errors:
            raise GatewayError("stage_models 校验失败：\n  - " + "\n  - ".join(errors))
        return data

    def entry(self, stage: str) -> dict:
        if stage not in STAGES:
            raise preflight_mark(
                NonRetryableError(f"未知 stage {stage}，合法值：{STAGES}"))
        return self.config["stage_models"][stage]

    def model_id(self, stage: str) -> str | None:
        mid = self.entry(stage).get("model_id")
        return None if mid is None else str(mid)

    def null_stages(self) -> list[str]:
        return [s for s in STAGES if self.model_id(s) is None]

    # ---- 运行期：litellm anthropic/ provider + v3 同款退避/熔断 ----

    def _record_early_blocked(self, stage: str, reason: str) -> None:
        """G-2/G-10：preflight 之前的不发网拦截（凭据缺失/入口熔断/熔断件损坏）
        也要留 seq=null blocked 审计行；ledger 缺失（validate/单测）时无账可写。
        审计写入自身失败绝不允许顶掉本应抛出的拦截异常（fail-closed 优先）。"""
        if self._billing is None:
            return
        try:
            self._billing.record_blocked(stage, reason)
        except Exception as exc:  # noqa: BLE001
            logger.warning("早检查 blocked 审计行写入失败（不影响拦截语义）：%s",
                           redact(f"{type(exc).__name__}: {exc}")[:200])

    def _early_pause_gate(self, stage: str) -> None:
        """preflight 之前的暂停态早检查（两条入口共用）：命中/损坏均先补 seq=null
        blocked 审计行（G-10/G-14），GatewayPausedError/PauseStateCorruptError 照抛。"""
        try:
            paused = is_paused(stage, state_path=self._pause_state_path)
        except PauseStateCorruptError as exc:
            self._record_early_blocked(stage, "pause_state_corrupt：熔断状态文件损坏，人工核查")
            raise preflight_mark(exc)
        if paused:
            self._record_early_blocked(
                stage,
                f"paused_preflight：preflight 前命中暂停态 reason={paused.get('reason')}")
            raise preflight_mark(GatewayPausedError(paused))

    def _preflight_billing(self, stage: str) -> None:
        """账本预检（预留额度/暂停闸）；其抛出的异常一律视为**发网前**阻断。

        单点包装：三个入口（call / call_visual / diag_thinking）共用，避免任何一处
        漏标相位而被下游误记为「已发网」（2026-11-10 票六评审 HIGH）。
        """
        if self._billing is None:
            return
        try:
            self._billing.preflight(stage)
        except Exception as exc:  # noqa: BLE001 —— 原样重抛，只补相位标记
            raise preflight_mark(exc)

    def _retry_wait(self, attempt: int, *, exc: "Exception | None" = None,
                    headers: Any = None) -> float:
        """m3：先尊重 Retry-After（异常响应头/错误体秒数，两传输层一致），
        无头再指数退避 + jitter。"""
        wait = (_retry_after_sec(exc) if exc is not None
                else _retry_after_from_headers(headers))
        if wait is None:
            wait = min(self.max_backoff,
                       self.base_backoff * (2 ** attempt)) + random.uniform(0, 0.5)
        return wait

    def _check_wait_budget(self, wait_total: float, wait: float, detail: str) -> None:
        """G-6：5xx/超时/连接错误与 429 共用同一累计 max_total_wait=300s 熔断；
        超限按重试耗尽处理（抛 GatewayError，不写配额暂停件——上游故障非配额信号，
        由出口记 ok=false）。"""
        if wait_total + wait > self.max_total_wait:
            raise GatewayError(
                f"{detail}：累计退避 {wait_total + wait:.0f}s 超过等待预算 "
                f"{self.max_total_wait:.0f}s，按重试耗尽处理（ok=false）")

    def _record_transport_retry(self, stage: str, attempt: int,
                                exc: BaseException) -> None:
        """**显式**传输重试留痕 + 轮级预算（RSI-R1-N 加固 2026-11-17）。

        只允许传输类分支调用（5xx/连接断开/超时/硬墙钟）。每次重试追加一行
        ``quota/retries.jsonl``（schema ``simpraxis.gateway.retry.v1``），
        便于审计「一个逻辑调用 = 最多 max_attempts 次 HTTP 尝试」；文件行数
        就是本轮重试用量，超过 ``retry_budget`` 时立即失败（不再发网），
        等价于把「传输重试」也纳入预算而不是无限续命。
        """
        self._retry_used += 1
        line = {
            "schema": "simpraxis.gateway.retry.v1",
            "schema_version": 1,
            "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "stage": stage,
            "attempt": attempt + 1,
            "cause": type(exc).__name__,
            "detail": _error_text(exc)[:300],
        }
        if self._retry_log_path is not None:
            try:
                ensure_private_dir(self._retry_log_path.parent)
                with open(self._retry_log_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(line, ensure_ascii=False,
                                        sort_keys=True) + "\n")
                self._retry_used = sum(
                    1 for _ in open(self._retry_log_path, encoding="utf-8"))
            except OSError as exc2:  # noqa: BLE001 —— 审计写失败不吞真异常
                logger.error("retry 审计写失败（不阻断）：%s", exc2)
        if self._retry_used > self._retry_budget:
            raise GatewayError(
                f"RETRY_BUDGET_EXHAUSTED: 轮级传输重试预算 "
                f"{self._retry_budget} 已用尽（stage={stage}, "
                f"cause={type(exc).__name__}）")

    def call(self, stage: str, messages: list[dict[str, Any]], *,
             max_tokens: int = 512, temperature: float = 0.2,
             timeout: int = 120,
             thinking: "dict | None" = None,
             capture: "dict[str, Any] | None" = None
             ) -> tuple[str, "tuple[int | None, int | None]"]:
        """文本阶段统一入口（macro_ideation / coding_debug），返回 (text, (in_tok, out_tok))。

        Task3（§1.5/§6.3）计费契约：构造网关传 ledger= 即挂 BillingGate——
        一次逻辑调用 = preflight 一次 + 整数 seq 记账至多一行（ok=true/false），
        _chat_loop 内部的 HTTP 退避重试绝不重复记账；ledger=None（--validate-models /
        全 monkeypatch 单测）时完全不碰账本。null stage / 入口熔断 / visual 误走文本入口 / image block
        四类编程或配置错误在 preflight 之前拒绝：不触网、不占 seq、不记账。
        tokens 取不到时为 None（Task2 的 9 行历史账保持 NULL，不回填）。
        """
        model_id = self.model_id(stage)
        if model_id is None:
            anchor = str(self.entry(stage).get("open_question", ""))
            raise preflight_mark(StageUnresolvedError(stage, anchor))
        # G-10/G-14：入口早检查（preflight 之前）命中暂停态/损坏件也写 seq=null
        # blocked 审计行，异常照抛；账外 validate/单测（无 billing）不写。
        self._early_pause_gate(stage)
        # 硬规则1两道守卫（均在 preflight 之前——编程错误不发网、不占 seq、不记账）：
        # (a) visual_rollout 是视觉专用阶段，禁止走文本入口，视觉唯一入口 call_visual；
        if stage == VISION_STAGE:
            raise preflight_mark(NonRetryableError(
                "visual_rollout 禁止走文本 call()（硬规则1）；视觉请求只能走 call_visual()"))
        # (b) macro/coding 消息体任意层级永不允许 image block（G-1：递归守卫）。
        if _messages_contain_image(messages):
            raise preflight_mark(NonRetryableError(
                f"{stage} 阶段禁止图像 block（硬规则1，含嵌套 tool_result）；"
                "视觉请求只能走 call_visual()"))
        # (c) thinking 契约形状（攢批92 T8-D2）：编程错误不发网、不占 seq。
        _validate_thinking(thinking)
        self._preflight_billing(stage)
        completion = self._transport or litellm.completion
        # G-2：_creds() 移入 try 与 call_visual 对称；凭据缺失不发网，写 seq=null
        # blocked 审计行（missing_gateway_credential）后原样抛，不占整数 seq。
        try:
            token, base_url = _creds()
        except MissingGatewayCredentialError as exc:
            self._record_early_blocked(
                stage, f"missing_gateway_credential: {str(exc)[:200]}")
            raise
        try:
            content, usage = self._chat_loop(
                stage=stage, model_id=model_id, token=token, base_url=base_url,
                completion=completion, messages=messages,
                max_tokens=max_tokens, temperature=temperature, timeout=timeout,
                thinking=thinking, capture=capture)
        except Exception as exc:  # noqa: BLE001 —— 越过 preflight 的任何出口恰好一行 ok=false
            if self._billing is not None:
                try:
                    self._billing.record(
                        stage, ok=False, model=model_id,
                        err=f"{type(exc).__name__}: {_error_text(exc)[:300]}")
                except Exception as ledger_exc:  # noqa: BLE001
                    # CR-34：记账失败（如账本截断行）不得顶掉真正的 provider
                    # 异常；降级告警件由 quota_ledger 落盘，原异常照常上抛。
                    logger.error("ok=false 记账失败（原异常优先）：%s: %s",
                                 type(ledger_exc).__name__,
                                 _error_text(ledger_exc)[:300])
            raise
        if self._billing is not None:
            self._billing.record(stage, ok=True, model=model_id,
                                 tokens_in=usage[0], tokens_out=usage[1],
                                 tokens_cache_read=usage[2],
                                 tokens_cache_create=usage[3])
        # 对外契约保持 (input, output) 二元组；cache 两列只入账不透出。
        return content, (usage[0], usage[1])

    @contextmanager
    def _hard_deadline(self, seconds: int, stage: str):
        """单次尝试硬墙钟（攢批91，seq313 取证，详见 HardDeadlineTimeout 文档串）。

        SIGALRM/setitimer 仅进程内可用且只在主线程投递；生产 CLI 的
        graph.invoke 恒在主线程。非主线程静默降级（litellm per-read timeout
        仍在），测试线程路径不被误杀。成功/异常两路都撤防并还原旧处理器，
        告警期间不包裹退避 sleep（只包裹 completion 实呼本身）。
        """
        armed = (hasattr(signal, "SIGALRM")
                 and threading.current_thread() is threading.main_thread()
                 and seconds and seconds > 0)
        if not armed:
            yield
            return
        def _handler(signum, frame):  # noqa: ARG001
            raise HardDeadlineTimeout(
                f"stage={stage} 单次尝试硬墙钟 {seconds}s 到点（响应头未完整"
                "但持续有零散字节，per-read timeout 被重置；攢批91 seq313）")
        prev_handler = signal.signal(signal.SIGALRM, _handler)
        prev_timer = signal.setitimer(signal.ITIMER_REAL, float(seconds))
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0.0, 0.0)
            signal.signal(signal.SIGALRM, prev_handler)
            # 还原调用方既有的定时器（正常路径 prev_timer=(0,0)）
            if prev_timer[0] > 0:
                signal.setitimer(signal.ITIMER_REAL, prev_timer[0], prev_timer[1])

    def _chat_loop(self, *, stage: str, model_id: str, token: str, base_url: str,
                   completion: Callable[..., Any], messages: list[dict[str, Any]],
                   max_tokens: int, temperature: float, timeout: int,
                   thinking: "dict | None" = None,
                   capture: "dict[str, Any] | None" = None
                   ) -> tuple[str, "tuple[int | None, int | None, int | None, int | None]"]:
        """call() 的退避/熔断重试循环（不含计费；内部重试多少次都只算一次逻辑调用）。"""
        attempt = 0
        wait_total = 0.0
        while True:
            try:
                # D-8（A12 thinking 收口）：Task6 prompt-cache/thinking 诊断完成前，
                # 两条传输路径一律不传 thinking 参数（Ark 浮动别名曾吃光输出预算，
                # 见 test_04 事故）；开启时机与诊断证据见 Phase 2 计划 Task6。
                # 攢批91：litellm 的 timeout= 只管单次 recv，代理后 slowloris 类
                # 零散字节可无限重置它（seq313 挂死 50 分钟）；外套与读活动无关的
                # 单次尝试硬墙钟（=timeout 秒；健康慢调用不受影响，边界与原语义一致）。
                # 攢批92（T8-D2 取证）：thinking 非 None 时透传（kimi-k3.1-pro
                # 强制思考，缺省=预算全耗思考零正文；别名能力位在 import 期
                # register_model 解锁，否则 litellm 白名单静默丢弃该 kwarg）。
                thinking_kw = {"thinking": thinking} if thinking is not None else {}
                with self._hard_deadline(timeout, stage):
                    resp = completion(
                        model=f"anthropic/{model_id}",
                        api_base=base_url,
                        api_key=token,
                        messages=messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        timeout=timeout,
                        # 供应商路由粘滞头（2026-11-28 起必需，见常量注释）；
                        # 经 litellm 的 extra_headers 透传到 /v1/messages。
                        extra_headers={OPENCODE_SESSION_HEADER: _opencode_session_id()},
                        **thinking_kw,
                    )
                content = _litellm_text(resp)
                # G-12：HTTP 200 但 content 为空（空串/仅 thinking block）不得记成功。
                # 关联 2026-10-16 test_04 空回答事故：max_tokens=8 实呼返回空 content
                # 却被记 ok=true，账上"成功"但无答案可验收。按可重试错误处理——内部
                # 退避重试不新增 ledger seq；耗尽抛 EmptyResponseError 由出口记一行 ok=false。
                if not content or not content.strip():
                    if (not self._retry_on_empty
                            or attempt + 1 >= self.max_attempts):
                        choices = getattr(resp, "choices", None) or []
                        finish = (getattr(choices[0], "finish_reason", None)
                                  if choices else None)
                        usage = _litellm_usage(resp)
                        raise EmptyResponseError(
                            f"stage={stage} 连续 {attempt + 1} 次 HTTP 200 空回答"
                            f"（empty/thinking-only content；finish={finish!r}，"
                            f"tokens out={usage[1]}），按失败处理（ok=false）")
                    wait = self._retry_wait(attempt)
                    self._check_wait_budget(wait_total, wait, "200 空回答退避")
                    logger.warning("200 空回答 stage=%s 第 %d 次（内部重试不占 seq），"
                                   "%.1fs 后重试", stage, attempt + 1, wait)
                    self._sleep(wait)
                    wait_total += wait
                    attempt += 1
                    continue
                in_tok, out_tok, cache_read, cache_create = _litellm_usage(resp)
                logger.info("chat ok stage=%s requested=%s echo=%s tokens in=%s out=%s "
                            "cache_read=%s cache_create=%s",
                            stage, model_id, getattr(resp, "model", "?"), in_tok, out_tok,
                            cache_read, cache_create)
                _clear_stale_pause_state(state_path=self._pause_state_path)
                if capture is not None:
                    # RSI-R0 T5（AC25）：只读观测面——终止类型、供应侧模型名、
                    # 本次逻辑调用实际 HTTP 尝试次数（内部退避重试不新增 seq）。
                    choices = getattr(resp, "choices", None) or []
                    finish = getattr(choices[0], "finish_reason", None) if choices else None
                    capture.update({
                        "stop_reason": finish,
                        "provider_model": getattr(resp, "model", None),
                        "provider_request_id": getattr(resp, "id", None),
                        "attempts_http": attempt + 1,
                        "content_bytes": len(content.encode("utf-8")),
                        "body_sha256": hashlib.sha256(
                            content.encode("utf-8")).hexdigest(),
                        "usage": {"in": in_tok, "out": out_tok,
                                  "cache_read": cache_read,
                                  "cache_create": cache_create},
                    })
                return content, (in_tok, out_tok, cache_read, cache_create)
            except RateLimitError as exc:
                if _is_quota_error(exc):
                    state = _write_pause_state(stage, _error_text(exc),
                                               self.quota_pause_sec,
                                               state_path=self._pause_state_path)
                    logger.warning("配额类限流，进入长熔断：%s", state["resume_at_iso"])
                    raise GatewayPausedError(state) from exc
                if attempt + 1 >= self.max_attempts:
                    state = _write_pause_state(stage, "429 退避预算耗尽，转长熔断", 600,
                                               state_path=self._pause_state_path)
                    raise GatewayPausedError(state) from exc
                wait = _retry_after_sec(exc)
                if wait is None:
                    wait = min(self.max_backoff,
                               self.base_backoff * (2 ** attempt)) + random.uniform(0, 0.5)
                if wait_total + wait > self.max_total_wait:
                    state = _write_pause_state(stage, "429 等待预算超限，转长熔断", 600,
                                               state_path=self._pause_state_path)
                    raise GatewayPausedError(state) from exc
                logger.warning("瞬时限流 stage=%s 第 %d 次，%.1fs 后重试",
                               stage, attempt + 1, wait)
                self._sleep(wait)
                wait_total += wait
                attempt += 1
            except (ServiceUnavailableError, InternalServerError, LiteLLMTimeout,
                    APIConnectionError, HardDeadlineTimeout) as exc:
                if attempt + 1 >= self.max_attempts:
                    raise GatewayError(f"{type(exc).__name__} 重试 {self.max_attempts} 次仍失败："
                                       f"{_error_text(exc)}") from exc
                # RSI-R1-N 加固：重试前先把这次重试写进审计件并过轮级预算。
                self._record_transport_retry(stage, attempt, exc)
                # m3：5xx/超时同样先尊重 Retry-After（响应头或错误体秒数），无头才指数退避
                wait = self._retry_wait(attempt, exc=exc)
                # G-6：与 429 共用同一累计 max_total_wait=300s 熔断，超限按重试耗尽
                # 处理（GatewayError → 出口 ok=false；上游故障不是配额信号，不写暂停件）。
                self._check_wait_budget(wait_total, wait,
                                        f"{type(exc).__name__} 可重试错误退避")
                logger.warning("可重试错误 %s，%.1fs 后重试（%s）",
                               type(exc).__name__, wait, _error_text(exc)[:160])
                self._sleep(wait)
                wait_total += wait
                attempt += 1
            except NotFoundError as exc:
                # v4：404 唯一处置是换 stage_models.yaml 的 model_id，禁止重试烧预算
                raise NonRetryableError(
                    f"{type(exc).__name__} 模型 ID 被供应侧拒绝：{_error_text(exc)}\n{SWAP_HINT}"
                ) from exc
            except (AuthenticationError, PermissionDeniedError, BadRequestError) as exc:
                # m12：401/403/400 立即失败、零重试
                detail = _error_text(exc)
                if _TOO_SMALL_RE.search(detail):
                    detail += f"（Ark 图像最小边实测 {MIN_IMAGE_EDGE}px）"
                raise NonRetryableError(
                    f"{type(exc).__name__} 不可重试：{detail}") from exc
            except GatewayError:
                raise
            except Exception as exc:  # noqa: BLE001
                if attempt + 1 >= 2:
                    raise GatewayError(f"未分类错误连续出现：{_error_text(exc)}") from exc
                # L1-05（评审 2026-11-28）：未分类错误的唯一一次重试同样计入传输
                # 重试审计/轮级预算，与类型化分支对称（此前只退避不记账）。
                self._record_transport_retry(stage, attempt, exc)
                # S-10/G-6：未分类错误的唯一一次重试也并入累计等待预算
                # （max_total_wait=300s 共用），预算外等待不再存在。
                u_wait = min(self.max_backoff, self.base_backoff)
                self._check_wait_budget(wait_total, u_wait, "未分类错误退避")
                logger.warning("未分类错误 %s，短暂重试一次", type(exc).__name__)
                self._sleep(u_wait)
                wait_total += u_wait
                attempt += 1

    def call_visual(self, prompt: str, image_b64: str, *,
                    media_type: str = "image/png", max_tokens: int = 512,
                    timeout: int = 120) -> tuple[str, "tuple[int | None, int | None]"]:
        """硬规则1 唯一视觉入口：stage 硬绑 visual_rollout，禁止文本路径发 image block。

        走与 --validate-models 同一条直 POST /v1/messages 传输（如实保留 HTTP 语义；
        litellm 对 Ark 浮动别名的视觉兼容性未在 §18 开放问题关闭前假定）。
        计费契约与 call() 相同：preflight 一次、整数 seq 至多一行、内部重试不重复记账。
        返回 (text, (input_tokens, output_tokens))。
        """
        stage = VISION_STAGE
        model_id = self.model_id(stage)
        if model_id is None:
            anchor = str(self.entry(stage).get("open_question", ""))
            raise preflight_mark(StageUnresolvedError(stage, anchor))
        # G-10/G-14：与 call() 同一入口早检查（seq=null blocked 审计行 + 异常照抛）。
        self._early_pause_gate(stage)
        self._preflight_billing(stage)
        blocks = [
            {"type": "image",
             "source": {"type": "base64", "media_type": media_type, "data": image_b64}},
            {"type": "text", "text": prompt},
        ]
        try:
            _resp, body = self._post_messages(
                stage, model_id, blocks, max_tokens=max_tokens, timeout=timeout)
            usage_body = body.get("usage") or {}
            if not isinstance(usage_body, dict):
                usage_body = {}
            # Task0：cache 两列只认 Anthropic 正名；非布尔非负整数才入账，否则 None。
            usage = (
                _dict_usage_num(usage_body, "input_tokens"),
                _dict_usage_num(usage_body, "output_tokens"),
                _dict_usage_num(usage_body, "cache_read_input_tokens"),
                _dict_usage_num(usage_body, "cache_creation_input_tokens"))
            text = _message_text(body)
        except MissingGatewayCredentialError as exc:
            # G-2：凭据缺失发生在发网前，只写 seq=null blocked 审计行
            # （missing_gateway_credential），绝不占整数 seq/写 ok=false。
            self._record_early_blocked(
                stage, f"missing_gateway_credential: {str(exc)[:200]}")
            raise
        except Exception as exc:  # noqa: BLE001 —— 与 call() 同契约：恰好一行 ok=false
            if self._billing is not None:
                try:
                    self._billing.record(
                        stage, ok=False, model=model_id,
                        err=f"{type(exc).__name__}: {_error_text(exc)[:300]}")
                except Exception as ledger_exc:  # noqa: BLE001
                    # CR-34：记账失败不得顶掉真正的 provider 异常（同 call()）。
                    logger.error("ok=false 记账失败（原异常优先）：%s: %s",
                                 type(ledger_exc).__name__,
                                 _error_text(ledger_exc)[:300])
            raise
        if self._billing is not None:
            self._billing.record(stage, ok=True, model=model_id,
                                 tokens_in=usage[0], tokens_out=usage[1],
                                 tokens_cache_read=usage[2],
                                 tokens_cache_create=usage[3])
        # 对外契约保持 (input, output) 二元组；cache 两列只入账不透出。
        return text, (usage[0], usage[1])

    # ---- 实呼校验：直 POST /v1/messages（如实记录 http_status / type=message） ----

    def _post_messages(self, stage: str, model_id: str,
                       content_blocks: list[dict], *, max_tokens: int,
                       timeout: int = 60) -> tuple[Any, dict]:
        token, base_url = _creds()
        url = base_url.rstrip("/") + "/v1/messages"
        # D-8：直 POST 同样不传 thinking（Task6 诊断前关闭，见 _chat_loop 注释）。
        payload = {"model": model_id, "max_tokens": max_tokens,
                   "messages": [{"role": "user", "content": content_blocks}]}

        def send_one() -> Any:
            post = self._raw_transport or requests.post
            headers = {
                # 认证头只在这一行出现且永不进日志（redact 过滤器双保险）
                "Authorization": f"Bearer {token}",
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
                OPENCODE_SESSION_HEADER: _opencode_session_id(),
            }
            return post(url, headers=headers, json=payload, timeout=timeout)

        attempt = 0
        wait_total = 0.0
        while True:
            try:
                # CR-13：requests 的 timeout= 只管单次读，滴流响应可无限重置；
                # 与 _chat_loop 同款硬墙钟（seq313 slowloris 的直 POST 同源路径）。
                with self._hard_deadline(timeout, stage):
                    resp = send_one()
            except (requests.ConnectionError, requests.Timeout,
                    HardDeadlineTimeout) as exc:
                if attempt + 1 >= self.max_attempts:
                    raise GatewayError(f"连接错误重试 {self.max_attempts} 次仍失败：{exc}") from exc
                self._record_transport_retry(stage, attempt, exc)
                wait = self._retry_wait(attempt, exc=exc)
                # G-6：连接/超时分支与 429 共用累计 max_total_wait=300s 熔断。
                self._check_wait_budget(wait_total, wait,
                                        f"{type(exc).__name__} 连接错误退避")
                self._sleep(wait)
                wait_total += wait
                attempt += 1
                continue
            status = getattr(resp, "status_code", 0)
            try:
                body = resp.json()
            except Exception:  # noqa: BLE001
                body = {}
            if status == 200:
                # G-12：200 空体（content 缺失/空串/仅 thinking block/JSON 不可解析）
                # 不得当成功记 ok=true。关联 2026-10-16 test_04 空回答事故：实呼
                # HTTP 200 返回空 content，账上却是成功，无答案可验收。按可重试错误
                # 在调用循环内退避（不新增 ledger seq），耗尽抛 EmptyResponseError，
                # 由 call_visual 出口记一行 ok=false。
                if not _message_text(body).strip():
                    if attempt + 1 >= self.max_attempts:
                        raise EmptyResponseError(
                            f"HTTP 200 stage={stage} 连续 {self.max_attempts} 次空回答"
                            "（empty/thinking-only content），按失败处理（ok=false）")
                    wait = self._retry_wait(
                        attempt, headers=getattr(resp, "headers", None))
                    self._check_wait_budget(wait_total, wait, "200 空回答退避")
                    logger.warning("200 空回答(HTTP) stage=%s 第 %d 次（内部重试不占 seq），"
                                   "%.1fs 后重试", stage, attempt + 1, wait)
                    self._sleep(wait)
                    wait_total += wait
                    attempt += 1
                    continue
                return resp, body
            text = " | ".join(p for p in (
                str(body.get("message", "")) if isinstance(body, dict) else "",
                _err_field(body, "type"), _err_field(body, "code"),
                _err_field(body, "message"), getattr(resp, "text", "")) if p)
            text = redact(text)
            if status == 404 or "not_found" in _err_field(body, "code").lower() \
                    or "model-not-found" in _err_field(body, "code").lower().replace("_", "-"):
                raise NonRetryableError(f"404/model-not-found stage={stage}：{text}\n{SWAP_HINT}")
            if status in (401, 403):
                raise NonRetryableError(
                    f"HTTP {status} stage={stage}：鉴权失败，检查 ~/.bashrc 的 "
                    f"ANTHROPIC_AUTH_TOKEN 形状与归属（零重试）：{text}")
            if status == 400:
                if _TOO_SMALL_RE.search(text):
                    text += f"（Ark 图像最小边实测 {MIN_IMAGE_EDGE}px）"
                raise NonRetryableError(f"HTTP 400 stage={stage}：{text}")
            if status == 429:
                # m9：信封 type/code 优先（rate_limit_exceeded 即使文案含 quota 也按瞬时限流）
                if _is_quota_http(body, text):
                    state = _write_pause_state(stage, text, self.quota_pause_sec,
                                               state_path=self._pause_state_path)
                    raise GatewayPausedError(state)
                if attempt + 1 >= self.max_attempts:
                    state = _write_pause_state(stage, "429 退避预算耗尽，转长熔断", 600,
                                               state_path=self._pause_state_path)
                    raise GatewayPausedError(state)
                wait = _retry_after_from_headers(getattr(resp, "headers", None))
                if wait is None:
                    wait = min(self.max_backoff,
                               self.base_backoff * (2 ** attempt)) + random.uniform(0, 0.5)
                if wait_total + wait > self.max_total_wait:
                    state = _write_pause_state(stage, "429 等待预算超限，转长熔断", 600,
                                               state_path=self._pause_state_path)
                    raise GatewayPausedError(state)
                logger.warning("瞬时限流(HTTP) stage=%s 第 %d 次，%.1fs 后重试",
                               stage, attempt + 1, wait)
                self._sleep(wait)
                wait_total += wait
                attempt += 1
                continue
            if 500 <= int(status) < 600:
                if attempt + 1 >= self.max_attempts:
                    raise GatewayError(f"HTTP {status} 重试 {self.max_attempts} 次仍失败：{text}")
                # m3：5xx 先尊重 Retry-After 响应头，无头再指数退避 + jitter
                wait = self._retry_wait(attempt, headers=getattr(resp, "headers", None))
                # G-6：5xx 与 429 共用累计 max_total_wait=300s 熔断，超限即重试耗尽。
                self._check_wait_budget(wait_total, wait,
                                        f"HTTP {status} 服务端错误退避")
                self._sleep(wait)
                wait_total += wait
                attempt += 1
                continue
            raise NonRetryableError(f"未分类 HTTP {status} stage={stage}：{text}")

    # ---- D-8：thinking 配置块接受性一次性探针（独立于图，生产传输永不传 thinking） ----

    def _post_once(self, stage: str, model_id: str,
                   content_blocks: list[dict], *, max_tokens: int,
                   timeout: int = 60,
                   extra_payload: "dict | None" = None
                   ) -> tuple[Any, dict, dict]:
        """一次性直 POST /v1/messages（无退避、无 G-12 空体重试）。

        专供 diag_thinking：接受性本身是被测对象——200/type=message 即使只回
        thinking 块也代表 shim 接受了配置块，绝不能像 _post_messages 那样把
        thinking-only 200 当空体重试 5 次（会烧 5 个 seq）。任何 HTTP 响应
        （含 4xx/5xx/非 message 体）都原样返回给调用方判定；只有连接/超时类
        异常照抛（无响应即无证据可落，调用方记 ok=false 后再抛）。凭据/URL/
        headers 与 _post_messages 同一模式。
        """
        token, base_url = _creds()
        url = base_url.rstrip("/") + "/v1/messages"
        payload: dict[str, Any] = {
            "model": model_id, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": content_blocks}]}
        if extra_payload:
            payload.update(extra_payload)
        headers = {
            # 认证头只在这一行出现且永不进日志（redact 过滤器双保险）
            "Authorization": f"Bearer {token}",
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
            OPENCODE_SESSION_HEADER: _opencode_session_id(),
        }
        post = self._raw_transport or requests.post
        # CR-13：一次性直 POST 同样加硬墙钟，避免滴流 bytes 把诊断探针挂死。
        with self._hard_deadline(timeout, stage):
            resp = post(url, headers=headers, json=payload, timeout=timeout)
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001 —— 非 JSON 响应也是证据（status 仍可读）
            body = {}
        return resp, body, payload

    def diag_thinking(self, stage: str, *, max_tokens: int = 2048,
                      budget_tokens: int = 1024, timeout: int = 60) -> dict:
        """D-8 一次性探针：验证方舟 shim 是否接受 Anthropic 正形 thinking 块。

        镜像 call_visual 计费骨架（早暂停门 → preflight → 出口恰好一行
        ok=true/false；缺凭据 seq=null blocked；连接异常记 ok=false 后抛出）。
        与生产路径的两点刻意差异：
        - payload 经 _post_once 一次性单发并附加
          ``thinking={"type":"enabled","budget_tokens":...}``；不开 G-12
          空内容重试（豁免仅限本探针，见 _post_once docstring）；
        - 收到明确 HTTP 响应但被拒绝（非 200，或 200 非 type=message）**不
          抛异常**：记一行 ok=false 并返回 accepted=False 记录，让调用脚本落
          证据、据此刻分支（lead 在 ADAPTATIONS.md 记债，max_tokens 不调）。
        图/runner 永不调用本方法（生产调用点红线测试锁定仅探针脚本 1 处）。
        """
        if stage not in DIAG_THINKING_STAGES:
            raise ValueError(
                f"diag_thinking 只接受 {list(DIAG_THINKING_STAGES)}（硬规则1："
                f"macro/coding 视觉未测，D-8 计划只点名两文本 stage），收到 {stage!r}")
        for name, val in (("max_tokens", max_tokens),
                          ("budget_tokens", budget_tokens)):
            if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                raise ValueError(f"{name} 必须是正整数，收到 {val!r}")
        # Anthropic 规则：启用 thinking 时 max_tokens 必须严格大于 budget_tokens。
        if max_tokens <= budget_tokens:
            raise ValueError(
                f"max_tokens({max_tokens}) 必须严格大于 budget_tokens"
                f"({budget_tokens})（Anthropic thinking 配置规则）")
        model_id = self.model_id(stage)
        if model_id is None:
            anchor = str(self.entry(stage).get("open_question", ""))
            raise preflight_mark(StageUnresolvedError(stage, anchor))
        self._early_pause_gate(stage)
        self._preflight_billing(stage)
        blocks = [{"type": "text",
                   "text": "D-8 thinking 接受性诊断探针：请只用一句话回答 "
                           "1+1 等于几？"}]
        t0 = time.monotonic()
        try:
            resp, body, payload = self._post_once(
                stage, model_id, blocks, max_tokens=max_tokens, timeout=timeout,
                extra_payload={"thinking": {
                    "type": "enabled", "budget_tokens": budget_tokens}})
        except MissingGatewayCredentialError as exc:
            self._record_early_blocked(
                stage, f"missing_gateway_credential: {str(exc)[:200]}")
            raise
        except Exception as exc:  # noqa: BLE001 —— 连接类：无 HTTP 证据，记账后抛出
            if self._billing is not None:
                try:
                    self._billing.record(
                        stage, ok=False, model=model_id,
                        err=f"{type(exc).__name__}: {_error_text(exc)[:300]}")
                except Exception as ledger_exc:  # noqa: BLE001
                    # CR-34：记账失败不得顶掉真正的连接异常（同 call()）。
                    logger.error("ok=false 记账失败（原异常优先）：%s: %s",
                                 type(ledger_exc).__name__,
                                 _error_text(ledger_exc)[:300])
            raise
        latency_ms = int((time.monotonic() - t0) * 1000)

        status = int(getattr(resp, "status_code", 0) or 0)
        btype = body.get("type") if isinstance(body, dict) else None
        accepted = status == 200 and btype == "message"
        content = body.get("content") if isinstance(body, dict) else None
        block_types = ([b.get("type") for b in content
                        if isinstance(b, dict) and isinstance(b.get("type"), str)]
                       if isinstance(content, list) else [])
        texts = ([str(b.get("text", "")) for b in content
                  if isinstance(b, dict) and b.get("type") == "text"]
                 if isinstance(content, list) else [])
        # CR-35：模型回答是自由文本，可能原样复述 token；与 safe_body 同口径
        # 先脱敏再截断，避免密钥材料随证据 JSON 落盘。
        answer_head = redact(texts[0])[:80] if texts else ""
        usage_body = body.get("usage") if isinstance(body, dict) else None
        if not isinstance(usage_body, dict):
            usage_body = {}
        usage = {
            "input_tokens": _dict_usage_num(usage_body, "input_tokens"),
            "output_tokens": _dict_usage_num(usage_body, "output_tokens"),
            "cache_read_input_tokens": _dict_usage_num(
                usage_body, "cache_read_input_tokens"),
            "cache_creation_input_tokens": _dict_usage_num(
                usage_body, "cache_creation_input_tokens"),
        }
        err = None
        if not accepted:
            err = redact(" | ".join(p for p in (
                f"http_status={status}",
                str(body.get("message", "")) if isinstance(body, dict) else "",
                _err_field(body, "type"), _err_field(body, "code"),
                _err_field(body, "message"), getattr(resp, "text", ""))
                if p))[:300]

        if self._billing is not None:
            if accepted:
                self._billing.record(
                    stage, ok=True, model=model_id,
                    tokens_in=usage["input_tokens"],
                    tokens_out=usage["output_tokens"],
                    tokens_cache_read=usage["cache_read_input_tokens"],
                    tokens_cache_create=usage["cache_creation_input_tokens"])
            else:
                self._billing.record(stage, ok=False, model=model_id, err=err)
        if accepted:
            _clear_stale_pause_state(state_path=self._pause_state_path)
        # 证据要带原始响应体，但与网关同口径过一遍 redact（响应体理论上不回显
        # 认证头；此为密钥正则单一源的双保险），redact 失败不丢其余字段。
        try:
            safe_body = json.loads(
                redact(json.dumps(body, ensure_ascii=False)))
        except Exception:  # noqa: BLE001
            safe_body = {}
        return {
            "schema": DIAG_THINKING_SCHEMA,
            "stage": stage,
            "requested_id": model_id,
            "echo_model": body.get("model") if isinstance(body, dict) else None,
            "http_status": status,
            "type": btype,
            "latency_ms": latency_ms,
            # 请求形状只记键名与两个 token 参数：绝不记 URL/认证头/请求文本。
            "request": {"keys": sorted(payload.keys()),
                        "max_tokens": max_tokens,
                        "budget_tokens": budget_tokens},
            "content_block_types": block_types,
            "answer_head": answer_head,
            "usage": usage,
            "accepted": accepted,
            "err": err,
            "body": safe_body,
        }

    def ping_text(self, stage: str, *, max_tokens: int = 512) -> dict:
        model_id = self.model_id(stage)
        t0 = time.time()
        resp, body = self._post_messages(
            stage, model_id, [{"type": "text", "text": "ping，只回复 pong"}],
            max_tokens=max_tokens)
        latency_ms = int((time.time() - t0) * 1000)
        if body.get("type") != "message":
            raise NonRetryableError(
                f"stage={stage} 响应 type={body.get('type')!r}，非 message（200 但语义不对）")
        return {"stage": stage, "requested_id": model_id, "echo_model": body.get("model"),
                "http_status": resp.status_code, "type": body["type"],
                "latency_ms": latency_ms,
                # CR-35：回答先脱敏再入证据（模型可能复述 token）。
                "answer": redact(_message_text(body))[:80]}

    def vision_check(self, *, size: int = 32, max_tokens: int = 16) -> dict:
        """对 visual_rollout 发 32x32 纯红 PNG，断言回答含 red/红（Ark 视觉实证的可复验版）。"""
        stage = VISION_STAGE
        model_id = self.model_id(stage)
        img = _solid_png_b64((255, 0, 0), size)
        blocks = [
            {"type": "image",
             "source": {"type": "base64", "media_type": "image/png", "data": img}},
            {"type": "text",
             "text": "What single color is this solid image? Answer with one English word."},
        ]
        t0 = time.time()
        resp, body = self._post_messages(stage, model_id, blocks, max_tokens=max_tokens)
        latency_ms = int((time.time() - t0) * 1000)
        answer = _message_text(body)
        # n2：用词边界，禁止 "tired"/"redder" 之类子串假绿
        ok = (re.search(r"\bred\b", answer.strip().lower()) is not None) or ("红" in answer)
        record = {"stage": stage, "requested_id": model_id, "echo_model": body.get("model"),
                  "http_status": resp.status_code, "latency_ms": latency_ms,
                  "image": f"{size}x{size} solid red PNG (stdlib-generated, no external asset)",
                  "min_edge_px": MIN_IMAGE_EDGE,
                  # CR-35：回答先脱敏再入证据（模型可能复述 token）。
                  "answer": redact(answer)[:80], "red_assert": bool(ok)}
        if not ok:
            raise GatewayError(f"视觉校验失败：32x32 纯红图回答 {answer!r} 不含 red/红")
        return record

    def validate_models(self, *, max_tokens: int = 512) -> dict:
        # 花费契约（v4.1 M2，与铁律 9/§7.3 同口径）：非 null stage 各一次文本 ping
        # （max_tokens 取 CLI 值，默认 8）；visual_rollout 额外一次视觉 ping，其输出
        # 下限固定 16 token。一批 4 个付费请求，输出上限 3*8+16=40 token。
        results: list[dict] = []
        skipped: list[str] = []

        def _base_doc(status: str) -> dict:
            # CR-38：全仓严格 UTC Z 约定（旧 %z 写本地偏移 +0800）。
            return {"generated_at_iso": utc_now_iso_z(),
                    "endpoint": "anthropic-messages", "status": status,
                    "results": results, "skipped_null": skipped}

        try:
            for stage in STAGES:
                if self.model_id(stage) is None:
                    anchor = self.entry(stage).get("open_question", "")
                    print(f"[gateway SKIP-DUE-TO-NULL] stage={stage} open_question={anchor}")
                    skipped.append(stage)
                    continue
                rec = self.ping_text(stage, max_tokens=max_tokens)
                if stage == VISION_STAGE:
                    rec["vision"] = self.vision_check(max_tokens=max(16, max_tokens))
                    print(f"[gateway VISION OK] stage={stage} answer={rec['vision']['answer']!r}")
                results.append(rec)
                print(f"[gateway PING OK] stage={stage} requested={rec['requested_id']} "
                      f"echo={rec['echo_model']} http={rec['http_status']} "
                      f"type={rec['type']} {rec['latency_ms']}ms")
        except Exception as exc:
            # m4：失败只在新时间戳目录写 FAILURE.json（含已完成的部分结果），
            # 绝不移动 latest——latest 恒指上一次全绿证据，杜绝"最新即全绿"的误读。
            doc = _base_doc("FAIL")
            doc["error_type"] = type(exc).__name__
            doc["error"] = str(exc)[:500]
            fail_path = _write_failure_doc(doc)
            print(f"[gateway VALIDATE FAIL] 部分结果与错误已落 {fail_path}；"
                  f"latest 保持指向上一次全绿（m4）", file=sys.stderr)
            raise
        doc = _base_doc("OK")
        out_path = _write_validate_doc(doc)
        print(f"[gateway VALIDATE OK] results={len(results)} skipped={skipped} -> {out_path}")
        return doc


def _validate_root() -> Path:
    return Path(os.environ.get("SIMPRAXIS_RUN_DIR",
                               "/mnt/artifacts/simpraxis/runs")) / VALIDATE_DIRNAME


def _write_validate_doc(doc: dict) -> Path:
    root = _validate_root()
    ts = time.strftime("%Y%m%d-%H%M%S")
    out_dir = root / ts
    # CR-38：证据目录 0700（与全仓私有目录口径一致）。
    ensure_private_dir(out_dir)
    raw = out_dir / "result.json"
    # S-6：原子写 0600 收口 fsutil。
    atomic_write_text(raw, json.dumps(doc, ensure_ascii=False, indent=2))
    latest = root / "latest"
    # CR-38：临时软链 + os.replace 原子换指，消除 unlink/symlink_to 之间的
    # latest 悬空窗（读者可能看到不存在或旧目标）。
    tmp_link = root / f".latest.tmp-{os.getpid()}-{time.time_ns()}"
    try:
        tmp_link.symlink_to(ts)  # 相对软链（basename 规则）
        os.replace(tmp_link, latest)
    finally:
        try:
            tmp_link.unlink()
        except FileNotFoundError:
            pass
    return raw


def _write_failure_doc(doc: dict) -> Path:
    """m4：校验失败时把部分结果+错误写到新时间戳目录的 FAILURE.json。

    与 _write_validate_doc 的唯一差异：绝不触碰 latest——latest 永远指向最近一次
    全绿证据，"最新时间戳目录"不再隐含成功语义。
    """
    root = _validate_root()
    ts = time.strftime("%Y%m%d-%H%M%S")
    out_dir = root / ts
    # CR-38：证据目录 0700（与全仓私有目录口径一致）。
    ensure_private_dir(out_dir)
    raw = out_dir / "FAILURE.json"
    # S-6：原子写 0600 收口 fsutil。
    atomic_write_text(raw, json.dumps(doc, ensure_ascii=False, indent=2))
    return raw


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--validate-models", action="store_true",
                        help="三阶段实呼校验：每 stage 一次 max_tokens=8 Messages ping，"
                             "visual_rollout 额外 32x32 视觉 ping；结果落 runs/model_validate/")
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--ignore-pause", action="store_true",
                        help="仅对 v1 瞬时限流窗口（resume_at_epoch 为未来时刻且 reason "
                             "非预算/硬顶类）人工清除 quota_pause.json；v2 预算/硬顶熔断、"
                             "resume_at_epoch=null、损坏件一律拒绝且不删除，须走 "
                             "quota_ledger resume --ticket ... --batch-id ...")
    args = parser.parse_args()
    if not args.validate_models:
        parser.error("当前仅支持 --validate-models")

    # pause 生命周期：过期正常态即清除；窗口内默认拒绝（exit 3）；
    # --ignore-pause 仅 v1 瞬时限流窗口可人工清除（G-3）；损坏件 fail-closed（G-14）。
    try:
        state = load_pause_state()
    except PauseStateCorruptError as exc:
        # G-14：损坏既不触网也不许借 --ignore-pause 删除，exit 2 交人工核查。
        print(f"[gateway VALIDATE BLOCKED] {exc}", file=sys.stderr)
        return 2
    if state is not None:
        try:
            expired = is_paused() is None
        except PauseStateCorruptError as exc:
            print(f"[gateway VALIDATE BLOCKED] {exc}", file=sys.stderr)
            return 2
        if expired:
            _state_path().unlink(missing_ok=True)
            print("[gateway] 检测到已过期的 quota_pause.json，已清除")
        elif args.ignore_pause:
            # G-3：v2/预算硬顶/resume=null 一律拒绝且不删件（关联 2026-10-16 三次
            # test_04 误触实呼：validate --ignore-pause 曾无票越过预算硬顶账外实付）。
            allowed, msg = pause_ignore_allowed(state)
            if not allowed:
                print(f"[gateway VALIDATE BLOCKED] {msg}", file=sys.stderr)
                return 3
            _state_path().unlink(missing_ok=True)
            print("[gateway] --ignore-pause：人工确认瞬时限流已恢复，清除熔断状态后继续")
        else:
            print(f"[gateway VALIDATE BLOCKED] 仍在配额熔断窗口内：{state.get('resume_at_iso')}；"
                  f"确认恢复后加 --ignore-pause（仅限 v1 瞬时限流窗口）", file=sys.stderr)
            return 3

    # m2：构造器（读 stage_models.yaml/open-questions 锚点）同样包在 try 内——
    # 配置错误过去会裸 traceback 且退出码不确定；现在统一走退出码契约。
    # G-13：validate 是账外实呼路径（设计上不挂 QuotaLedger），显式 unguarded=True，
    # 由红线扫描测试锁定该豁免白名单。
    try:
        gw = ModelGateway(unguarded=True)
        gw.validate_models(max_tokens=args.max_tokens)
    except GatewayPausedError as exc:
        print(f"[gateway VALIDATE BLOCKED] {exc}", file=sys.stderr)
        return 3
    except NonRetryableError as exc:
        # 404 换模指引 / 401 鉴权 / 400 参数：立即失败，信息必须可执行
        print(f"[gateway VALIDATE FAIL] {exc}", file=sys.stderr)
        return 2
    except GatewayError as exc:
        # 配置缺失/锚点不逐字/视觉断言失败/重试耗尽等一切已知网关错误：stderr + 2，
        # 不向调用方泄漏 traceback（m2）。失败证据见新时间戳目录的 FAILURE.json。
        print(f"[gateway VALIDATE FAIL] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
