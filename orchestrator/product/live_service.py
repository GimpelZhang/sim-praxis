"""B 批通用真实生产服务接线（SimPraxis 1.1）：Gate1 → L3 设计 → 冻结 →
求解/修复 → 宿主独立验证 → 结果/签收卡 → 真实 KB 写入/使用证据。

通用能力入引擎仓；题目专属契约/验收方案/隐测只存在于任务包与宿主保管区。
开发者接力禁令：服务只从任务原话 + Gate1 绑定契约/公开验收契约自动生成输入，
不读取/注入任何人工提示文件或指定脚本路径；失败只给公开反馈与预算修复。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from orchestrator.product import delivery_format as DF
from orchestrator.product import delivery_host as DH
from orchestrator.product import report_render as RR
from orchestrator.product.acceptance import TwoLookupPolicy
from orchestrator.product.errors import ProductError
from orchestrator.product.no_start_proof import (
    VerifiedNoStartProof, _build_verified_no_start_proof)
from orchestrator.product.config import ProductConfig
from orchestrator.product.execution_health import (
    assess_takeover_decision, classify_health, health_from_watchdog)
from orchestrator.product.gate1 import decision_problem, get_decision
from orchestrator.product.production import ProductionWorker
from orchestrator.product.delivery_format import (
    render_design_contract_text, render_result_schema_text,
    render_solve_format_text)
from orchestrator.product.live_cards import (
    _open_store, send_gate1_and_wait, send_result_card,
    send_signoff_cards_and_wait)
from orchestrator.product.live_session import (
    DEFAULT_IMAGE, LiveSessionSpec, now_iso, run_live_session,
    run_verifier_container, sanitize_copy_workspace, sha256_bytes,
    sha256_file)
from orchestrator.product.modes import (
    assert_production_config, assert_production_task, claim_root_mode,
    read_root_mode, real_execution_capability)
from orchestrator.product.session_meter import SessionMeter
from orchestrator.product.task_store import TaskStore
from orchestrator.rsi_bridge.session_ledger import (
    SessionLedger, SessionLedgerError)
from orchestrator.product.writer_core import (
    ProductionWriterAdapter, backup_before_first_write,
    candidate_summary_digest, read_only_inventory)
from orchestrator.product.usage import UsageLedger

DATA_ROOT = "/mnt/artifacts/embodied-kb/data"
DATA_PRODUCT_ROOT = "/mnt/artifacts/embodied-kb/data/product"
KB_ROOT = "/home/vipuser/embodied-ai-sim-knowledge-base"

DESIGN_PROMPT = """你是独立验收方案设计会话（L3），任务：为下面这份【用户原始目标 +
Gate1 绑定约束】设计可机器判定的验收方案、独立验证器与隐藏输入规格。
你不得看到任何求解结果；不得读取 /work/input 之外的宿主路径；不得使用网络。

【环境事实】{ENVIRONMENT_FACTS}

【必须产出】全部写入 /work/design_out/：
1) `acceptance_design.json`，schema=`simpraxis.product.l3_acceptance_design.v1`，字段：
   - task_id: 字符串；summary: 简短验收方法摘要；
   - public_contract: 对象（**求解者唯一可见的验收契约**，绝不含 hidden_inputs 或隐测值）：
     至少含 `requirements`（逐条可测要求列表）、`solver_outputs`（求解者在 /work 必须产出的
     文件/目录与命令接口的机器可读规格）、`public_initial_conditions`
     （公开初态/扰动/工况，若原目标要求公开初态）、`public_criteria`
     （每项：id/requirement/observable/unit/boundary/source/method）；
   - criteria: 列表，每项 id/requirement/observable/unit/source/boundary/method/
     failure_manifestation/rerun_method（source ∈ user_requirement|verified_rule|
     physics_derivation|pending_hypothesis）；
   - hidden_inputs: 对象/列表（**宿主保管**：隐藏初态/扰动/复核输入；求解者不可见；**必须内嵌完整隐藏输入对象本身**——宿主以它冻结/校验；若另写了 design_out/hidden_inputs.json，可将完整对象直接内嵌，或在此写 `{"source_file":"hidden_inputs.json"}` 指针由宿主安全解析；仅元数据 stub 会被拒）；
   - verifier_entry: "verify.py"；controls_manifest: "controls/controls.json"。
2) `verify.py`：独立验证器，宿主将在无网络只读容器内执行：
   `python verify.py --workspace <solver_work_dir> --hidden <hidden_inputs.json>`
   必须自己读取/重算原始状态/交付物（不信任自报），最终向 stdout 最后一行打印 JSON：
   `{"accepted": bool, "verdict": "success"|"negative"|"fail",
     "checks":[{"id","ok","public_message"}], "metrics":{...}, "public_feedback":[...]}`
   只读 /workspace，不写 /workspace，不联网，不依赖宿主绝对路径；
   至少拒收：仅自报成功、仅静态视频、旧轨迹重放、错误单位、只代公式、缺原始证据；
   正向达标条件与公开契约一致。
3) `controls/controls.json`：JSON 列表，至少 3 项：
   `{"kind":"positive","workspace":"controls/positive","expected_accepted":true}`
   `{"kind":"fake_success","workspace":"controls/fake_success","expected_accepted":false}`
   `{"kind":"boundary_error","workspace":"controls/boundary_error","expected_accepted":false}`
   并在每个 workspace 目录放置对应的合成样例工件，使 verify.py 能实际运行；
   宿主将逐项运行 verify.py 检查正控能过、假成功/边界错误被拒。
4) `hidden_inputs.json`（可选分文件）：隐藏输入对象（绝不进求解者工作区）；与 `acceptance_design.hidden_inputs` 必须一致（宿主优先内嵌对象，指针 `source_file` 时安全读取 design_out 下该文件并冻结解析后的完整对象）。
5) 请在写完后自己用 Python 运行 verify.py 对照每个 control workspace（不联网），
   确认正控通过且假成功/边界错误被拒，再结束会话。不得在最终回复粘贴隐藏输入。
【路径规范】public_contract 中凡涉及清单/媒体/帧等文件路径字段，必须明确其相对基准目录（例如相对工作区或相对 media/<case_id>/）；verify.py 读取这些路径时须校验位于允许根内并拒绝缺失/越界/sha 不符。
【证据枚举】若 public_contract 要求 KB/工具使用证据的 adopted_assets.gain_grade，必须写明允许枚举值：none|matched|adopted_not_reproduced|reproduced|measured（区分命中/采用/增益，禁止用未声明的自造等级）。
【宿主留出运行协议】若验收要求宿主在 verify 前用隐藏初态执行求解方工具：hidden_inputs 须含 host_run_protocol（机器可读命令可放 command 字符串/argv 列表，或 steps 内一行 `run: ...`；占位符 `<workspace>`、`<hidden_state.json>`、`<hidden_case.case_id>` 等）、hidden_case（至少 case_id/run_dir_rel）与 hidden_initial_state.state（隐藏初态 JSON 对象）；宿主在隔离容器以 /workspace 可写副本执行命令（隐藏初态只读挂载于 /host_run/hidden_state.json），待 host_run_protocol.expected_hidden_run_dir_rel 生成后再只读运行 verify.py。expected_hidden_run_dir_rel 同样支持上述 `<...>` 占位符（宿主等值替换；未解析占位符/绝对路径/越界即拒，缺省回退 hidden_case.run_dir_rel）。多隐藏留出用例：hidden_initial_state 可给 `cases: {case_id: 状态对象}`，host_run_protocol 给 `runs: [{case_id, run_dir_rel, state_file_rel?}]`（或 hidden_cases 列表）；命令与 expected_hidden_run_dir_rel 使用 `<hidden_case.case_id>` 等占位符，宿主逐例把对应状态只读挂载 `/host_run/hidden_state.json`、逐例替换并执行命令、逐例校验输出目录（未解析/越界/已存在/缺失/rc≠0 即拒绝）并逐例留证后再只读运行 verify.py。
多例元数据合法组合与去重规则：`hidden_cases`（无 command 的用例元数据列表）与 `host_run_protocol.runs` 可二选一；两者同时提供时，相同 case_id 的条目必须元数据完全一致（run_dir_rel/state_file_rel 等共享键不得冲突），宿主会按 runs 顺序优先、hidden_cases 补足去重合并；同一列表内重复 case_id、跨表同一 case_id 元数据冲突、case_id 不在 `hidden_initial_state.cases`、条目缺必需 case_id、或相对路径/占位符非法均拒绝（错误码区分 `host_run_duplicate_case` 与 `host_run_case_conflict`）。示例（合法）：`hidden_cases=[{"case_id":"h_a","run_dir_rel":"runs/h_a"},{"case_id":"h_b","run_dir_rel":"runs/h_b"}]` 且 `runs` 给出完全相同两条可同时存在；`host_run_protocol.expected_hidden_run_dir_rel="runs/<hidden_case.case_id>"`。
""" + render_design_contract_text() + """
【字段必填/null 精确规则】required 字段必须出现，非 nullable 的 required 字段不得为 null；optional 可省略（null 视为缺省，即使 nullable=false 也不报错）；显式 nullable 的 required 字段允许 null；显式 nullable 的 optional 字段允许 null。`extra_fields[].example` 必填且不可为 null（required=true, nullable=false），必须给非 null 示例值（不能写 `example: null`）。
【设计契约机器可读 schema 与自检】`/work/input/DESIGN_CONTRACT_SCHEMA.json` 由宿主 canonical 字段表生成（递归 type/required/nullable/enum/fields/item），与宿主 validator 同源；`/work/input/design_selfcheck.py` 直接嵌入同一 validator 规则。结束会话前必须运行并让其通过：
  `cd /work && python3 -I /work/input/design_selfcheck.py --design-selfcheck /work/design_out/acceptance_design.json > /work/design_out/design_selfcheck.txt`
输出 `DESIGN CONTRACT OK` 即通过；若有问题会逐条输出 `[class] path: message` 并可据输出修正 `acceptance_design.json`。自检结果纳入 `design_out/design_selfcheck.txt`；宿主仍用同一权威 validator 复核，不得只信自检。
verify.py 每条 check 必须带 `category`（format|observation|target），format 类还须带 `field`。format field 的合法取值只有三类（canonical 路径唯一）：(1) `/work/input/DESIGN_CONTRACT_SCHEMA.json` 的 `allowed_format_base_fields` 列出的 canonical 路径；(2) `public_contract.extra_fields` 中声明的 path；(3) `episodes.measurements[].<required_measurements[].name>`。**文件路径不接受**：`records/episodes.jsonl`、`records/episodes.jsonl.*`、`result_summary.json` 等含 `/` 或 `.jsonl`/`.json` 路径形式一律判未声明字段（instrument 失败）；请改用 canonical 字段路径。映射样例：`records/episodes.jsonl` / `records/episodes.jsonl.episode_id` → `episodes.episode_id`（整段记录级问题可用 observation/target 或 canonical 字段）；`records/episodes.jsonl.measurements.name` → `episodes.measurements[].name`；`records/episodes.jsonl.media` → `episodes.media`；`records/episodes.jsonl.rerun_of` → `episodes.rerun_of`。读未声明字段按 canonical format field 报该字段。
`design_selfcheck.py` 还会用 AST 静态检查 `verify.py` 中 dict `"field": "..."` 与调用 `field=...`/带 `field` 形参的 field 字面量：含路径形式或未声明 field 会报错；动态变量无法静态解析时会警告，必须改为显式 canonical 字符串字面量。宿主仍用 classify 权威判定，不放宽。宿主会按格式定义+extra_fields+episode_plan 生成结构合法占位工作区送 verify.py 做冻结前接口检查。
接口样例说明：宿主生成的接口样例工作区只含基础格式表（result_summary/records）、episode_plan 与 episodes.measurements[] 的 extra_fields，不包含 solver_outputs、runs、自定义 sim_meta 等文件；verify.py 在该样例上不得崩溃/抛异常。缺自定义交付物可按 observation/target 报失败，或在已声明 extra_fields 字段上报 format（自定义 solver_outputs 路径若要做 format 校验，必须同时在其 extra_fields 中声明，否则按未声明字段计 instrument 失败；宿主在接口样例上记入 expected_missing_custom_outputs，不作为冻结失败）；未声明字段、缺 category、基础格式字段/已有 measurement 字段 format 错仍判设计接口失败。
宿主产出只读汇总 `/derived/aggregate.json`（只读挂载），验收器应读取它而不是重算宿主分母/角色。
【KB 资产摘要】/work/input/KB_SUMMARY.json 为经 KB 授权路径检索得到的公开/已签收资产摘要（清单与元数据，不含其它任务工作区/结果）；如与目标相关可纳入方案设计。
【用户原话与 Gate1 约束】见 /work/input/USER_GOAL.md 与 /work/input/GATE1_CONTRACT.md。
"""

SOLVE_PROMPT = """你是求解会话。请仅依据【用户原始目标 + Gate1 绑定约束 + 公开验收契约】
在隔离工作区 /work 内完成真实仿真/代码工作并产出交付物。禁止访问 /work 以外宿主路径，
禁止联网（只有模型代理）。不得伪造结果、不得只写自报/静态视频/只代公式；证据必须真实可复核。

【环境事实】{ENVIRONMENT_FACTS}

【输入】/work/input/ 只读：USER_GOAL.md、GATE1_CONTRACT.md、PUBLIC_CONTRACT.json、
RESULT_SCHEMA.md、selfcheck.py（交付格式自检，可用 `python -I input/selfcheck.py` 运行）、
可用 KB 摘要与已签收资产（如有，位于 input/kb_assets/，仅可用于本任务），
如为修复轮另有 input/PREVIOUS_FEEDBACK.md（只含公开失败反馈）。
【必须产出】在 /work/ 按 PUBLIC_CONTRACT 与下列由统一格式定义生成的交付说明产出真实
工件与复跑入口：
""" + render_solve_format_text() + """
要求：媒体文件必须真实生成（如工程单的视频/帧）；候选仅列本任务真实产出、可复用者，
不得包含隐藏测试或未验证声明；如某项未达标，在 limits/unknowns 如实写明。
"""


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _sha_text(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def _write_json(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_name(
        f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2,
                              sort_keys=True) + "\n", encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    os.replace(tmp, p)


def _git_head(repo: Path) -> str:
    r = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                       capture_output=True, text=True, timeout=20)
    return r.stdout.strip() if r.returncode == 0 else "UNKNOWN"


def _sanitize_public_report(rep: Mapping[str, Any]) -> dict[str, Any]:
    checks = []
    for c in rep.get("checks") or []:
        if isinstance(c, Mapping):
            checks.append({"id": str(c.get("id", "")), "ok": bool(c.get("ok")),
                           "public_message": str(c.get("public_message", ""))[:400]})
    out = {"accepted": bool(rep.get("accepted")),
           "verdict": str(rep.get("verdict", "")), "checks": checks,
           "public_feedback": list(rep.get("public_feedback") or [])[:20],
           "metrics": rep.get("metrics") or {}}
    return out


_HIDDEN_REAL_KEYS = ("hidden_initial_state", "host_run_protocol",
                     "hidden_checks", "hidden_case", "hidden_cases",
                     "public_expectations")


def _resolve_design_hidden_inputs(dout: Path, hidden: Any) -> Any:
    """解析设计产物的隐藏输入：内嵌完整对象为准，兼容 source_file 指针。

    - 内嵌 Mapping/list 且非空：直接采用（canonical）。
    - 元数据指针（含 ``source_file`` 且无真实隐藏键）：安全解析
      ``design_out/<source_file>``（相对路径、禁绝对/.. /符号链接/越界、
      必须位于 dout 内、常规文件、JSON 非空对象/列表）。
    - 空对象、仅元数据 stub、缺失/非法文件、越界：一律 fail-closed。
    """
    if hidden is None or hidden == {} or hidden == []:
        raise ProductError("DESIGN_HIDDEN_INPUTS_MISSING",
                           "acceptance_design.hidden_inputs 缺失/为空")
    if isinstance(hidden, Mapping) and "source_file" in hidden and \
            not any(k in hidden for k in _HIDDEN_REAL_KEYS):
        src = hidden.get("source_file")
        if not isinstance(src, str) or not src or src.startswith("/") or \
                "\\" in src or any(p in ("", ".", "..") for p in src.split("/")):
            raise ProductError("DESIGN_HIDDEN_INPUTS_INVALID",
                               f"hidden_inputs.source_file 非法：{src!r}")
        dres = Path(dout).resolve()
        fp = (dres / src).resolve(strict=False)
        try:
            fp.relative_to(dres)
        except ValueError:
            raise ProductError("DESIGN_HIDDEN_INPUTS_INVALID",
                               f"hidden_inputs.source_file 越界：{src!r}") \
                from None
        if fp.is_symlink() or not fp.is_file():
            raise ProductError("DESIGN_HIDDEN_INPUTS_MISSING",
                               f"hidden_inputs.source_file 缺失/非常规文件：{src!r}")
        try:
            obj = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ProductError("DESIGN_HIDDEN_INPUTS_INVALID",
                               f"hidden_inputs.source_file JSON 不可解析：{exc}") \
                from None
        if not isinstance(obj, (Mapping, list)) or not obj:
            raise ProductError("DESIGN_HIDDEN_INPUTS_INVALID",
                               "source_file 指向的隐藏输入非空对象/列表不成立")
        return obj
    if isinstance(hidden, Mapping) and \
            any(k in hidden for k in ("contains", "held_by_host",
                                      "delivered_to_solver")) and \
            not any(k in hidden for k in _HIDDEN_REAL_KEYS):
        raise ProductError("DESIGN_HIDDEN_INPUTS_INVALID",
                           "hidden_inputs 仅含元数据 stub（缺真实隐藏对象；"
                           "请内嵌完整对象或用 source_file 指向 design_out 内 JSON）")
    if not isinstance(hidden, (Mapping, list)) or not hidden:
        raise ProductError("DESIGN_HIDDEN_INPUTS_INVALID",
                           "hidden_inputs 必须是非空对象/列表")
    return hidden


class LiveProductionService:
    def __init__(self, cfg: ProductConfig, *, contract: Mapping[str, Any],
                 evidence_root: Path | None = None,
                 feishu_dir: Path | None = None,
                 owner: str | None = None,
                 probe_fn: "Callable[[Mapping[str, Any]], Mapping[str, Any]] | None" = None,
                 provisioning_hooks: "Mapping[str, Any] | None" = None):
        assert_production_config(cfg)
        self.cfg = cfg
        self.owner = owner or f"prod-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.probe_fn = probe_fn
        self.provisioning_hooks = dict(provisioning_hooks or {})
        self.repo = Path(__file__).resolve().parents[2]
        extra = dict(getattr(cfg, "extra", {}) or {})
        # 数据根由配置 extra 给出；缺省值等于现行常量（旧配置行为不变）
        self.data_root = str(extra.get("data_root") or DATA_ROOT)
        self.kb_root = str(extra.get("kb_root") or KB_ROOT)
        if extra.get("data_product_root"):
            self.data_product_root = str(extra["data_product_root"])
        elif extra.get("data_root"):
            self.data_product_root = str(Path(self.data_root) / "product")
        else:
            self.data_product_root = DATA_PRODUCT_ROOT
        # 共享通道根（feishu_state/回调库进程内唯一）；任务记录落各自任务 evidence
        self.evidence_root = Path(evidence_root) if evidence_root is not None \
            else Path(cfg.root) / "evidence"
        self.evidence_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.contract = dict(contract)
        self.feishu_dir = Path(feishu_dir) if feishu_dir else \
            self.evidence_root / "feishu_state"
        self.feishu_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.channel_dir = self.feishu_dir.parent if feishu_dir is not None \
            else self.evidence_root
        self.store = TaskStore(cfg.root)
        # W5：发布后持有 slot 期间的活动代次 fencing 上下文。
        self._write_fence: "tuple[str, int] | None" = None
        self.engine_version = _git_head(self.repo)
        self.worker = ProductionWorker(
            cfg, owner=self.owner, lease_ttl_s=self._lease_ttl_s(),
            probe_fn=probe_fn, store=self.store)

    def _live_product_root_allowed(self) -> bool:
        """仅当配置的 product 根就是默认活数据层根时才需要显式 live 授权。"""
        live = Path(ProductionWriterAdapter.LIVE_PRIVATE_PRODUCT_ROOT) \
            .resolve(strict=False)
        prod = Path(self.data_product_root).resolve(strict=False)
        return prod == live

    def _task_evidence(self, tid: str) -> Path:
        """本任务证据/记录目录（gate1/result 回执、签收映射、修订记录等按任务分开）。"""
        p = self.store.task_path(tid, "evidence")
        p.mkdir(parents=True, exist_ok=True, mode=0o700)
        return p

    # -- state/budget -------------------------------------------------------
    def _state_path(self, tid: str) -> Path:
        return self.store.task_path(tid, "state", "live_service_state.json")

    def _load_state(self, tid: str) -> dict[str, Any]:
        p = self._state_path(tid)
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
        st = {"schema": "simpraxis.product.live_service_state.v1",
              "task_id": tid, "engine_version": self.engine_version,
              "sessions": [], "solve_attempts": 0, "repairs_used": 0,
              "active_seconds": 0.0, "start_task_bytes": 0,
              "created_utc": now_iso()}
        _write_json(p, st)
        return st

    @staticmethod
    def _fence_parts(fence: Any) -> "tuple[str, str, int]":
        """解析 fence：("run"|"delivery", owner, generation) 或兼容 2 元组=run。"""
        if isinstance(fence, (tuple, list)):
            if len(fence) == 3:
                kind, owner, gen = fence
                if kind not in ("run", "delivery"):
                    raise ProductError("FENCED_OUT", f"非法 fence kind：{kind!r}")
                return str(kind), str(owner), int(gen)
            if len(fence) == 2:
                return "run", str(fence[0]), int(fence[1])
        raise ProductError("FENCED_OUT", f"非法 fence：{fence!r}")

    def _save_state(self, tid: str, st: Mapping[str, Any], *,
                    fence: Any = None) -> None:
        fence = fence or self._write_fence
        if not fence:
            raise ProductError(
                "FENCED_OUT",
                "_save_state 需要显式 generation fence（禁止无 fence 写 state）")
        kind, owner, generation = self._fence_parts(fence)
        text = json.dumps(dict(st), ensure_ascii=False, indent=2,
                          sort_keys=True) + "\n"
        self.store.write_task_file_fenced(
            tid, owner, generation, "state",
            "live_service_state.json", text, fence_kind=kind)

    def _event(self, tid: str, kind: str, detail: Mapping[str, Any]) -> None:
        with self.store._tx() as conn:  # noqa: SLF001
            self.store._event(conn, tid, kind, detail, None)  # noqa: SLF001

    @staticmethod
    def _hidden_tokens(obj: Any, out: set[str] | None = None) -> set[str]:
        out = out if out is not None else {"/host_run", "hidden_inputs.json",
                                           "/verify/"}
        stack = [obj]
        while stack:
            x = stack.pop()
            if isinstance(x, Mapping):
                for k, v in x.items():
                    if isinstance(k, str) and len(k) >= 4:
                        out.add(k)
                    stack.append(v)
            elif isinstance(x, list):
                stack.extend(x)
            elif isinstance(x, str) and len(x) >= 4:
                out.add(x)
        return out

    @staticmethod
    def _redact(text: str, tokens: set[str]) -> str:
        for t in sorted(tokens, key=len, reverse=True):
            if len(t) >= 4 and t in text:
                text = text.replace(t, "[hidden]")
        return text

    def _instrument_stop(self, tid, owner, gen, st, detail, attempt):
        self._event(tid, "instrument_defect", {"attempt": attempt,
                                               "detail": str(detail)})
        return self._publish_error(tid, owner, gen, st, "INSTRUMENT_DEFECT",
                                   "仪器缺陷：" + str(detail))

    @staticmethod
    def _fail_feedback(lines):
        return {"accepted": False, "verdict": "fail", "checks": [],
                "public_feedback": list(lines)}

    def _task_bytes(self, tid: str) -> int:
        total = 0
        root = self.store.task_dir(tid)
        for p in root.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                pass
        return total

    def _effective_usage(self, st: Mapping[str, Any], tid: str | None = None
                         ) -> "tuple[int, float, int]":
        """F-retry：自身计数 + immutable inherited_usage；普通任务无继承按 0。"""
        cur_sessions = len(st.get("sessions") or [])
        try:
            cur_active = float(st.get("active_seconds", 0) or 0)
            cur_repairs = int(st.get("repairs_used", 0) or 0)
        except (TypeError, ValueError):
            raise ProductError("BUDGET_STATE_INVALID", "状态预算字段非法") from None
        is_retry = bool(st.get("revision_of") or st.get("retry_request_id"))
        task_row = None
        if tid:
            try:
                task_row = self.store.get_task(tid)
                is_retry = is_retry or bool(task_row.get("revision_of"))
            except ProductError:
                pass
        inh = st.get("inherited_usage")
        if inh is None:
            if is_retry:
                raise ProductError("BUDGET_STATE_MISSING",
                                   "linked retry 缺 inherited_usage（fail-closed）")
            return cur_sessions, cur_active, cur_repairs
        if not isinstance(inh, Mapping):
            raise ProductError("BUDGET_STATE_INVALID", "inherited_usage 非对象")
        try:
            if any(isinstance(inh.get(k), bool) for k in
                   ("sessions", "active_seconds", "repairs")):
                raise ValueError("bool")
            ih_s = int(inh["sessions"])
            ih_a = float(inh["active_seconds"])
            ih_r = int(inh["repairs"])
            if ih_s < 0 or ih_a < 0 or ih_r < 0:
                raise ValueError("negative")
        except (KeyError, TypeError, ValueError):
            raise ProductError("BUDGET_STATE_INVALID",
                               "inherited_usage 必须含非负 sessions/active_seconds/repairs") from None
        if is_retry and tid:
            reqp = self.store.task_path(tid, "state", "retry_request.json")
            if not reqp.is_file():
                raise ProductError("BUDGET_STATE_MISSING",
                                   "linked retry 缺 state/retry_request.json")
            try:
                req = json.loads(reqp.read_text(encoding="utf-8"))
                want = str(req.get("inherited_usage_sha256") or "")
                got = hashlib.sha256(
                    _canon(dict(inh)).encode("utf-8")).hexdigest()
                if not want or got != want:
                    raise ProductError("BUDGET_STATE_TAMPERED",
                                       "inherited_usage 与持久快照摘要不符")
            except ProductError:
                raise
            except Exception:
                raise ProductError("BUDGET_STATE_INVALID",
                                   "retry_request.json 损坏") from None
        elif is_retry and not tid:
            raise ProductError("BUDGET_STATE_MISSING",
                               "linked retry 预算核验缺 task_id")
        if is_retry and tid:
            # 保守 reserve（争议 reserved effect）：必须显式入不可变快照且与
            # Gate1 绑定 budget 一致；缺失/篡改一律拒绝启动（fail-closed）。
            rs, ra = _parse_conservative_reserve(
                inh, require=True, missing_code="BUDGET_STATE_MISSING")
            b = dict((task_row or {}).get("budget") or {})
            for key, expect in (
                    (_RESERVE_SESSIONS_KEY, rs),
                    (_RESERVE_SECONDS_KEY, ra)):
                got = b.get(key)
                if isinstance(got, bool) or not isinstance(got, int) \
                        or got != expect:
                    raise ProductError(
                        "BUDGET_STATE_TAMPERED",
                        f"task budget 与 inherited_usage reserve 不一致：{key}")
            for key, expect in (
                    (_LEDGER_INHERITED_SESSIONS_KEY, ih_s),
                    (_LEDGER_INHERITED_ACTIVE_KEY, int(math.ceil(ih_a)))):
                if key in b and b.get(key) != expect:
                    raise ProductError(
                        "BUDGET_STATE_TAMPERED",
                        f"task budget 与 inherited_usage 账本继承不一致：{key}")
            # W6 实时家族预算：覆盖同源所有后代与 sibling；不从 state 快照
            # 取数（快照仅校验不可变摘要），缺失/未结账即 fail-closed。
            # 保守 reserve 不可释放/回退，直接计入有效用量（会话+时间双计）。
            try:
                _root, family_ids, _by_id = _retry_family(self.store, tid)
                fam_s, fam_a, fam_r = 0, 0.0, 0
                for fid in family_ids:
                    own = _retry_ledger_usage(
                        self.store, fid, label=f"家族任务 {fid}")
                    fam_s += int(own["sessions"])
                    fam_a += float(own["active_seconds"])
                    fam_r += int(own["repairs"])
            except ProductError as exc:
                raise ProductError(
                    "BUDGET_STATE_UNKNOWN",
                    f"家族预算实时聚合失败：{exc.code}: {exc.detail}") from None
            return (fam_s + rs, float(int(math.ceil(fam_a)) + ra), fam_r)
        return cur_sessions + ih_s, cur_active + ih_a, cur_repairs + ih_r

    def _check_budget(self, tid: str, st: dict[str, Any],
                      *, extra_active_s: float = 0.0,
                      check_repair: bool = True) -> None:
        now_free = shutil.disk_usage(self.cfg.root).free
        if now_free < self.cfg.min_free_bytes:
            raise ProductError("BUDGET_STOP", f"DISK_LOW free={now_free}")
        if st["start_task_bytes"] == 0:
            st["start_task_bytes"] = self._task_bytes(tid)
        delta = max(0, self._task_bytes(tid) - st["start_task_bytes"])
        if delta >= self.cfg.max_disk_delta_bytes:
            raise ProductError("BUDGET_STOP", f"DISK_DELTA_CAP {delta}")
        sessions_used, active_used, repairs_used = self._effective_usage(st, tid)
        if active_used + extra_active_s >= self.cfg.max_active_seconds:
            raise ProductError("BUDGET_STOP", "ACTIVE_TIME_CAP")
        if sessions_used >= self.cfg.max_sessions:
            raise ProductError("BUDGET_STOP", "SESSION_CAP")
        if check_repair and repairs_used >= self.cfg.max_repair_rounds:
            raise ProductError("BUDGET_STOP", "REPAIR_ROUND_CAP")

    def _platform_profile_path(self) -> str | None:
        env = self.contract.get("environment") or {}
        if not isinstance(env, Mapping):
            return None
        p = env.get("platform_profile")
        return str(p) if p else None

    def _lease_ttl_s(self):
        """执行租约 TTL 由配置 extra.lease_ttl_s 给出（缺省 120s），不再超长兜底。"""
        extra = dict(getattr(self.cfg, "extra", {}) or {})
        val = extra.get("lease_ttl_s", 120)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
            return 120
        return val

    def _resolve_timeout(self, name: str, default: int,
                         explicit: int | None = None) -> int:
        if explicit is not None:
            return int(explicit)
        env = self.contract.get("environment") or {}
        timeouts = env.get("timeouts") if isinstance(env, Mapping) else None
        if isinstance(timeouts, Mapping) and timeouts.get(name) is not None:
            try:
                val = int(timeouts[name])
            except (TypeError, ValueError):
                val = 0
            if val > 0:
                return val
        return int(default)

    def _budget_exhausted(self, st: Mapping[str, Any],
                          tid: str | None = None) -> bool:
        sessions_used, active_used, _ = self._effective_usage(st, tid)
        return (active_used >= float(self.cfg.max_active_seconds) or
                sessions_used >= int(self.cfg.max_sessions))

    def _session_timeout_s(self, active_seconds: float,
                           requested_timeout_s: int) -> int:
        """在 active 帽内给出本轮会话墙钟上限（含启动/清理余量，单一 +60 只在服务层）。"""
        remaining = int(self.cfg.max_active_seconds - float(active_seconds))
        usable = min(int(requested_timeout_s), max(0, remaining - 60))
        if usable <= 30:
            raise ProductError("BUDGET_STOP", "ACTIVE_TIME_CAP")
        return usable

    def _run_session(self, tid: str, st: dict[str, Any], *, phase: str,
                     session_id: str, workspace: Path, prompt: str,
                     input_files: Mapping[str, str],
                     timeout_s: int, task: Mapping[str, Any],
                     owner: str | None = None,
                     generation: int | None = None,
                     repair: bool = False
                     ) -> dict[str, Any]:
        self._check_budget(tid, st, check_repair=False)
        eff_sessions, eff_active, _ = self._effective_usage(st, tid)
        timeout_s = self._session_timeout_s(eff_active, int(timeout_s))
        model = os.environ.get("ANTHROPIC_MODEL", "") or "UNKNOWN"
        session_digest = _sha_text(
            session_id + "\n" + prompt +
            json.dumps(dict(input_files), ensure_ascii=False,
                       sort_keys=True))
        eff_key = TaskStore.effect_key(
            tid, int(task.get("version", 1)), f"session-{phase}",
            session_digest)
        eff = self.store.reserve_effect(
            tid, eff_key, "session_budget",
            payload={"session_id": session_id, "phase": phase,
                     "revision": int(task.get("version", 1))})
        if eff["action"] == "skip":
            raise ProductError("EFFECT_ALREADY_CONFIRMED",
                               "同输入会话额度已确认，拒绝重放")
        if eff["action"] == "reconcile":
            raise ProductError("EFFECT_RECONCILIATION_REQUIRED",
                               f"会话副作用未决（{eff['state']}），停在待对账")
        # W2：reserved→starting 的 CAS 必须在写会话账与启动之前成功；
        # CAS 失败即中止，不写 start、不启动容器。
        self.store.begin_effect(tid, eff_key, detail={
            "session_id": session_id, "phase": phase})
        inherited_sessions = max(0, eff_sessions - len(st.get("sessions") or []))
        meter = SessionMeter(self.store.task_path(tid, "state",
                                                  "sessions.jsonl"),
                             hard_cap_sessions=max(
                                 1, int(self.cfg.max_sessions) - inherited_sessions))
        try:
            meter.start_session(
                session_id=session_id, model=model,
                touchpoint=f"b:{phase}",
                meta={"repair": bool(repair), "phase": phase})
        except ProductError as exc:
            raise ProductError("BUDGET_STOP", exc.code) from None
        hb_stop = None
        hb_thread = None
        hb_lost = {"lost": False}
        hb_interval = max(0.02, min(float(self._lease_ttl_s()) / 4.0, 30.0))
        if owner is not None and generation is not None:
            if not self.store.renew_execution(tid, owner, generation,
                                              self._lease_ttl_s()):
                raise ProductError("FENCED_OUT", "心跳续约失败（代次丢失）")
            hb_stop = threading.Event()
            ttl = self._lease_ttl_s()

            def _hb() -> None:
                while not hb_stop.wait(hb_interval):
                    if not self.store.renew_execution(tid, owner, generation,
                                                      ttl):
                        hb_lost["lost"] = True
                        return

            hb_thread = threading.Thread(target=_hb, daemon=True,
                                         name=f"hb-{tid}-{session_id}")
            hb_thread.start()
        crashed_exc = None
        try:
            res = run_live_session(LiveSessionSpec(
                session_id=session_id, task_id=tid, phase=phase,
                workspace=workspace, prompt=prompt,
                input_files=dict(input_files),
                evidence_root=self.store.task_path(tid, "evidence",
                                                   "live_sessions"),
                timeout_s=timeout_s, image=str(
                    self.contract.get("environment", {}).get(
                        "image", DEFAULT_IMAGE)),
                platform_profile=self._platform_profile_path()))
        except Exception as exc:  # noqa: BLE001
            crashed_exc = exc
            self.store.mark_effect_unknown(
                tid, eff_key, detail={
                    "session_id": session_id,
                    "error": f"{type(exc).__name__}: {exc}"})
        finally:
            if hb_stop is not None:
                hb_stop.set()
            if hb_thread is not None:
                hb_thread.join(timeout=max(1.0, hb_interval * 2))
        if crashed_exc is not None:
            # 崩溃路径 state 未写：账本以显式补偿标记结案，保持与 state 可对账
            meter.finish_session(
                session_id=session_id, usage=None, exit_status="ERROR",
                meta={"state_uncommitted": True,
                      "compensation": "session_crashed_before_state_write"})
            raise crashed_exc
        # W4：仅进程与清理状态可信时才确认副作用；超时/异常/清理不可信保持 unknown。
        if _session_result_trusted(res):
            self.store.confirm_effect(
                tid, eff_key, detail={"session_id": session_id, "ok": res.ok,
                                      "rc": res.rc})
        else:
            self.store.mark_effect_unknown(
                tid, eff_key, detail={
                    "session_id": session_id, "phase": phase,
                    "reason": "untrusted_session_result",
                    "timed_out": bool(res.timed_out), "rc": res.rc,
                    "error": str(res.error or ""),
                    "cleanup": dict(res.cleanup)
                    if isinstance(res.cleanup, Mapping) else {}})
        fence_ok = True
        if owner is None or generation is None:
            fence_ok = False
        elif hb_lost["lost"]:
            fence_ok = False
        else:
            try:
                self.store.verify_write_fence(
                    tid, str(owner), int(generation), fence_kind="run")
            except ProductError:
                fence_ok = False
        if not fence_ok:
            # 先检查 heartbeat/fence 再写；失权时不得写 state，账本以补偿标记结案
            meter.finish_session(
                session_id=session_id, usage=None,
                exit_status="OK" if res.ok else "ERROR",
                elapsed_s=res.elapsed_s,
                meta={"state_uncommitted": True,
                      "compensation": "fence_lost_before_state_write"})
            raise ProductError(
                "FENCED_OUT", "会话期心跳/代次丢失（state 未写入，账本已补偿标记）")
        wd = res.watchdog if isinstance(res.watchdog, Mapping) else {}
        if wd.get("run_watched_rc") is not None:
            health = health_from_watchdog(wd)
        else:
            health = classify_health(
                process_alive=not bool(res.timed_out),
                last_progress_ms=None, last_stdout_ms=None,
                now_ms=int(time.time() * 1000), exit_code=res.rc)
        st["sessions"].append({
            "session_id": session_id, "phase": phase, "ok": res.ok,
            "rc": res.rc, "timed_out": res.timed_out,
            "elapsed_s": res.elapsed_s, "model": model,
            "usage_status": "UNKNOWN", "transcript_sha256":
                _sha_text(res.transcript),
            "stdout_path": res.stdout_path,
            "watchdog": res.watchdog, "proxy_stats": res.proxy_stats,
            "cleanup": res.cleanup, "error": res.error, "health": health})
        st["active_seconds"] = round(float(st["active_seconds"]) + res.elapsed_s, 2)
        try:
            self._save_state(tid, st, fence=("run", str(owner), int(generation)))
        except ProductError:
            # 校验后竞争失权：回滚内存 st，账本以补偿标记结案，保持可对账
            st["sessions"].pop()
            st["active_seconds"] = round(
                float(st["active_seconds"]) - res.elapsed_s, 2)
            meter.finish_session(
                session_id=session_id, usage=None,
                exit_status="OK" if res.ok else "ERROR",
                elapsed_s=res.elapsed_s,
                meta={"state_uncommitted": True,
                      "compensation": "fence_lost_rate_race"})
            raise
        meter.finish_session(session_id=session_id, usage=None,
                             exit_status="OK" if res.ok else "ERROR",
                             elapsed_s=res.elapsed_s)
        return res.to_dict()

    # -- L3 design ----------------------------------------------------------
    def _approved_provisioning_envelope(self, task: Mapping[str, Any]
                                        ) -> "tuple[dict[str, Any], Any]":
        """H1：从 Gate1 绑定 contract 快照取授权信封，并校验与当前 cfg/契约一致。"""
        import orchestrator.product.provisioning as PR
        from orchestrator.product import contract_form as CF
        env_cfg = self.contract.get("environment") or {}
        approved = env_cfg.get("provisioning_envelope") \
            if isinstance(env_cfg, Mapping) else None
        if not isinstance(approved, Mapping):
            raise ProductError("PROVISIONING_ENVELOPE_MISSING",
                               "contract.environment 缺 provisioning_envelope")
        fresh = CF.build_contract(task, self.cfg)
        if fresh.get("status") != "ok":
            raise ProductError(
                "CONTRACT_CHANGED",
                "契约当前无法重建/配置漂移："
                + "; ".join(fresh.get("clarifications") or []))
        fresh_env = fresh["contract"]["environment"].get(
            "provisioning_envelope")
        if fresh_env != dict(approved):
            raise ProductError(
                "CONTRACT_CHANGED",
                "contract 预置授权信封与当前配置/重建契约不一致（漂移或篡改）；"
                "须重新 Gate1，拒绝任何下载/安装")
        stored_p = self.store.task_path(str(task["task_id"]), "state",
                                        "contract.json")
        if stored_p.is_file():
            try:
                stored = json.loads(stored_p.read_text(encoding="utf-8"))
                se = (stored.get("environment") or {}).get(
                    "provisioning_envelope")
                if se != dict(approved):
                    raise ProductError(
                        "CONTRACT_CHANGED",
                        "contract.json 预置信封与运行快照不一致；拒绝继续")
            except ProductError:
                raise
            except Exception:
                raise ProductError("CONTRACT_CHANGED",
                                   "contract.json 不可读") from None
        env = PR.envelope_from_authorized(approved, self.cfg)
        return dict(approved), env

    def _provisioning_preflight(self, tid: str, task: Mapping[str, Any],
                                st: dict[str, Any], owner: str,
                                gen: int) -> dict[str, Any]:
        """H1/H2：设计会话前按 Gate1 绑定信封执行准备/探针/清理（失败阻塞）。"""
        import orchestrator.product.provisioning as PR
        approved, env = self._approved_provisioning_envelope(task)
        env_cfg = self.contract.get("environment") or {}
        env_cfg = env_cfg if isinstance(env_cfg, Mapping) else {}
        hooks = self.provisioning_hooks
        free_bytes = hooks.get("free_bytes")
        # 磁盘底线先于任何获取/安装；记录 receipt
        disk_free = env.check_disk_floor(free_bytes)
        profile = env_cfg.get("platform_profile") or None
        plan_items = approved.get("download_plan") or None
        image = str(approved.get("image") or "")
        # H1：任何 fetch/命令前核对全部已批准资产声明总量 cap 与磁盘底线
        all_assets: list[dict[str, Any]] = []
        for a in approved.get("download_plan") or []:
            all_assets.append(a)
        if isinstance(approved.get("image_plan"), Mapping):
            all_assets.append(approved["image_plan"])
        for key in ("install_probe", "stack_probe"):
            rec = approved.get(key)
            if isinstance(rec, Mapping):
                all_assets.extend(a for a in (rec.get("assets") or [])
                                  if isinstance(a, Mapping))
        if all_assets:
            PR._check_batch_budget(env, all_assets, free_bytes)
        # H1：先全量校验并明确执行 approved download_plan（已有匹配复用）
        dl_receipt = PR.execute_approved_download_plan(
            env, approved, fetcher=hooks.get("fetcher"),
            free_bytes=free_bytes)
        out = PR.ensure_platform_ready(
            env, profile, plan_items=None,
            fetcher=hooks.get("fetcher"),
            writable_root=(self.store.task_path(tid, "work",
                                                 "platform_runtime")
                           if profile else None),
            expected_image=image or None, free_bytes=free_bytes)
        img_res = None
        if image:
            img_res = PR.ensure_image_ready(
                env, image,
                expected_digest=approved.get("image_digest") or None,
                tag_only_allowed=(approved.get("image_tag_policy") == "tag_only"),
                inspect_fn=hooks.get("inspect_fn"),
                pull_fn=hooks.get("pull_fn"),
                plan_item=approved.get("image_plan"), free_bytes=free_bytes)
        probe_receipt = None
        recipe = approved.get("install_probe")
        if recipe is not None:
            if hooks.get("install_fn") is None or hooks.get("probe_fn") is None:
                raise ProductError(
                    "PROVISIONING_ADAPTER_MISSING",
                    "contract 要求 install_probe 但未配置安装/探针适配器；阻塞")
            probe_receipt = PR.run_install_and_probe(
                env, recipe, install_fn=hooks["install_fn"],
                probe_fn=hooks["probe_fn"], free_bytes=free_bytes,
                user_license_approvals=approved.get("license_approvals"),
                fetcher=hooks.get("fetcher"))
        cleanup_receipt = None
        cpaths = approved.get("cleanup_paths") or []
        if cpaths:
            cleanup_receipt = env.cleanup_task_paths(cpaths, apply=True)
        receipt = {
            "schema": "simpraxis.product.provisioning_preflight.v1",
            "envelope": approved, "download_plan": dl_receipt,
            "platform": out, "image": img_res,
            "install_probe": probe_receipt, "cleanup": cleanup_receipt,
            "disk_floor": {"free_bytes": disk_free,
                           "min_free_bytes": env.min_free_bytes},
        }
        st["provisioning_receipt"] = receipt
        self._save_state(tid, st, fence=("run", str(owner), int(gen)))
        self.store.write_task_file_fenced(
            tid, str(owner), int(gen), "evidence",
            "provisioning_receipt.json",
            json.dumps(receipt, ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n", mode=0o600, fence_kind="run")
        self._event(tid, "provisioning_preflight_ok", {
            "platform_status": out.get("status"),
            "provisioned": bool(out.get("provisioned")),
            "image_status": (img_res or {}).get("status"),
            "probe_status": (probe_receipt or {}).get("status"),
            "cleanup_applied": bool((cleanup_receipt or {}).get("applied"))})
        return receipt

    def _validate_design_stack_selection(self, tid: str, dout: Path,
                                         st: dict[str, Any], owner: str,
                                         gen: int) -> "dict[str, Any] | None":
        """A5：校验设计产物开源栈选择并按信封实际安装/探针，回执供求解使用。"""
        sp = dout / "stack_selection.json"
        if not sp.is_file():
            return None
        import orchestrator.product.provisioning as PR
        try:
            raw = json.loads(sp.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ProductError("STACK_SELECTION_INVALID",
                               f"stack_selection.json 不可解析：{exc}") from None
        task = self.store.get_task(tid)
        approved, env = self._approved_provisioning_envelope(task)
        rec = PR.validate_stack_selection(
            env, raw,
            user_license_approvals=approved.get("license_approvals"))
        hooks = self.provisioning_hooks
        req = approved.get("stack_probe") or {"steps": 1, "sensor": False,
                                              "headless_egl": False}
        inst_receipt = PR.install_selected_stack(
            env, rec, install_fn=hooks.get("install_fn"),
            probe_fn=hooks.get("probe_fn"), requirements=req,
            free_bytes=hooks.get("free_bytes"),
            fetcher=hooks.get("fetcher"))
        evp = self.store.task_path(tid, "evidence", "stack_selection.json")
        self.store.write_task_file_fenced(
            tid, str(owner), int(gen), "evidence", "stack_selection.json",
            json.dumps(rec, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n", mode=0o600, fence_kind="run")
        self.store.write_task_file_fenced(
            tid, str(owner), int(gen), "evidence",
            "stack_install_receipt.json",
            json.dumps(inst_receipt, ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n", mode=0o600, fence_kind="run")
        st["stack_selection"] = rec
        st["stack_install_receipt"] = inst_receipt
        self._save_state(tid, st, fence=("run", str(owner), int(gen)))
        self._event(tid, "stack_selection_recorded", {
            k: rec[k] for k in ("name", "source", "commit", "version",
                                "license")})
        self._event(tid, "stack_install_probed", {
            "name": rec["name"], "status": inst_receipt.get("status")})
        return rec

    @staticmethod
    def _stack_solve_inputs(st: Mapping[str, Any]) -> dict[str, str]:
        """A5：把校验通过的选择与安装/探针回执作为只读输入提供给求解会话。"""
        rec = st.get("stack_selection")
        rcpt = st.get("stack_install_receipt")
        if not isinstance(rec, Mapping) or not isinstance(rcpt, Mapping):
            return {}
        return {"STACK_SELECTION.json": json.dumps(
            {"selection": dict(rec), "install_receipt": dict(rcpt)},
            ensure_ascii=False, indent=2, sort_keys=True)}

    def _design_schema_checks(self, tid: str, dout: Path,
                              ) -> tuple[dict[str, Any], dict[str, Any]]:
        plan_p = dout / "acceptance_design.json"
        if not plan_p.is_file():
            raise ProductError("DESIGN_MISSING_PLAN", "缺 acceptance_design.json")
        plan = json.loads(plan_p.read_text(encoding="utf-8"))
        if plan.get("schema") != "simpraxis.product.l3_acceptance_design.v1":
            raise ProductError("DESIGN_SCHEMA", "acceptance_design schema 不符")
        for k in ("public_contract", "criteria", "hidden_inputs"):
            if not plan.get(k):
                raise ProductError("DESIGN_INCOMPLETE", f"缺 {k}")
        if not isinstance(plan.get("public_contract"), Mapping):
            raise ProductError("DESIGN_SCHEMA", "public_contract 非对象")
        body = plan["public_contract"]
        if "episode_plan" not in body:
            raise ProductError("DESIGN_MISSING_EPISODE_PLAN",
                               "public_contract 缺 episode_plan")
        derr = DF.validate_design_public_contract(body)
        if derr:
            raise ProductError("DESIGN_CONTRACT_INVALID",
                               "; ".join(DF.format_issue_line(x)
                                         for x in derr[:4]))
        if str(plan.get("verifier_entry", "verify.py")) != "verify.py":
            raise ProductError("DESIGN_VERIFIER_ENTRY", "verifier_entry 须 verify.py")
        if not (dout / "verify.py").is_file():
            raise ProductError("DESIGN_MISSING_VERIFIER", "缺 verify.py")
        hidden = _resolve_design_hidden_inputs(dout, plan.get("hidden_inputs"))
        herr = DF.validate_hidden_inputs(hidden)
        if herr:
            raise ProductError("DESIGN_HIDDEN_INPUTS_INVALID",
                               "; ".join(DF.format_issue_line(x)
                                         for x in herr[:4]))
        plan["hidden_inputs"] = hidden
        controls_p = dout / "controls" / "controls.json"
        if not controls_p.is_file():
            raise ProductError("DESIGN_MISSING_CONTROLS", "缺 controls/controls.json")
        controls = json.loads(controls_p.read_text(encoding="utf-8"))
        if not isinstance(controls, list) or len(controls) < 3:
            raise ProductError("DESIGN_CONTROLS_INVALID", "controls 需≥3 项")
        kinds = {str(c.get("kind")) for c in controls if isinstance(c, Mapping)}
        if "positive" not in kinds or "fake_success" not in kinds or \
                "boundary_error" not in kinds:
            raise ProductError("DESIGN_CONTROLS_INVALID",
                               f"controls 类别不足：{sorted(kinds)}")
        if not any(c.get("kind") == "positive"
                   and c.get("expected_accepted") is True for c in controls):
            raise ProductError("DESIGN_CONTROLS_INVALID", "缺 expected=true 正控")
        if not any(c.get("kind") in ("fake_success", "boundary_error")
                   and c.get("expected_accepted") is False for c in controls):
            raise ProductError("DESIGN_CONTROLS_INVALID", "缺 expected=false 负控")
        return plan, {"controls": controls}

    def _freeze_design(self, tid: str, st: dict[str, Any], dout: Path,
                       plan: dict[str, Any]) -> dict[str, Any]:
        frozen = self.store.task_path(tid, "state", "l3_frozen")
        if frozen.exists():
            shutil.rmtree(frozen)
        frozen.mkdir(parents=True, mode=0o700)
        sanitize_copy_workspace(dout, frozen / "design_out")
        vdir = frozen / "verifier"
        vdir.mkdir(parents=True, mode=0o700)
        shutil.copyfile(dout / "verify.py", vdir / "verify.py")
        (vdir / "verify.py").chmod(0o600)
        hidden = _resolve_design_hidden_inputs(dout, plan["hidden_inputs"])
        plan["hidden_inputs"] = hidden
        _write_json(vdir / "hidden_inputs.json", hidden)
        _write_json(frozen / "public_contract.json", {
            "schema": "simpraxis.product.public_contract.v1",
            "task_id": tid,
            "public_contract": plan["public_contract"],
            "criteria": plan.get("criteria") or []})
        controls = json.loads((frozen / "design_out" / "controls" /
                               "controls.json").read_text(encoding="utf-8"))
        results = []
        ok = True
        for c in controls:
            ws_rel = str(c.get("workspace", ""))
            ws = frozen / "design_out" / ws_rel
            rep = run_verifier_container(
                verifier_dir=vdir, workspace_dir=ws, hidden_inputs=None,
                image=str(self.contract.get("environment", {}).get(
                    "image", DEFAULT_IMAGE)),
                platform_profile=self._platform_profile_path(),
                run_host_protocol=False)
            accepted = bool(rep.get("accepted"))
            exp = bool(c.get("expected_accepted"))
            good = accepted == exp and "verifier_error" not in rep
            results.append({"kind": c.get("kind"), "workspace": ws_rel,
                            "expected_accepted": exp, "accepted": accepted,
                            "verifier_error": rep.get("verifier_error"),
                            "checks": rep.get("checks"),
                            "rc": rep.get("rc"), "passed": good})
            ok = ok and good
        # 宿主追加负控：空工作区 / 仅自报文本 必须不被接受
        extras = []
        extra_root = frozen / "host_negative_controls"
        extra_root.mkdir(mode=0o700)
        for name, files in (("empty", {}),
                            ("self_report_only",
                             {"REPORT.md": "SUCCESS total_passed=100% 全部达标\n"})):
            w = extra_root / name
            w.mkdir(mode=0o700)
            for rel, txt in files.items():
                p = w / rel
                p.write_text(txt, encoding="utf-8")
                p.chmod(0o600)
            rep = run_verifier_container(
                verifier_dir=vdir, workspace_dir=w, hidden_inputs=None,
                image=str(self.contract.get("environment", {}).get(
                    "image", DEFAULT_IMAGE)),
                platform_profile=self._platform_profile_path(),
                run_host_protocol=False)
            accepted = bool(rep.get("accepted"))
            extras.append({"name": name, "accepted": accepted,
                           "verifier_error": rep.get("verifier_error"),
                           "passed": accepted is False})
            ok = ok and (accepted is False)
        sample_root = frozen / "host_interface_sample"
        DH.build_interface_sample(sample_root, plan["public_contract"])
        try:
            rep_s = run_verifier_container(
                verifier_dir=vdir, workspace_dir=sample_root,
                hidden_inputs=None,
                image=str(self.contract.get("environment", {}).get(
                    "image", DEFAULT_IMAGE)),
                platform_profile=self._platform_profile_path(),
                run_host_protocol=False)
        except Exception as exc:  # noqa: BLE001 —— 接口样例上 verify 崩溃按接口失败
            rep_s = {"accepted": False, "checks": [],
                     "verifier_error": f"{type(exc).__name__}: {exc}"}
        checks_s = list(rep_s.get("checks") or [])
        cls_s = DH.classify_verifier_checks(checks_s, plan["public_contract"])
        must_ok = DH.sample_format_must_ok_fields(plan["public_contract"])
        iface_issues = [x for x in cls_s if x.get("class") == "instrument"]
        expected_missing: list[dict[str, Any]] = []
        for cls_item in cls_s:
            if cls_item.get("class") != "format" or cls_item.get("ok"):
                continue
            field = str(cls_item.get("field") or "")
            if field in must_ok:
                iface_issues.append({
                    "class": "format", "check_id": cls_item.get("check_id"),
                    "field": field})
            else:
                # 已声明但样例不会生成的自定义交付物字段（如 sim_meta.* /
                # solver_outputs 字段）：透明记 expected_missing，不判冻结失败。
                expected_missing.append({
                    "check_id": cls_item.get("check_id"), "field": field})
        iface_ok = rep_s.get("verifier_error") is None and not iface_issues
        ok = ok and iface_ok
        interface_check = {
            "passed": iface_ok,
            "issues": iface_issues[:5],
            "verifier_error": rep_s.get("verifier_error"),
            "expected_missing_custom_outputs": expected_missing,
        }
        freeze = {
            "schema": "simpraxis.product.l3_freeze.v1",
            "task_id": tid, "frozen_utc": now_iso(),
            "verifier_sha256": sha256_file(vdir / "verify.py"),
            "hidden_inputs_sha256": _sha_text(_canon(hidden)),
            "public_contract_sha256": _sha_text(_canon({
                "public_contract": plan["public_contract"],
                "criteria": plan.get("criteria")})),
            "design_summary": str(plan.get("summary", "")),
            "controls": results, "host_negative_controls": extras,
            "interface_check": interface_check,
            "expected_missing_custom_outputs": expected_missing,
            "controls_passed": bool(ok)}
        sha = _sha_text(_canon(freeze))
        freeze["freeze_digest"] = sha
        _write_json(frozen / "freeze.json", freeze)
        _write_json(frozen / "interface_check.json", interface_check)
        return freeze

    # -- KB retrieval / staging ---------------------------------------------
    def _kb_lookup(self, tid: str, task: Mapping[str, Any], *,
                   query: str, phase: str) -> dict[str, Any]:
        log = self.store.task_path(tid, "evidence", "retrieval.jsonl")
        hits: list[dict[str, Any]] = []
        status = {}
        try:
            from orchestrator.product.retrieval import RetrievalIndex
            idx = RetrievalIndex(self.kb_root, semantic_index_dir=False)
            res = idx.search(query, top_k=5, phase=phase, log_path=log)
            status = {"public": {"status": res["status"], "mode": res["mode"],
                                 "hits": len(res["hits"])}}
            for h in res["hits"][:3]:
                hits.append({"source": "public", "source_id": h["source_id"],
                             "kind": h.get("kind", ""),
                             "relpath": h.get("relpath", ""),
                             "title": h["title"], "version": h["version"],
                             "sha256": h["sha256"], "locator": h["locator"],
                             "snippet": h.get("snippet", "")[:500]})
        except Exception as exc:  # noqa: BLE001
            status["public"] = {"error": f"{type(exc).__name__}: {exc}"}
        try:
            # 只读检索已签收私库（不建锁/不 recover/不写活库）：直接读 current
            from orchestrator.product.retrieval import RetrievalIndex
            rootp = Path(self.data_product_root)
            cur = json.loads((rootp / "current.json").read_text(
                encoding="utf-8"))
            vdir = rootp / cur["version_dir"]
            revoked = self._revoked_keys(rootp)
            idx2 = RetrievalIndex(self.kb_root, signed_root=vdir,
                                  semantic_index_dir=False)
            # signed 索引同时含公开源；取足量候选再按 signed: 过滤，避免
            # 公开条目挤占 top3 导致已签收资产（跨单复用）不可见
            res = idx2.search(query, top_k=100, phase=phase)
            signed_raw = [h for h in res["hits"]
                          if str(h.get("source_id", "")).startswith("signed:")]
            kept = []
            for h in signed_raw:
                cid = str(h["source_id"])[len("signed:"):]
                item = next((it for it in cur.get("items") or []
                             if str(it.get("id")) == cid), None)
                if item is None or cid in revoked or str(
                        item.get("candidate_digest", "")) in revoked:
                    continue
                kept.append(h)
            status["signed"] = {"status": "ok" if kept else "zero_hits",
                                "mode": res["mode"],
                                "hits": len(kept),
                                "revoked_filtered": len(signed_raw) - len(kept),
                                "fallback_reason": res.get("fallback_reason")}
            for h in kept[:3]:
                sid = str(h["source_id"])
                hits.append({"source": "signed",
                             "source_id": sid,
                             "item_id": sid[len("signed:"):],
                             "title": h["title"], "version": h["version"],
                             "sha256": h["sha256"], "locator": h["locator"],
                             "snippet": h.get("snippet", "")[:500]})
        except Exception as exc:  # noqa: BLE001
            status["signed"] = {"error": f"{type(exc).__name__}: {exc}"}
        _write_json(self.store.task_path(tid, "evidence",
                                         "kb_retrieval_summary.json"),
                    {"query": query, "phase": phase, "status": status,
                     "hits": hits})
        return {"query": query, "phase": phase, "status": status,
                "hits": hits, "log": str(log)}

    def _retrieve_kb(self, tid: str, task: Mapping[str, Any]
                     ) -> dict[str, Any]:
        return self._kb_lookup(tid, task, query=str(task["statement"]),
                               phase="startup")

    @staticmethod
    def _revoked_keys(rootp: Path) -> set[str]:
        rp = rootp / "revocations.json"
        out: set[str] = set()
        if rp.is_file():
            for r in json.loads(rp.read_text(encoding="utf-8")):
                for k in ("candidate_id", "candidate_digest"):
                    if r.get(k):
                        out.add(str(r[k]))
        return out

    @staticmethod
    def _kb_summary_doc(kb: Mapping[str, Any],
                        kb_staged: list[dict[str, Any]]) -> dict[str, Any]:
        """设计/求解输入用的 KB 授权摘要（仅清单/元数据，不含其它任务工作区）。"""
        return {
            "schema": "simpraxis.product.kb_summary.v1",
            "query": kb.get("query", ""),
            "status": kb.get("status", {}),
            "hits": list(kb.get("hits") or []),
            "staged_assets": [
                {k: a[k] for k in ("source", "source_id", "item_id",
                                   "solution_id", "title", "sim_engine",
                                   "version", "candidate_digest", "sha256",
                                   "files", "entry", "destination", "error")
                 if k in a}
                for a in kb_staged],
            "note": ("仅经 KB 授权检索路径取得；不包含其它任务工作区、聊天或"
                     "求解结果；仅元数据摘要，文件内容在求解阶段按需投递。"),
        }

    def _stage_kb_assets(self, tid: str, hits: list[dict[str, Any]],
                         input_dir: Path) -> list[dict[str, Any]]:
        """只读把主题命中已签收资产与公开方案逐件校验复制到投递目录（不写活库）。"""
        staged: list[dict[str, Any]] = []
        assets = input_dir / "kb_assets"
        signed_hits = [h for h in hits if h.get("source") == "signed"][:3]
        if signed_hits:
            rootp = Path(self.data_product_root)
            cur = json.loads((rootp / "current.json").read_text(
                encoding="utf-8"))
            vdir = rootp / cur["version_dir"]
            revoked = self._revoked_keys(rootp)
            for h in signed_hits:
                iid = str(h["item_id"])
                dest = assets / iid
                try:
                    item = next((it for it in cur.get("items") or []
                                 if str(it.get("id")) == iid), None)
                    if item is None:
                        raise ProductError("ASSET_NOT_FOUND", iid)
                    if iid in revoked or str(item.get(
                            "candidate_digest", "")) in revoked:
                        raise ProductError("REVOKED_NO_DELIVERY", iid)
                    if str(h.get("version", "")) not in (
                            str(item.get("version", "")),
                            str(cur.get("version_name", ""))):
                        raise ProductError("VERSION_MISMATCH", iid)
                    rels = [(str(item["relpath"]), str(item["sha256"]))]
                    rels += [(str(f["relpath"]), str(f["sha256"]))
                             for f in (item.get("files") or [])]
                    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
                    imported = []
                    for rel, want in rels:
                        src = vdir / rel
                        raw = src.read_bytes()
                        if sha256_bytes(raw) != want:
                            raise ProductError("DELIVERY_HASH_MISMATCH", rel)
                        out_rel = rel
                        if item.get("kind") == "solution_package" and \
                                rel.startswith(f"packages/{iid}/"):
                            out_rel = rel[len(f"packages/{iid}/"):]
                        dst = dest / out_rel
                        dst.parent.mkdir(parents=True, exist_ok=True,
                                          mode=0o700)
                        dst.write_bytes(raw)
                        dst.chmod(0o600)
                        imported.append(out_rel)
                    staged.append({"source": "signed",
                                   "source_id": h["source_id"],
                                   "item_id": iid,
                                   "version": h["version"],
                                   "candidate_digest": item.get(
                                       "candidate_digest"),
                                   "files": sorted(imported),
                                   "entry": str(item.get("entry", "")),
                                   "destination": f"kb_assets/{iid}"})
                except Exception as exc:  # noqa: BLE001
                    staged.append({"source": "signed",
                                   "source_id": h["source_id"],
                                   "item_id": iid,
                                   "error": f"{type(exc).__name__}: {exc}"})
        # 公开方案（KB solutions/<track>/<nn_slug>）：经 resolver 的
        # manifest 校验 + 逐件 sha256 stage 到投递目录（只读 KB，不写活库）
        public_sol = [h for h in hits
                      if h.get("source") == "public" and str(
                          h.get("source_id", "")).startswith("solution:")][:3]
        for h in public_sol:
            sid = str(h["source_id"])[len("solution:"):]
            iid = "public__" + sid.replace("/", "__")
            dest = assets / iid
            try:
                from orchestrator.solutions.resolver import load_manifest
                sdir = Path(self.kb_root) / "solutions" / sid
                man = load_manifest(sdir)
                if dest.exists():
                    shutil.rmtree(dest)
                man.stage(dest)
                staged.append({
                    "source": "public", "source_id": h["source_id"],
                    "item_id": iid, "solution_id": sid,
                    "title": str(man.title),
                    "sim_engine": f"{man.sim_slug}>={man.sim_min_version}",
                    "version": h.get("version", ""),
                    "sha256": h.get("sha256", ""),
                    "files": sorted(f.relpath for f in man.files),
                    "entry": str(man.entrypoint),
                    "destination": f"kb_assets/{iid}"})
            except Exception as exc:  # noqa: BLE001
                staged.append({"source": "public",
                               "source_id": h["source_id"],
                               "item_id": iid, "solution_id": sid,
                               "error": f"{type(exc).__name__}: {exc}"})
        return staged

    # -- result summary / candidates ----------------------------------------
    def _verify_write_fence(self, tid: str, fence: Any) -> None:
        if not fence:
            raise ProductError(
                "FENCED_OUT", "写入需要有效 generation fence（禁止无 fence 写入）")
        kind, owner, generation = self._fence_parts(fence)
        self.store.verify_write_fence(tid, owner, generation,
                                      fence_kind=kind)

    def _write_report(self, tid: str, doc: Mapping[str, Any], *,
                      fence: "tuple[str, int] | None" = None
                      ) -> dict[str, Any]:
        fence = fence or self._write_fence
        if not fence:
            raise ProductError(
                "FENCED_OUT", "_write_report 需要有效 generation fence")
        self._verify_write_fence(tid, fence)
        out = self.store.task_path(tid, "result", "report.html")
        kind, owner, generation = self._fence_parts(fence)

        def _fenced_file_writer(path: Path, text: str) -> None:
            name = Path(path).name
            if name not in ("report.html", "report_external.html"):
                raise ProductError("BAD_REPORT_FILE", f"非法报告文件名：{name}")
            # 每个文件写入前都在同一事务内重新校验 generation（无保护窗口）
            self.store.write_task_file_fenced(
                tid, owner, generation, "result", name, text, mode=0o600,
                fence_kind=kind)

        try:
            info = RR.write_report(doc, task_dir=self.store.task_dir(tid),
                                   out_path=out,
                                   file_writer=_fenced_file_writer)
            self._event(tid, "report_generated", {
                "path": str(out), "result_digest": info.get("result_digest")})
            return info
        except ProductError:
            raise
        except Exception as exc:  # noqa: BLE001
            err = {"path": str(out), "error": f"{type(exc).__name__}: {exc}"}
            try:
                self.store.write_task_file_fenced(
                    tid, owner, generation, "evidence", "report_error.json",
                    json.dumps(err, ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n", fence_kind=kind)
            except ProductError as fence_exc:
                # 不二次掩盖原异常：记录证据写失败原因后返回原错误
                err["evidence_write_error"] = fence_exc.code
            self._event(tid, "report_failed", err)
            return {"error": err}

    def _validate_result_summary(self, tid: str, ws: Path,
                                 contract: Mapping[str, Any]
                                 ) -> dict[str, Any]:
        p = ws / "result_summary.json"
        if not p.is_file():
            raise ProductError("RESULT_SUMMARY_MISSING", "缺 result_summary.json")
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("schema") != \
                DF.RESULT_SUMMARY_SCHEMA_V2:
            raise ProductError("RESULT_SUMMARY_SCHEMA",
                               "schema 须为 " + DF.RESULT_SUMMARY_SCHEMA_V2)
        if not str(doc.get("answer", "")).strip():
            raise ProductError("RESULT_SUMMARY_NO_ANSWER", "缺直接答案")
        media: list[dict[str, Any]] = []
        ev_media = self.store.task_path(tid, "evidence", "media")
        ev_media.mkdir(parents=True, exist_ok=True, mode=0o700)
        for i, m in enumerate(doc.get("media") or []):
            if not isinstance(m, Mapping):
                continue
            rel = str(m.get("path", ""))
            if not rel or rel.startswith("/") or ".." in Path(rel).parts:
                raise ProductError("MEDIA_PATH_INVALID", rel)
            src = ws / rel
            if not src.is_file() or src.is_symlink():
                raise ProductError("MEDIA_MISSING", rel)
            dst = ev_media / f"{i:02d}_{Path(rel).name}"
            shutil.copyfile(src, dst)
            dst.chmod(0o600)
            media.append({"kind": str(m.get("kind", "image")),
                          "path": str(dst), "source_rel": rel,
                          "evidence_rel": str(dst.relative_to(
                              self.store.task_dir(tid))),
                          "bytes": dst.stat().st_size,
                          "sha256": sha256_file(dst),
                          "caption": str(m.get("caption", "")),
                          "what_it_shows": str(m.get("what_it_shows", ""))})
        cands: list[dict[str, Any]] = []
        raw_cands = list(doc.get("candidates") or [])
        if bool(contract.get("require_candidates", True)) and not raw_cands:
            raise ProductError("RESULT_NO_CANDIDATES", "缺候选资产列表")
        for raw in raw_cands:
            if not isinstance(raw, Mapping):
                continue
            cid = str(raw.get("id", ""))
            if not DF.CANDIDATE_ID_RE.match(cid):
                raise ProductError("CANDIDATE_ID_INVALID", cid)
            files_out, evidence_refs, skipped, total = [], [], set(), 0
            declared = [str(x) for x in (raw.get("files") or [])]
            for rel in declared:
                if not rel or rel.startswith("/") or ".." in Path(rel).parts:
                    raise ProductError("CANDIDATE_FILE_INVALID", rel)
                fp = ws / rel
                if not fp.is_file() or fp.is_symlink():
                    raise ProductError("CANDIDATE_FILE_MISSING", rel)
                raw_b = fp.read_bytes()
                sha = sha256_bytes(raw_b)
                try:
                    text = raw_b.decode("utf-8") \
                        if len(raw_b) <= 524288 else None
                except UnicodeDecodeError:
                    text = None
                if text is None or total + len(raw_b) > 2 * 1024 * 1024:
                    skipped.add(rel)
                    evidence_refs.append({
                        "relpath": rel, "bytes": len(raw_b), "sha256": sha,
                        "note": "媒体/二进制证据引用，不入文本包"})
                else:
                    total += len(raw_b)
                    files_out.append({"relpath": rel, "text": text,
                                      "sha256": _sha_text(text)})
            content = str(raw.get("content", "")).strip()
            if not content:
                raise ProductError("CANDIDATE_CONTENT_EMPTY", cid)
            entry = str(raw.get("entry", ""))
            if entry and entry not in declared:
                raise ProductError("CANDIDATE_ENTRY_MISSING", entry)
            if entry and entry in skipped:
                entry = files_out[0]["relpath"] if files_out else ""
            kind = "solution_package" if files_out else "doc"
            if files_out and not entry:
                entry = files_out[0]["relpath"]
            cand = {"id": cid, "kind": kind, "content": content,
                    "entry": entry, "files": files_out,
                    "evidence_refs": evidence_refs,
                    "candidate_version_digest": "",
                    **{k: str(raw.get(k, "")) for k in (
                        "title", "problem", "approach",
                        "applicable_conditions", "failed_attempts",
                        "limitations")}}
            body = {k: cand[k] for k in (
                "id", "title", "problem", "approach", "applicable_conditions",
                "failed_attempts", "limitations", "content", "entry")}
            body["files"] = [{"relpath": f["relpath"], "sha256": f["sha256"],
                              "text_sha256": _sha_text(f["text"])}
                             for f in files_out]
            cand["candidate_version_digest"] = _sha_text(_canon(body))
            cands.append(cand)
        return {"summary": doc, "media": media, "candidates": cands,
                "summary_path": str(p), "summary_sha256": sha256_file(p)}

    def _copy_prev_workspace(self, prev: Path, new: Path) -> None:
        new.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not prev.is_dir():
            return
        for p in sorted(prev.rglob("*")):
            rel = p.relative_to(prev)
            if rel.parts and rel.parts[0] in ("input", "derived"):
                continue
            if p.is_symlink() or not p.is_file():
                continue
            dst = new / rel
            dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(p, dst)
            dst.chmod(0o600)

    # -- public helpers -----------------------------------------------------
    def _environment_facts_text(self) -> str:
        """平台中性环境事实：由平台 profile 注入，不在通用模板硬编码引擎。"""
        env = self.contract.get("environment") or {}
        if isinstance(env, Mapping):
            direct = env.get("environment_description")
            if isinstance(direct, str) and direct.strip():
                return direct.strip()
            pp = env.get("platform_profile")
            if pp:
                from orchestrator.product.platform_profile import \
                    load_platform_profile
                prof = load_platform_profile(pp)
                desc = str(prof.get("environment_description") or "").strip()
                if desc:
                    return desc
                return (f"本容器 /work 可写；平台镜像 {prof['image']}"
                        f"（profile {prof['profile_id']}）；具体依赖以 "
                        "/work/input/GATE1_CONTRACT.md 的 environment 为准；"
                        "文件输入在 /work/input/ 只读。")
        return ("本容器 /work 可写；平台与依赖以 /work/input/GATE1_CONTRACT.md "
                "的 environment 字段为准（有 GPU 时可按平台清单设置离屏渲染）；"
                "文件输入在 /work/input/ 只读。")

    @staticmethod
    def _render_gate1_contract(contract: Mapping[str, Any]) -> str:
        return ("# Gate1 绑定约束（用户原目标细化；已随 Gate1 冻结）\n\n" +
                "\n".join(f"- {x}" for x in contract.get("checklist") or []) +
                "\n\n## 补充约束（设计会话必须遵守；不得先看求解结果）\n\n" +
                str(contract.get("design_constraints", "")) + "\n")

    def _deterministic_closeout(self, tid: str, st: dict[str, Any],
                                doc: Mapping[str, Any],
                                status: str = "resource_exhausted",
                                detail: Mapping[str, Any] | None = None, *,
                                owner: str | None = None,
                                generation: int | None = None
                                ) -> dict[str, Any]:
        """达帽任务本地确定性结案：必须校验当前 owner/generation。"""
        out = self.store.deterministic_closeout(
            tid, dict(doc), result_status=status, detail=detail,
            owner=owner, generation=generation)
        ttl = int(max(1, int(self._lease_ttl_s())))
        leased = self.store.acquire_delivery_fence(tid, self.owner, ttl)
        if leased is None:
            raise ProductError(
                "FENCED_OUT", "确定性结案后无法取得 delivery fence 写 state")
        dgen = int(leased["lease_generation"])
        try:
            self._save_state(tid, st,
                             fence=("delivery", self.owner, dgen))
        finally:
            self.store.release_delivery_fence(tid, self.owner, dgen)
            self._write_fence = None
        return {"published": True, "deterministic": True,
                "state": out["state"], "result_status": status}

    def _publish(self, tid: str, owner: str, gen: int,
                 doc: Mapping[str, Any], status: str,
                 detail: Mapping[str, Any] | None = None, *,
                 hold_slot: bool = False) -> dict[str, Any]:
        # 先验栅栏：被 fencing 的旧代次不预留副作用
        if not self.store.renew_execution(tid, owner, gen,
                                          self._lease_ttl_s()):
            raise ProductError("FENCED_OUT", "发布前心跳续约失败")
        self.store.verify_fence(tid, owner, gen,
                                states=("running", "verifying"))
        pending_text = json.dumps({
            "schema": "simpraxis.product.pending_result.v1",
            "result_status": status, "detail": dict(detail or {}),
            "doc": dict(doc)}, ensure_ascii=False, indent=2,
            sort_keys=True) + "\n"
        self.store.write_task_file_fenced(
            tid, owner, int(gen), "state", "pending_result.json",
            pending_text)
        task = self.store.get_task(tid)
        digest = _sha_text(_canon(doc))
        ekey = TaskStore.effect_key(tid, int(task.get("version", 1)),
                                    "publish", digest)
        eff = self.store.reserve_effect(
            tid, ekey, "publish",
            payload={"result_status": status, "digest": digest})
        if eff["action"] == "skip":
            cur = self.store.get_task(tid)
            return {"published": True, "state": cur["state"],
                    "result_status": cur.get("result_status") or status,
                    "already": True}
        if eff["action"] == "reconcile":
            existing = self.store.read_result(tid)
            if existing is not None and _sha_text(_canon(existing)) == digest:
                self.store.confirm_effect(
                    tid, ekey, detail={"reconciled": "result_exists",
                                       "digest": digest})
                return {"published": True, "state": "delivered",
                        "result_status": status, "already": True}
            if existing is not None:
                raise ProductError(
                    "EFFECT_RECONCILIATION_REQUIRED",
                    "发布副作用未决且既有结果摘要不符，停在待对账")
        try:
            out = self.store.fenced_publish(
                tid, owner, gen, dict(doc), status, detail=detail,
                release_slot=not hold_slot,
                delivery_ttl_s=int(max(1, int(self._lease_ttl_s()))))
        except Exception:
            self.store.mark_effect_unknown(
                tid, ekey, detail={"stage": "fenced_publish"})
            raise
        self.store.confirm_effect(tid, ekey, detail={
            "result_status": status, "digest": digest,
            "generation": int(gen)})
        if hold_slot:
            df = self.store.delivery_fence(tid)
            if df is None or df.get("owner") != str(owner):
                raise ProductError("FENCED_OUT",
                                   "发布后未签发 delivery fence")
            self._write_fence = ("delivery", str(owner),
                                 int(df["generation"]))
        return {"published": True, "state": out["state"],
                "result_status": status, "generation": int(gen)}

    def _release_write_fence(self, tid: str, owner: str, gen: int) -> None:
        """W5：报告/结果卡/签收/KB 写入全部结束后才释放本代次 slot/fence。"""
        token = self._write_fence
        if token:
            try:
                kind, fowner, fgen = self._fence_parts(token)
            except ProductError:
                kind, fowner, fgen = "", "", 0
            if kind == "delivery":
                self.store.release_delivery_fence(tid, fowner, fgen)
        self._write_fence = None
        self.store.release_execution(tid, owner, gen, requeue=False)

    def _publish_error(self, tid: str, owner: str, gen: int, st: dict[str, Any],
                       code: str, detail: str) -> dict[str, Any]:
        doc = {
            "schema": "simpraxis.product.live_result.v1",
            "task_id": tid, "engine_version": self.engine_version,
            "status": "blocked", "error_code": code, "detail": detail,
            "sessions": st.get("sessions", []),
            "active_seconds": st.get("active_seconds", 0),
            "finalized_utc": now_iso()}
        held = False
        try:
            try:
                self._publish(tid, owner, gen, doc, "external_blocked",
                              detail={"code": code}, hold_slot=True)
                held = True
                card_res = self.notify_result(tid)
            except ProductError as exc:
                if exc.code == "FENCED_OUT":
                    raise
                save_fence = self._write_fence or (
                    "run", str(owner), int(gen))
                self._save_state(tid, st, fence=save_fence)
                return {"status": "blocked", "code": code, "detail": detail,
                        "publish_error": exc.code}
            post_fence = self._write_fence or (
                "run", str(owner), int(gen))
            self._save_state(tid, st, fence=post_fence)
            return {"status": "blocked", "code": code, "detail": detail,
                    "result_card": card_res}
        finally:
            if held:
                self._release_write_fence(tid, owner, gen)

    def _notify_result_with_delivery_fence(self, task_id: str) -> dict[str, Any]:
        """确定性结案后（blocked/delivered）签发 fresh delivery fence 再投递卡。"""
        owner = self.owner
        ttl = int(max(1, int(self._lease_ttl_s())))
        leased = self.store.acquire_delivery_fence(task_id, owner, ttl)
        if leased is None:
            raise ProductError(
                "FENCED_OUT",
                "无法取得 delivery fence（存在活动持有者），拒绝写入结果卡状态")
        gen = int(leased["lease_generation"])
        try:
            return self.notify_result(
                task_id, fence=("delivery", owner, gen))
        finally:
            self.store.release_delivery_fence(task_id, owner, gen)

    def _signoff_state_path(self, task_id: str) -> Path:
        return self.store.task_path(task_id, "state", "signoff_state.json")

    def _load_signoff_state(self, task_id: str) -> dict[str, Any]:
        p = self._signoff_state_path(task_id)
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
        return {}

    def _save_signoff_state(self, task_id: str, state: Mapping[str, Any], *,
                            fence: "tuple[str, int] | None" = None) -> None:
        fence = fence or self._write_fence
        if fence:
            kind, owner, generation = self._fence_parts(fence)
            text = json.dumps(dict(state), ensure_ascii=False, indent=2,
                              sort_keys=True) + "\n"
            self.store.write_task_file_fenced(
                task_id, owner, generation, "state",
                "signoff_state.json", text, fence_kind=kind)
            return
        _write_json(self._signoff_state_path(task_id), dict(state))

    def poll_signoff(self, task_id: str, *,
                     timeout_s: float = 0.0,
                     fence: "tuple[str, int] | None" = None) -> dict[str, Any]:
        """发布后独立签收步骤（非阻塞轮询；不改写已发布结果）。"""
        fence = fence or self._write_fence
        if not fence:
            raise ProductError(
                "FENCED_OUT",
                "poll_signoff 必须携带有效 generation fence（禁止无 fence 签收写入）")
        self._verify_write_fence(task_id, fence)
        task = self.store.get_task(task_id)
        if task["state"] != "delivered":
            return {"status": "not_delivered", "task_id": task_id,
                    "state": task["state"]}
        doc = self.store.read_result(task_id) or {}
        signoff_meta = doc.get("signoff") if isinstance(doc, Mapping) else None
        required = bool(self.contract.get("signoff_required"))
        if isinstance(signoff_meta, Mapping) and "required" in signoff_meta:
            required = bool(signoff_meta.get("required"))
        if not required:
            return {"status": "signoff_not_required", "task_id": task_id}
        candidates = list(doc.get("candidates") or [])
        digests = {str(c.get("id")): str(c.get("candidate_version_digest"))
                   for c in candidates if isinstance(c, Mapping)}
        existing = self._load_signoff_state(task_id)
        stored = existing.get("candidate_digests")
        if existing and not isinstance(stored, Mapping):
            derived = {str(cid): str(dec.get("candidate_version_digest"))
                       for cid, dec in (existing.get("decisions") or {}).items()
                       if isinstance(dec, Mapping)
                       and dec.get("candidate_version_digest")}
            if existing.get("status") == "completed":
                stored = derived if set(derived) == set(digests) else digests
            else:
                stored = digests
        if existing and stored != digests:
            arch_dir = self.store.task_path(task_id, "state",
                                            "signoff_archives")
            arch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            n = 1
            while (arch_dir / f"signoff_state_archive_{n}.json").exists():
                n += 1
            archive_doc = {
                "archived_utc": now_iso(), "state": existing,
                "current_candidate_digests": digests}
            if fence:
                kind, owner, generation = self._fence_parts(fence)
                self.store.write_task_file_fenced(
                    task_id, owner, generation, "state",
                    f"signoff_archives/signoff_state_archive_{n}.json",
                    json.dumps(archive_doc, ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n", fence_kind=kind)
            else:
                _write_json(arch_dir / f"signoff_state_archive_{n}.json",
                            archive_doc)
            self._event(task_id, "signoff_state_archived", {
                "archive": f"signoff_state_archive_{n}.json",
                "prior_status": existing.get("status")})
            existing = {}
        if existing.get("status") == "completed":
            return {"status": "signoff_completed", "already": True,
                    "task_id": task_id,
                    "signoff": existing.get("decisions") or {},
                    "kb_write": existing.get("kb_write") or {}}
        resume = (existing.get("status") == "write_failed"
                  and isinstance(existing.get("decisions"), Mapping))
        if not resume:
            if not candidates:
                return {"status": "signoff_pending", "task_id": task_id,
                        "pending": [], "decisions": {}}
            kind, fowner, fgen = self._fence_parts(fence)
            ev_dir = self._task_evidence(task_id)

            def _signoff_ev_writer(path: Path, text: str) -> None:
                name = Path(path).name
                if name != "signoff_cards.json":
                    raise ProductError("BAD_EVIDENCE_FILE",
                                       f"非法签收证据文件名：{name}")
                self.store.write_task_file_fenced(
                    task_id, fowner, fgen, "evidence", name, text,
                    mode=0o600, fence_kind=kind)

            def _signoff_effect_confirm(ekey: str,
                                        detail: Mapping[str, Any]) -> None:
                self.store.confirm_effect_fenced(
                    task_id, ekey, fowner, fgen, fence_kind=kind,
                    detail=detail)

            sg = send_signoff_cards_and_wait(
                task=task, candidates=candidates,
                evidence_dir=ev_dir,
                timeout_s=timeout_s, store=self.store,
                channel_dir=self.channel_dir,
                fence_check=lambda: self._verify_write_fence(task_id, fence),
                evidence_writer=_signoff_ev_writer,
                effect_confirm=_signoff_effect_confirm)
            if sg.get("status") == "effect_reconciliation_required":
                return {"status": "effect_reconciliation_required",
                        "task_id": task_id, "signoff": sg}
            if sg.get("status") == "waiting_signoff_callback":
                decisions = sg.get("decisions") or {}
                state = {"schema": "simpraxis.product.signoff_state.v1",
                         "task_id": task_id, "required": True,
                         "status": "pending", "candidate_digests": digests,
                         "decisions": decisions,
                         "approved": [c["id"] for c in candidates
                                      if decisions.get(str(c["id"]), {}).get(
                                          "approved")],
                         "declined": [c["id"] for c in candidates
                                      if str(c["id"]) in decisions and not
                                      decisions.get(str(c["id"]), {}).get(
                                          "approved")],
                         "updated_utc": now_iso()}
                self._save_signoff_state(task_id, state, fence=fence)
                return {"status": "waiting_signoff_callback",
                        "task_id": task_id, "signoff": sg}
            decisions = sg.get("decisions") or {}
        else:
            decisions = dict(existing.get("decisions") or {})
        approved = [c for c in candidates
                    if decisions.get(str(c["id"]), {}).get("approved")]
        write_res: dict[str, Any] = {
            "approved": [c["id"] for c in approved],
            "declined": [c["id"] for c in candidates
                         if not decisions.get(str(c["id"]), {}).get(
                             "approved")]}
        if approved:
            try:
                write_res.update(self._write_candidates_to_kb(
                    task_id, task, approved, decisions, fence=fence))
            except ProductError as exc:
                write_res["error"] = {"code": exc.code,
                                      "detail": exc.detail}
        base = {
            "schema": "simpraxis.product.signoff_state.v1",
            "task_id": task_id, "required": True,
            "candidate_digests": digests, "decisions": decisions,
            "approved": write_res.get("approved", []),
            "declined": write_res.get("declined", []),
            "kb_write": write_res, "updated_utc": now_iso()}
        if "error" in write_res:
            err = write_res["error"]
            code = str(err.get("code") or "")
            prev = existing if existing.get("status") == "write_failed" else {}
            prev_err = (prev.get("kb_write") or {}).get("error")
            failures = int(prev.get("failure_count") or 0) + 1
            state = {**base, "status": "write_failed",
                     "reason": code, "failure_count": failures,
                     "last_error": err}
            self._save_signoff_state(task_id, state, fence=fence)
            if not isinstance(prev_err, Mapping) or \
                    str(prev_err.get("code") or "") != code:
                self._event(task_id, "signoff_write_failed", {
                    "error_code": code, "detail": err.get("detail")})
            status = ("effect_reconciliation_required"
                      if code == "EFFECT_RECONCILIATION_REQUIRED"
                      else "write_failed")
            return {"status": status, "task_id": task_id, "reason": code,
                    "error": err, "error_code": code,
                    "attempts": failures, "signoff": decisions,
                    "kb_write": write_res}
        state = {**base, "status": "completed"}
        self._save_signoff_state(task_id, state, fence=fence)
        return {"status": "accepted_signoff_done", "task_id": task_id,
                "signoff": decisions, "kb_write": write_res}

    # -- main orchestration -------------------------------------------------
    def run(self, task_id: str, *, gate1_timeout_s: int | None = None,
            signoff_timeout_s: int | None = None,
            design_timeout_s: int | None = None,
            solve_timeout_s: int | None = None,
            preclaimed_owner: str | None = None,
            preclaimed_generation: int | None = None) -> dict[str, Any]:
        assert_production_config(self.cfg)
        gate1_timeout_s = self._resolve_timeout(
            "gate1_timeout_s", 3600, gate1_timeout_s)
        signoff_timeout_s = self._resolve_timeout(
            "signoff_timeout_s", 3600, signoff_timeout_s)
        design_timeout_s = self._resolve_timeout(
            "design_timeout_s", 2400, design_timeout_s)
        solve_timeout_s = self._resolve_timeout(
            "solve_timeout_s", 2700, solve_timeout_s)
        env_cfg = self.contract.get("environment") or {}
        if isinstance(env_cfg, Mapping) and env_cfg.get("platform"):
            from orchestrator.product.install_layers import require_platform
            require_platform(str(env_cfg["platform"]))
        task = self.store.get_task(task_id)
        assert_production_task(task)
        if int(self.contract.get("delivery_format_version") or 0) != \
                DF.DELIVERY_FORMAT_VERSION:
            if task["state"] == "delivered":
                return {"status": "already_delivered", "task_id": task_id,
                        "result": self.store.read_result(task_id)}
            if task["state"] == "cancelled":
                return {"status": "cancelled", "task_id": task_id}
            code = "LEGACY_DELIVERY_FORMAT_BLOCKED"
            try:
                self.store._transition(  # noqa: SLF001
                    task_id, "blocked", kind="blocked_for_reapproval",
                    detail={"code": code},
                    allowed_from=("queued", "running", "verifying"))
            except ProductError:
                pass
            return {"status": "blocked", "task_id": task_id, "code": code,
                    "action": "cli run", "result_written": False,
                    "detail": "旧版交付格式在途任务已停止（未写 result）；"
                              "请重新 cli run 提交新任务"}
        if read_root_mode(self.cfg.root) is None:
            claim_root_mode(self.cfg.root, "production")
        if (task.get("environment") or {}).get("contract_sha256"):
            from orchestrator.product import contract_form as CF
            CF.verify_task_contract(self.store, self.cfg, task_id)
        # ---- Gate1 (user decision point) ----
        if task["state"] == "awaiting_confirmation":
            task = self.store.confirm_task(task_id)
        if task["state"] == "awaiting_authorization":
            gate_res = send_gate1_and_wait(
                cfg=self.cfg, store=self.store, task_id=task_id,
                checklist=list(self.contract.get("checklist") or []),
                contract=self.contract,
                evidence_dir=self._task_evidence(task_id),
                timeout_s=gate1_timeout_s, channel_dir=self.channel_dir)
            if gate_res["status"] == "waiting_gate1_callback":
                return {"status": "waiting_gate1_callback",
                        "task_id": task_id, "gate1": gate_res}
            if gate_res["status"] != "gate1_approved":
                return {"status": gate_res["status"], "task_id": task_id,
                        "gate1": gate_res}
            task = self.store.get_task(task_id)
        elif task["state"] == "cancelled":
            return {"status": "cancelled", "task_id": task_id}
        elif task["state"] in ("queued", "running", "verifying", "delivered"):
            why = decision_problem(self.store, task_id, config=self.cfg)
            if why != "ok":
                return {"status": "gate1_not_approved",
                        "task_id": task_id, "reason": why}
        else:
            return {"status": f"unexpected_state:{task['state']}"}
        if task["state"] == "delivered":
            return {"status": "already_delivered", "task_id": task_id,
                    "result": self.store.read_result(task_id)}
        preclaimed = (preclaimed_owner is not None
                      and preclaimed_generation is not None)
        owner = preclaimed_owner if preclaimed else self.owner
        st = self._load_state(task_id)
        gen = None
        try:
            if preclaimed:
                gen = int(preclaimed_generation)
                self.store.verify_fence(task_id, owner, gen,
                                        states=("running", "verifying"))
            else:
                if task["state"] in ("running", "verifying"):
                    rec = self.worker.reconcile_task(
                        task_id, publish_fn=self._publish)
                    if rec["action"] == "take_over_no_new_session":
                        cur = self.store.get_task(task_id)
                        return {"status": "already_delivered"
                                if cur["state"] == "delivered"
                                else rec["action"],
                                "task_id": task_id, "reconcile": rec,
                                "result": self.store.read_result(task_id)}
                    if rec["action"] in ("wait_alive",
                                         "needs_reconciliation",
                                         "lease_active", "takeover_failed",
                                         "takeover_publish_failed"):
                        return {"status": rec["action"], "task_id": task_id,
                                "reconcile": rec}
                    if rec["action"] == "take_over_requeue":
                        task = self.store.get_task(task_id)
                lease_ttl_s = self._lease_ttl_s()
                leased = self.store.acquire_execution_slot(
                    task_id, self.owner, lease_ttl_s)
                if leased is None:
                    raise ProductError("SLOT_BUSY",
                                       "全局活动槽被占或任务不可启动")
                gen = int(leased["lease_generation"])
            # 运行期 state 写入使用显式 run generation fence
            self._write_fence = ("run", str(owner), int(gen))
            # ---- L3 design (independent, before any solve result) ----
            frozen = self.store.task_path(task_id, "state",
                                          "l3_frozen/freeze.json")
            freeze = json.loads(frozen.read_text(encoding="utf-8")) \
                if frozen.is_file() else None
            kb: dict[str, Any] | None = None
            kb_stage_dir: Path | None = None
            kb_staged: list[dict[str, Any]] = []
            policy = TwoLookupPolicy(
                lambda q, ph: self._kb_lookup(task_id, task, query=q, phase=ph))

            def _startup_lookup() -> dict[str, Any]:
                start = policy.startup_lookup(
                    str(task["statement"]),
                    version=str(task.get("bank_version", "")))
                st.setdefault("lookups", []).append(start["lookup"])
                self._save_state(task_id, st)
                return {k: start[k] for k in ("query", "phase", "status",
                                              "hits", "log") if k in start}

            if freeze is None:
                self._check_budget(task_id, st)
                self._provisioning_preflight(task_id, task, st, owner, gen)
                # 设计会话也可见经 KB 授权路径检索的资产摘要（不读 A 单工作区/结果）
                kb = _startup_lookup()
                kb_stage_dir = self.store.task_path(
                    task_id, "work", "kb_stage_tmp")
                if kb_stage_dir.exists():
                    shutil.rmtree(kb_stage_dir)
                kb_stage_dir.mkdir(parents=True, mode=0o700)
                kb_staged = self._stage_kb_assets(task_id, kb["hits"],
                                                  kb_stage_dir)
                ws = self.store.task_path(task_id, "work", "design")
                design_revision = max(1, int(st.get("revision", 1) or 1))
                design_attempt = int(st.get("design_attempts", 0) or 0) + 1
                design_sid = (f"design-{design_attempt}"
                              if design_revision <= 1 else
                              f"design-r{design_revision}-{design_attempt}")
                st["design_attempts"] = design_attempt
                self._save_state(task_id, st)
                prompt = DESIGN_PROMPT.replace(
                    "{ENVIRONMENT_FACTS}", self._environment_facts_text()) + (
                    "\n\n任务 ID：" + task_id +
                    "\n用户原话见 /work/input/USER_GOAL.md；约束见 "
                    "/work/input/GATE1_CONTRACT.md；KB 授权资产摘要见 "
                    "/work/input/KB_SUMMARY.json；契约 schema 与自检见 "
                    "/work/input/DESIGN_CONTRACT_SCHEMA.json 与 "
                    "/work/input/design_selfcheck.py。\n")
                inputs = {
                    "USER_GOAL.md": str(task["statement"]),
                    "GATE1_CONTRACT.md":
                        self._render_gate1_contract(self.contract),
                    "KB_SUMMARY.json": json.dumps(
                        self._kb_summary_doc(kb, kb_staged),
                        ensure_ascii=False, indent=2, sort_keys=True),
                    **design_contract_input_files()}
                sres = self._run_session(
                    task_id, st, phase="design", session_id=design_sid,
                    workspace=ws, prompt=prompt, input_files=inputs,
                    timeout_s=design_timeout_s, task=task,
                    owner=owner, generation=gen)
                if not sres["ok"]:
                    return self._publish_error(
                        task_id, owner, gen, st, "DESIGN_SESSION_FAILED",
                        sres.get("error", "") or f"rc={sres.get('rc')}")
                dout = ws / "design_out"
                try:
                    plan, _meta = self._design_schema_checks(task_id, dout)
                    self._validate_design_stack_selection(
                        task_id, dout, st, owner, gen)
                    freeze = self._freeze_design(task_id, st, dout, plan)
                except ProductError as exc:
                    st["design_failed"] = {"code": exc.code,
                                           "detail": exc.detail}
                    self._save_state(task_id, st)
                    return self._publish_error(
                        task_id, owner, gen, st,
                        "DESIGN_INVALID", f"{exc.code}: {exc.detail}")
                if not freeze.get("controls_passed"):
                    st["design_failed"] = {"code": "L3_CONTROL_FAILED",
                                           "freeze": freeze}
                    self._save_state(task_id, st)
                    return self._publish_error(
                        task_id, owner, gen, st, "L3_CONTROL_FAILED",
                        "宿主正负控/接口检查未通过；不启动正式求解")
                self.store.fenced_write_checkpoint(
                    task_id, owner, gen, "l3_design_frozen", freeze)
                st["design_frozen_digest"] = freeze["freeze_digest"]
                self._save_state(task_id, st)
            else:
                st["design_frozen_digest"] = freeze["freeze_digest"]
            # ---- KB retrieval before solve ----
            frozen_dir = self.store.task_path(task_id, "state", "l3_frozen")
            public_contract = json.loads(
                (frozen_dir / "public_contract.json").read_text(
                    encoding="utf-8"))
            if kb is None:
                kb = _startup_lookup()
                kb_stage_dir = self.store.task_path(task_id, "work",
                                                    "kb_stage_tmp")
                if kb_stage_dir.exists():
                    shutil.rmtree(kb_stage_dir)
                kb_stage_dir.mkdir(parents=True, mode=0o700)
                kb_staged = self._stage_kb_assets(task_id, kb["hits"],
                                                  kb_stage_dir)
            assert kb_stage_dir is not None
            # ---- Solve/repair loop ----
            hidden_tokens: set[str] = set()
            hidden_p = frozen_dir / "verifier" / "hidden_inputs.json"
            if hidden_p.is_file():
                try:
                    hidden_tokens = self._hidden_tokens(json.loads(
                        hidden_p.read_text(encoding="utf-8")))
                except Exception:  # noqa: BLE001
                    hidden_tokens = set()
            proof_goal_min = self.contract.get("proof_goal_min") or \
                DH.infer_proof_goal_min(str(task.get("statement", "")))[0]
            agg: dict[str, Any] = {}
            accepted = st.get("accepted_result")
            if isinstance(accepted, dict) and "result" not in accepted:
                try:
                    accepted = dict(accepted)
                    accepted["result"] = self._validate_result_summary(
                        task_id, Path(accepted["workspace"]), self.contract)
                    accepted["verify"] = accepted.get("verify_report") or {}
                except Exception:  # noqa: BLE001
                    accepted = None
            feedback_doc: dict[str, Any] | None = None
            public_feedback: list[str] = []
            while not accepted:
                self._check_budget(task_id, st)
                attempt_no = int(st.get("solve_attempts", 0)) + 1
                if attempt_no > self.cfg.max_sessions:
                    raise ProductError("BUDGET_STOP", "SESSION_CAP")
                ws = self.store.task_path(task_id, "work",
                                          f"solve-{attempt_no}")
                fresh_revision = bool(st.get("revision_fresh_pending"))
                if attempt_no > 1 and not fresh_revision:
                    if self._effective_usage(st, task_id)[2] >= \
                            self.cfg.max_repair_rounds:
                        raise ProductError("BUDGET_STOP", "REPAIR_ROUND_CAP")
                    prev = self.store.task_path(task_id, "work",
                                                f"solve-{attempt_no - 1}")
                    self._copy_prev_workspace(prev, ws)
                    st["repairs_used"] = int(st.get("repairs_used", 0)) + 1
                elif fresh_revision:
                    # revision 首个求解轮：全新空工作区、全新会话，不复制 prior 轮
                    ws.mkdir(parents=True, exist_ok=True, mode=0o700)
                    st["revision_fresh_pending"] = False
                    st["revision_fresh_session"] = f"solve-{attempt_no}"
                else:
                    ws.mkdir(parents=True, exist_ok=True, mode=0o700)
                inputs: dict[str, str] = {
                    "USER_GOAL.md": str(task["statement"]),
                    "GATE1_CONTRACT.md":
                        self._render_gate1_contract(self.contract),
                    "PUBLIC_CONTRACT.json": json.dumps(
                        public_contract, ensure_ascii=False, indent=2,
                        sort_keys=True),
                    "RESULT_SCHEMA.md": RESULT_SCHEMA_TEXT,
                    "KB_SUMMARY.json": json.dumps(
                        self._kb_summary_doc(kb, kb_staged),
                        ensure_ascii=False, indent=2, sort_keys=True),
                    "selfcheck.py": Path(DF.__file__).read_text(
                        encoding="utf-8")}
                inputs.update(self._stack_solve_inputs(st))
                if public_feedback:
                    inputs["PREVIOUS_FEEDBACK.md"] = (
                        "# 公开失败反馈（上轮验收；不含隐测）\n\n" +
                        "\n".join(f"- {x}" for x in public_feedback[:20]))
                # 把 KB 命中的已签收资产以只读输入文件形式投递给本轮（input/kb_assets/）
                for asset in kb_staged:
                    if asset.get("error"):
                        continue
                    src_dir = kb_stage_dir / "kb_assets" / asset["item_id"]
                    if not src_dir.is_dir():
                        continue
                    for fp in sorted(src_dir.rglob("*")):
                        if not fp.is_file() or fp.is_symlink():
                            continue
                        rel = str(fp.relative_to(src_dir))
                        try:
                            inputs[f"kb_assets/{asset['item_id']}/{rel}"] = \
                                fp.read_text(encoding="utf-8")
                        except UnicodeDecodeError:
                            continue
                prompt = SOLVE_PROMPT.replace(
                    "{ENVIRONMENT_FACTS}", self._environment_facts_text()) + (
                    "\n\n任务 ID：" + task_id +
                    f"\n本轮为第 {attempt_no} 轮（公开契约见 /work/input/"
                    "PUBLIC_CONTRACT.json）。\n")
                solve_revision = max(1, int(st.get("revision", 1) or 1))
                solve_sid = (f"solve-{attempt_no}" if solve_revision <= 1 else
                             f"solve-r{solve_revision}-{attempt_no}")
                sres = self._run_session(
                    task_id, st, phase=f"solve-{attempt_no}",
                    session_id=solve_sid, workspace=ws,
                    prompt=prompt, input_files=inputs,
                    timeout_s=solve_timeout_s, task=task,
                    owner=owner, generation=gen,
                    repair=bool(attempt_no > 1 and not fresh_revision))
                st["solve_attempts"] = attempt_no
                self._save_state(task_id, st)
                if not sres["ok"]:
                    public_feedback = ["上一轮会话未正常完成（rc=%s, timeout=%s）"
                                       % (sres.get("rc"), sres.get("timed_out"))]
                    if self._effective_usage(st, task_id)[2] >= self.cfg.max_repair_rounds:
                        break
                    # 真实故障后再查一次 KB（按症状/版本；至多一次）
                    if not any(r.get("phase") == "after_error"
                               for r in st.get("lookups", [])):
                        err_text = str(
                            sres.get("error")
                            or f"rc={sres.get('rc')} "
                               f"timed_out={sres.get('timed_out')}")
                        try:
                            rel = policy.fault_relookup(
                                err_text, fault_id=f"solve-{attempt_no}",
                                version=str(task.get("bank_version", "")))
                            st.setdefault("lookups", []).append(
                                rel["lookup"])
                            for h in rel.get("hits") or []:
                                if h not in kb["hits"]:
                                    kb["hits"].append(h)
                            if rel.get("hits") and kb_stage_dir is not None:
                                extra_staged = self._stage_kb_assets(
                                    task_id, rel.get("hits") or [],
                                    kb_stage_dir)
                                known = {a.get("item_id")
                                         for a in kb_staged}
                                for a in extra_staged:
                                    if a.get("item_id") not in known:
                                        kb_staged.append(a)
                            self._save_state(task_id, st)
                        except ProductError as exc:
                            st["fault_relookup_error"] = {
                                "code": exc.code, "detail": exc.detail}
                            self._save_state(task_id, st)
                    continue
                # 宿主格式校验 + 派生汇总（发布前；格式不过不得 accepted）
                agg = DH.build_aggregate(
                    ws, task_id=task_id, public_contract=public_contract,
                    proof_goal_min=proof_goal_min,
                    require_candidates=bool(self.contract.get(
                        "require_candidates", True)))
                inst = [x for x in agg["issues"]
                        if x.get("class") == "instrument"]
                if inst:
                    return self._instrument_stop(
                        task_id, owner, gen, st,
                        DF.format_issue_line(inst[0]), attempt_no)
                host_issues = [x for x in agg["issues"]
                               if x["class"] in ("format", "observation")]
                if host_issues:
                    public_feedback = [DF.format_issue_line(x)
                                       for x in host_issues[:20]]
                    feedback_doc = self._fail_feedback(public_feedback)
                    if int(st.get("repairs_used", 0)) >= \
                            self.cfg.max_repair_rounds:
                        break
                    continue
                derived_rebuilt = False
                derived_p = ws / "derived" / "aggregate.json"
                if derived_p.is_file():
                    try:
                        existing = json.loads(derived_p.read_text(
                            encoding="utf-8"))
                    except Exception:  # noqa: BLE001
                        existing = None
                    if existing != agg:
                        derived_rebuilt = True
                        self._event(task_id, "derived_aggregate_rebuilt",
                                    {"attempt": attempt_no,
                                     "source": "workspace"})
                # 宿主独立验证（隔离容器执行冻结 verifier）
                if owner is not None and gen is not None:
                    if not self.store.renew_execution(
                            task_id, owner, gen, self._lease_ttl_s()):
                        raise ProductError("FENCED_OUT", "验证前心跳续约失败")
                vrep = run_verifier_container(
                    verifier_dir=frozen_dir / "verifier",
                    workspace_dir=ws, hidden_inputs=None,
                    image=str(self.contract.get("environment", {}).get(
                        "image", DEFAULT_IMAGE)),
                    platform_profile=self._platform_profile_path(),
                    host_run_evidence_dir=self.store.task_path(
                        task_id, "evidence",
                        f"host_run_solve-{attempt_no}"),
                    aggregate_doc=agg, public_contract=public_contract,
                    aggregate_rebuilt=derived_rebuilt, task_id=task_id)
                if owner is not None and gen is not None:
                    if not self.store.renew_execution(
                            task_id, owner, gen, self._lease_ttl_s()):
                        raise ProductError("FENCED_OUT", "验证后心跳续约失败")
                _write_json(self.store.task_path(
                    task_id, "evidence", f"verify_solve-{attempt_no}.json"),
                    vrep)
                st.setdefault("verify_reports", []).append(
                    {"attempt": attempt_no, "accepted": bool(vrep.get(
                        "accepted")), "verdict": vrep.get("verdict"),
                        "report_path": str(self.store.task_path(
                            task_id, "evidence",
                            f"verify_solve-{attempt_no}.json")),
                        "report_sha256": sha256_file(self.store.task_path(
                            task_id, "evidence",
                            f"verify_solve-{attempt_no}.json"))})
                self._save_state(task_id, st)
                verr = vrep.get("verifier_error")
                if verr:
                    solver_errs = ("WORKSPACE_UNSAFE", "host_run_path_exists",
                                   "host_run_timeout", "host_run_failed",
                                   "host_run_output_missing")
                    if verr not in solver_errs:
                        return self._instrument_stop(
                            task_id, owner, gen, st,
                            f"验收器 {verr}", attempt_no)
                    public_feedback = [self._redact(
                        f"求解方运行/工作区问题：{verr}", hidden_tokens)]
                    feedback_doc = self._fail_feedback(public_feedback)
                    if int(st.get("repairs_used", 0)) >= \
                            self.cfg.max_repair_rounds:
                        break
                    continue
                if bool(vrep.get("accepted")):
                    try:
                        rs = self._validate_result_summary(
                            task_id, ws, self.contract)
                        accepted = {"workspace": str(ws), "verify": vrep,
                                    "result": rs, "attempt": attempt_no}
                        st["accepted_result"] = {
                            "workspace": str(ws), "attempt": attempt_no,
                            "verify_report": vrep,
                            "summary_path": rs["summary_path"]}
                        self._save_state(task_id, st)
                        break
                    except ProductError as exc:
                        public_feedback = [
                            f"结果包校验失败：{exc.code}: {exc.detail}"]
                        feedback_doc = self._fail_feedback(public_feedback)
                else:
                    checks = list(vrep.get("checks") or [])
                    cls = DH.classify_verifier_checks(
                        checks, public_contract)
                    inst_cls = [x for x in cls
                                if x["class"] == "instrument"]
                    if inst_cls:
                        return self._instrument_stop(
                            task_id, owner, gen, st,
                            f"验收器检查分类 {inst_cls[0]}", attempt_no)
                    usable = _sanitize_public_report(vrep)
                    public_feedback = [
                        self._redact(
                            f"{c.get('id')}: {c.get('public_message')}",
                            hidden_tokens)
                        for c in usable["checks"] if not c.get("ok")
                    ][:20] or [
                        self._redact(str(x), hidden_tokens)
                        for x in usable["public_feedback"][:10]] or \
                        [f"verdict={usable['verdict']}"]
                    feedback_doc = _sanitize_public_report(vrep)
                if int(st.get("repairs_used", 0)) >= self.cfg.max_repair_rounds:
                    break
            # ---- If not accepted: publish honest failure + result card ----
            if not accepted:
                exhausted = self._budget_exhausted(st, task_id)
                doc = {
                    "schema": "simpraxis.product.live_result.v1",
                    "task_id": task_id, "engine_version": self.engine_version,
                    "status": ("resource_exhausted" if exhausted
                               else "not_accepted"),
                    "answer": ("预算耗尽未通过冻结验收（如实结果/未达）"
                               if exhausted else
                               "任务未通过冻结验收方案（如实负结果/未达）"),
                    "verdict": feedback_doc or {},
                    "checks": (feedback_doc or {}).get("checks", []),
                    "limits": ["未达冻结验收；未进入签收入库；未自动写入私有库或外发"],
                    "unknowns": [], "sessions": st["sessions"],
                    "active_seconds": st["active_seconds"],
                    "repairs_used": st.get("repairs_used", 0),
                    "solve_attempts": st.get("solve_attempts", 0),
                    "design_freeze_digest": st.get("design_frozen_digest"),
                    "finalized_utc": now_iso()}
                if exhausted:
                    out = self._deterministic_closeout(
                        task_id, st, doc, "resource_exhausted",
                        detail={"code": "BUDGET_STOP",
                                "detail": "budget exhausted at solve closeout"},
                        owner=owner, generation=gen)
                    card_res = self._notify_result_with_delivery_fence(task_id)
                    return {**out, "result_card": card_res}
                held = False
                try:
                    out = self._publish(task_id, owner, gen, doc, "negative",
                                        detail={"code": "L3_NOT_ACCEPTED"},
                                        hold_slot=True)
                    held = True
                    card_res = self.notify_result(task_id)
                finally:
                    if held:
                        self._release_write_fence(task_id, owner, gen)
                return {"status": "not_accepted", "task_id": task_id,
                        "result_card": card_res, **out}
            # ---- Build accepted result doc ----
            ws = Path(accepted["workspace"])
            rs = accepted["result"]
            summary = rs["summary"]
            vrep = accepted["verify"]
            body = public_contract.get("public_contract", public_contract) \
                if isinstance(public_contract, Mapping) else {}
            qres = DH.qualify_claims(
                list(summary.get("claims") or []),
                proof_goal_min=proof_goal_min,
                baseline=body.get("claim_baseline") if isinstance(body, Mapping)
                else None, aggregate=agg if isinstance(agg, Mapping) else {})
            qual = qres["text"]
            cands = DH.qualify_candidates(rs["candidates"], qual)
            agg_sum = {k: agg.get(k) for k in (
                "schema", "n_episodes_total", "conditions", "denominators",
                "episode_plan_check", "independent_rerun")
                if k in agg} if isinstance(agg, Mapping) else {}
            doc = {
                "schema": "simpraxis.product.live_result.v1",
                "task_id": task_id, "engine_version": self.engine_version,
                "status": "accepted", "verdict": vrep,
                "answer": summary.get("answer", ""),
                "headline": str(summary.get("headline") or summary.get("answer", ""))[:120],
                "key_values": summary.get("key_values") or {},
                "checks": summary.get("checks") or [],
                "limits": summary.get("limits") or [],
                "unknowns": summary.get("unknowns") or [],
                "rerun_entry": summary.get("rerun_entry", ""),
                "media": rs["media"],
                "candidates": cands,
                "qualification": qual,
                "qualification_tags": qres["tags"],
                "allowed_reproduction_claim":
                    bool(qres["allowed_reproduction_claim"]),
                "proof_goal_min": proof_goal_min,
                "aggregate_summary": agg_sum,
                "kb_usage": summary.get("kb_usage") or [],
                "retrieval": {"status": kb["status"],
                              "staged": kb_staged,
                              "log": kb["log"]},
                "design_freeze_digest": st.get("design_frozen_digest"),
                "sessions": st["sessions"],
                "active_seconds": st["active_seconds"],
                "budget": {"sessions_used": len(st["sessions"]),
                           "max_sessions": self.cfg.max_sessions,
                           "repairs_used": st["repairs_used"],
                           "max_repair_rounds": self.cfg.max_repair_rounds,
                           "active_seconds": st["active_seconds"],
                           "max_active_seconds": self.cfg.max_active_seconds},
                "result_workspace": str(ws),
                "delivery_format_version": DF.DELIVERY_FORMAT_VERSION,
                "claims": qres["claims"],
                "stack_selection": st.get("stack_selection"),
                "finalized_utc": now_iso()}
            signoff_required = bool(self.contract.get("signoff_required"))
            if not signoff_required:
                # A2/研究单：无签收入库；契约 v2 默认生成研究候选
                doc["signoff"] = {"required": False,
                                  "note": "本单不要求逐项签收入库"}
                from orchestrator.product.research_extract import \
                    attach_research_candidates_in_memory
                v2doc = attach_research_candidates_in_memory(
                    self.contract, task, doc,
                    result_path=rs["summary_path"],
                    evidence_dir=self._task_evidence(task_id))
                if v2doc is not None:
                    doc = v2doc
                held = False
                try:
                    out = self._publish(task_id, owner, gen, doc, "success",
                                        detail={"freeze_digest":
                                                doc["design_freeze_digest"]},
                                        hold_slot=True)
                    held = True
                    self._write_report(task_id, doc)
                    card_res = self.notify_result(task_id)
                finally:
                    if held:
                        self._release_write_fence(task_id, owner, gen)
                return {"status": "accepted", "task_id": task_id,
                        "result_card": card_res, **out}
            # ---- 先发布（delivered，签收 pending）并释放槽；送往/签收为发布后步骤 ----
            doc["signoff"] = {
                "required": True, "status": "pending",
                "note": ("结果已发布；签收在发布后独立进行，未签收保持 pending，"
                         "不代签；决定与写库回执单独记录，不改写已发布结果。")}
            held = False
            try:
                out = self._publish(
                    task_id, owner, gen, doc, "success",
                    detail={"freeze_digest": doc["design_freeze_digest"],
                            "signoff": "pending"}, hold_slot=True)
                held = True
                self._write_report(task_id, doc)
                st["published_signoff"] = {
                    "status": "pending", "published_utc": now_iso(),
                    "result_status": "success"}
                self._save_state(task_id, st)
                card_res = self.notify_result(task_id)
                sg = self.poll_signoff(task_id, timeout_s=0.0)
            finally:
                if held:
                    self._release_write_fence(task_id, owner, gen)
            status = ("accepted_signoff_done"
                      if sg.get("status") == "accepted_signoff_done"
                      else "accepted_signoff_pending")
            return {"status": status, "task_id": task_id, **out,
                    "result_card": card_res,
                    "signoff": sg.get("signoff") or sg,
                    "signoff_timeout_s": signoff_timeout_s}
        except ProductError as exc:
            if exc.code == "FENCED_OUT":
                # 已失权旧 worker：不得结案、不得无校验发布/写 state。
                self._write_fence = None
                raise
            if exc.code == "BUDGET_STOP":
                doc = {"schema": "simpraxis.product.live_result.v1",
                       "task_id": task_id, "engine_version": self.engine_version,
                       "status": "resource_exhausted",
                       "detail": exc.detail, "sessions": st.get("sessions", []),
                       "active_seconds": st.get("active_seconds", 0),
                       "repairs_used": st.get("repairs_used", 0),
                       "solve_attempts": st.get("solve_attempts", 0),
                       "finalized_utc": now_iso()}
                try:
                    out = self._deterministic_closeout(
                        task_id, st, doc, "resource_exhausted",
                        detail={"code": exc.code, "detail": exc.detail},
                        owner=owner, generation=gen)
                    return {**out, "result_card":
                            self._notify_result_with_delivery_fence(task_id)}
                except ProductError as close_exc:
                    if close_exc.code in ("ALREADY_BLOCKED", "RESULT_EXISTS"):
                        pass
                    else:
                        raise
            if gen is not None:
                return self._publish_error(task_id, owner, gen, st,
                                           exc.code, exc.detail)
            raise

    # -- result card helper --------------------------------------------------
    def _deliver_result_card(self, tid: str, task: Mapping[str, Any],
                             doc: Mapping[str, Any],
                             image_paths: list[tuple[str, Path]],
                             video_path: Path | None,
                             cover_path: Path | None,
                             evidence_dir: Path,
                             channel_dir: Path | None = None,
                             fence: "tuple[str, int] | None" = None
                             ) -> dict[str, Any]:
        fence = fence or self._write_fence
        if fence:
            self._verify_write_fence(tid, fence)
        fields = {
            "task_id": tid, "status": doc.get("status"),
            "answer": doc.get("answer", ""),
            "candidates": [c.get("id") for c in (doc.get("candidates") or [])],
            "media": [m.get("sha256") for m in (doc.get("media") or [])]}
        if int(doc.get("delivery_format_version") or 0) == \
                DF.DELIVERY_FORMAT_VERSION:
            fields["qualification"] = doc.get("qualification", "")
            fields["candidates"] = [
                {"id": c.get("id"), "digest": c.get("candidate_version_digest")}
                for c in (doc.get("candidates") or [])]
        digest = _sha_text(_canon(fields))
        version = int(task.get("version", 1))
        attempt = 1
        ekey = None
        while True:
            ekey = TaskStore.effect_key(tid, version,
                                        f"result_card-attempt-{attempt}",
                                        digest)
            existing = self.store.effect(tid, ekey)
            if existing is None:
                eff = self.store.reserve_effect(
                    tid, ekey, "result_card",
                    payload={"attempt": attempt, "digest": digest})
                if eff["action"] == "proceed":
                    break
                existing = self.store.effect(tid, ekey)
            if existing is not None:
                if existing["state"] == "confirmed":
                    detail = existing.get("detail") or {}
                    if detail.get("outcome") == "sent":
                        prior = detail.get("result") or {}
                        return {**prior, "status": "sent",
                                "skipped": True}
                    attempt += 1
                    continue
                return {"status": "reconcile_required",
                        "reconcile_required": True,
                        "effect_state": existing["state"],
                        "effect_key": ekey}
        ev_writer = None
        if fence:
            fkind, fowner, fgen = self._fence_parts(fence)

            def _result_ev_writer(path: Path, text: str) -> None:
                name = Path(path).name
                if name != "result_card_sent.json":
                    raise ProductError("BAD_EVIDENCE_FILE",
                                       f"非法结果卡证据文件名：{name}")
                self.store.write_task_file_fenced(
                    tid, fowner, fgen, "evidence", name, text,
                    mode=0o600, fence_kind=fkind)

            ev_writer = _result_ev_writer
        try:
            from orchestrator.product.live_cards import open_card_channel
            gw, cstore = open_card_channel(channel_dir or evidence_dir)
            res = send_result_card(
                gw=gw, cstore=cstore, task=task, result_doc=doc,
                image_paths=image_paths, video_path=video_path,
                cover_path=cover_path, evidence_dir=evidence_dir,
                fence_check=(lambda: self._verify_write_fence(tid, fence))
                if fence else None,
                evidence_writer=ev_writer)
        except ProductError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.store.mark_effect_unknown(
                tid, ekey, detail={"attempt": attempt,
                                   "error": f"{type(exc).__name__}: {exc}"})
            return {"status": "unknown", "reconcile_required": True,
                    "error": f"{type(exc).__name__}: {exc}"}
        sent = res.get("card_sent")
        failed = (not sent) or (isinstance(sent, Mapping) and (
            sent.get("ok") is False or sent.get("success") is False
            or bool(sent.get("error"))))
        if failed:
            err = (str(sent.get("error")) if isinstance(sent, Mapping)
                   and sent.get("error") else "SEND_FAILED")
            out = {"status": "failed", "error": err, "attempt": attempt,
                   "card_sent": sent}
            self.store.confirm_effect(
                tid, ekey, detail={"outcome": "failed", "attempt": attempt,
                                   "error": err, "result": out})
            return out
        out = {**res, "status": "sent", "attempt": attempt}
        confirm_detail = {"outcome": "sent", "attempt": attempt,
                          "result": out}
        if fence:
            fkind, fowner, fgen = self._fence_parts(fence)
            self.store.confirm_effect_fenced(
                tid, ekey, fowner, fgen, fence_kind=fkind,
                detail=confirm_detail)
        else:
            self.store.confirm_effect(tid, ekey, detail=confirm_detail)
        return out

    def notify_result(self, task_id: str, *,
                      fence: "tuple[str, int] | None" = None) -> dict[str, Any]:
        """发布后独立结果卡投递（失败只补通知，不重跑实验）。"""
        fence = fence or self._write_fence
        if not fence:
            raise ProductError(
                "FENCED_OUT", "notify_result 需要有效 generation fence")
        self._verify_write_fence(task_id, fence)
        task = self.store.get_task(task_id)
        doc = self.store.read_result(task_id)
        if task["state"] not in ("delivered", "blocked", "cancelled") \
                or not isinstance(doc, Mapping):
            return {"status": "not_delivered", "task_id": task_id,
                    "state": task["state"]}
        img_media = [m for m in doc.get("media") or []
                     if m.get("kind") == "image"]
        vid_media = [m for m in doc.get("media") or []
                     if m.get("kind") == "video"]
        card_res = self._deliver_result_card(
            task_id, task, doc,
            [(m.get("caption") or Path(str(m["path"])).name,
              Path(str(m["path"]))) for m in img_media],
            Path(vid_media[0]["path"]) if vid_media else None,
            None, self._task_evidence(task_id),
            channel_dir=self.channel_dir, fence=fence)
        st = self._load_state(task_id)
        st["result_card_sent"] = card_res
        self._save_state(task_id, st, fence=fence)
        return card_res

    # -- real KB write -------------------------------------------------------
    def _write_candidates_to_kb(self, tid: str, task: Mapping[str, Any],
                                approved: list[dict[str, Any]],
                                decisions: Mapping[str, Any], *,
                                fence: "tuple[str, int] | None" = None
                                ) -> dict[str, Any]:
        fence = fence or self._write_fence
        if not fence:
            raise ProductError(
                "FENCED_OUT", "_write_candidates_to_kb 需要有效 generation fence")
        self._verify_write_fence(tid, fence)
        kind, owner, generation = self._fence_parts(fence)
        ev = self.store.task_path(tid, "evidence", "kb_write")
        ev.mkdir(parents=True, exist_ok=True, mode=0o700)

        def _write_ev(rel: str, obj: Any) -> None:
            self.store.write_task_file_fenced(
                tid, owner, generation, "evidence",
                f"kb_write/{rel}",
                json.dumps(obj, ensure_ascii=False, indent=2,
                           sort_keys=True) + "\n", fence_kind=kind)
        allow_live = self._live_product_root_allowed()
        prod_root = Path(self.data_product_root)
        version = int(task.get("version", 1))
        plan: list[tuple[dict[str, Any], str, str]] = []
        for c in approved:
            digest = str(c["candidate_version_digest"])
            ekey = TaskStore.effect_key(tid, version, "kb_write", digest)
            eff = self.store.reserve_effect(
                tid, ekey, "kb_write",
                payload={"candidate_id": c["id"], "digest": digest})
            if eff["action"] == "reconcile":
                raise ProductError(
                    "EFFECT_RECONCILIATION_REQUIRED",
                    f"候选 {c['id']} 写库副作用未决，先核对回执")
            plan.append((c, ekey, eff["action"]))
        inv_before = read_only_inventory(self.data_product_root,
                                         allow_live=allow_live)
        _write_ev("inventory_before.json", inv_before)
        if not inv_before.get("consistent"):
            raise ProductError("LIVE_INVENTORY_INCONSISTENT",
                               f"首次真写前盘点不一致，停在写入前："
                               f"{inv_before.get('problems', [])[:5]}")
        current = json.loads((prod_root / "current.json").read_text(
            encoding="utf-8"))
        current_before = current
        need_write = any(action == "proceed" for _, _, action in plan)
        backup_dest = ev / "first_write_backup"
        backup_info = None
        if need_write and backup_dest.exists():
            receipt_p = ev / "backup_receipt.json"
            try:
                receipt = json.loads(receipt_p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                receipt = {}
            backup_info = {"dest": str(backup_dest), "reused": True,
                           "verified_restorable":
                               receipt.get("verified_restorable") is True}
        elif need_write:
            backup = backup_before_first_write(
                self.data_product_root, backup_dest, allow_live=allow_live)
            _write_ev("backup_receipt.json", backup)
            backup_info = {"dest": str(backup_dest),
                           "files": backup.get("files"),
                           "verified_restorable": backup.get(
                               "verified_restorable")}
        adapter = ProductionWriterAdapter(
            self.data_product_root, private_kb_root=self.data_root,
            kb_source=self.kb_root,
            allow_live_private_root=allow_live)

        def _targets(it: Mapping[str, Any]) -> list[tuple[str, str]]:
            out = [(str(it.get("relpath", "")), str(it.get("sha256", "")))]
            if it.get("kind") == "solution_package":
                out += [(str(f.get("relpath", "")), str(f.get("sha256", "")))
                        for f in it.get("files") or []]
            return out

        def _vbytes(vdir: Path) -> dict[str, str]:
            return {str(p.relative_to(vdir)): sha256_file(p)
                    for p in sorted(vdir.rglob("*")) if p.is_file()}

        vroot = prod_root / "versions"
        prior_vbytes = {vd.name: _vbytes(vd) for vd in sorted(
            p for p in vroot.iterdir() if p.is_dir())} if vroot.is_dir() else {}

        def _verify(updated: set[str]
                    ) -> tuple[dict[str, Any], dict[str, Any]]:
            inv_after = read_only_inventory(self.data_product_root,
                                            allow_live=allow_live)
            _write_ev("inventory_after.json", inv_after)
            try:
                current_after = json.loads(
                    (prod_root / "current.json").read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise ProductError("LIVE_WRITE_VERIFY_FAILED",
                                   f"current 读取失败：{exc}") from None
            old_dir = prod_root / current_before["version_dir"]
            new_dir = prod_root / current_after["version_dir"]
            post_versions = {v["name"]: v
                             for v in inv_after.get("versions", [])}
            old_versions_unchanged = all(
                name in post_versions and post_versions[name].get("complete")
                and (vroot / name).is_dir()
                and _vbytes(vroot / name) == digest
                for name, digest in prior_vbytes.items())
            revoked: set[str] = set()
            rp = prod_root / "revocations.json"
            if rp.is_file():
                for r in json.loads(rp.read_text(encoding="utf-8")):
                    if r.get("candidate_id"):
                        revoked.add(str(r["candidate_id"]))
                    if r.get("candidate_digest"):
                        revoked.add(str(r["candidate_digest"]))
            old_items = {it["id"]: it for it in
                         (current_before.get("items") or [])
                         if str(it.get("id")) not in revoked
                         and str(it.get("candidate_digest", "")) not in revoked}
            new_by_id = {it["id"]: it for it in
                         (current_after.get("items") or [])}
            unaffected = {cid: it for cid, it in old_items.items()
                          if cid not in updated}

            def _same_bytes(it: Mapping[str, Any]) -> bool:
                return all((old_dir / rel).is_file()
                           and (new_dir / rel).is_file()
                           and (old_dir / rel).read_bytes()
                           == (new_dir / rel).read_bytes()
                           for rel, _ in _targets(it))

            old_unchanged = all(
                cid in new_by_id and new_by_id[cid] == it and _same_bytes(it)
                for cid, it in unaffected.items())
            ids_ok = set(new_by_id) == (set(unaffected) | updated)
            if not inv_after.get("consistent") or not old_unchanged or \
                    not old_versions_unchanged or not ids_ok:
                raise ProductError(
                    "LIVE_WRITE_VERIFY_FAILED",
                    f"写入后盘点/旧版核验失败 old_items={old_unchanged} "
                    f"old_versions={old_versions_unchanged} ids={ids_ok}")
            return inv_after, current_after

        receipts: list[Any] = []
        new_receipts: list[str] = []
        written: list[str] = []
        inv_after, current_after = None, None
        for c, ekey, action in plan:
            if action == "skip":
                prior = self.store.effect(tid, ekey) or {}
                rec = (prior.get("detail") or {}).get("receipt")
                if isinstance(rec, dict):
                    receipts.append(rec)
                continue
            dec = decisions[str(c["id"])]
            # 每候选写前重读 current（缺陷#3 修复：顺序多写不得复用旧版本绑定）
            current = json.loads((prod_root / "current.json")
                                 .read_text(encoding="utf-8"))
            approval = {
                "schema": "simpraxis.product.kb_approval.v1",
                "kb_state": "已签收，待入库",
                "candidate_digest": c["candidate_version_digest"],
                "target_scope": "private_kb",
                "approver_id": dec["operator_open_id"],
                "decision_id": dec["callback_id"],
                "signoff_receipt": {
                    "schema": "simpraxis.product.signoff_receipt.v1",
                    "decision_id": dec["callback_id"],
                    "approver_id": dec["operator_open_id"],
                    "candidate_digest": c["candidate_version_digest"],
                    "candidate_summary_digest": candidate_summary_digest(c),
                    "purpose": "private_kb_signoff",
                    "visibility_scope": "private",
                    "expected_current_version":
                        str(current.get("version_name", ""))}}
            if fence:
                self._verify_write_fence(tid, fence)
            try:
                rec = adapter.deliver(c, approval)
            except Exception:
                self.store.mark_effect_unknown(
                    tid, ekey, detail={"stage": "deliver",
                                       "candidate_id": c["id"]})
                raise
            receipts.append(rec)
            if isinstance(rec, dict) and rec.get("receipt_id"):
                new_receipts.append(str(rec["receipt_id"]))
            written.append(str(c["id"]))
            try:
                inv_after, current_after = _verify(set(written))
            except Exception:
                self.store.mark_effect_unknown(
                    tid, ekey, detail={"stage": "verify",
                                       "candidate_id": c["id"]})
                raise
            if fence:
                kind_c, owner_c, gen_c = self._fence_parts(fence)
                self.store.confirm_effect_fenced(
                    tid, ekey, owner_c, gen_c, fence_kind=kind_c,
                    detail={"candidate_id": c["id"], "receipt": rec})
            else:
                self.store.confirm_effect(tid, ekey, detail={
                    "candidate_id": c["id"], "receipt": rec})
        _write_ev("receipts.json", receipts)
        if inv_after is None:
            inv_after, current_after = _verify(set())
        return {"inventory_before_consistent": True,
                "backup": backup_info,
                "receipts": receipts, "new_receipt_ids": new_receipts,
                "current_version_before": current_before.get("version_name"),
                "current_version_after":
                    (inv_after.get("current_version")),
                "prior_items_unchanged": True,
                "prior_items_count": len(current_before.get("items") or []),
                "prior_versions_unchanged": True,
                "inventory_after_consistent": True}

RESULT_SCHEMA_TEXT = render_result_schema_text()


def design_contract_input_files() -> dict[str, str]:
    """设计会话只读输入：canonical 表生成的机器可读 schema + 同一 validator 自检脚本。"""
    return {
        "DESIGN_CONTRACT_SCHEMA.json": json.dumps(
            DF.design_contract_schema(), ensure_ascii=False, indent=2,
            sort_keys=True) + "\n",
        "design_selfcheck.py": Path(DF.__file__).read_text(encoding="utf-8"),
    }


def _session_result_trusted(res: Any) -> bool:
    """W4：进程与清理状态均可信才允许把 session_budget 记为 confirmed。"""
    if bool(getattr(res, "timed_out", False)):
        return False
    if str(getattr(res, "error", "") or ""):
        return False
    rc = getattr(res, "rc", None)
    if not isinstance(rc, int) or isinstance(rc, bool):
        return False
    cleanup = getattr(res, "cleanup", None)
    if not isinstance(cleanup, Mapping):
        return False
    return (cleanup.get("container_down") is True
            and cleanup.get("proxy_stopped") is True
            and cleanup.get("container_absent_after") is True)


def _utc_iso_to_ms(value: Any) -> int:
    if not isinstance(value, str) or not value.strip().endswith("Z"):
        raise ValueError("时间戳须为 ISO8601 UTC ...Z")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("时间戳缺时区")
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


def _default_task_container_probe(task_id: str) -> list[str]:
    """默认容器探针：只返回与本任务相关的容器名（任务短号或挂载任务路径）。"""
    tid = str(task_id)
    short = tid.replace("pt-", "")[-8:]
    try:
        p = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Mounts}}"],
            capture_output=True, text=True, timeout=10)
    except Exception as exc:  # noqa: BLE001
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            f"容器探针失败：{type(exc).__name__}: {exc}") from None
    if p.returncode != 0:
        raise ProductError("EVIDENCE_INSUFFICIENT",
                           f"容器探针 rc={p.returncode}")
    out: list[str] = []
    for line in p.stdout.splitlines():
        parts = line.split("\t", 1)
        name = parts[0].strip() if parts else ""
        mounts = parts[1] if len(parts) > 1 else ""
        if not name:
            continue
        if (short and name.startswith(f"simpraxis-b-{short}-")) or \
                (tid and tid in mounts) or (short and short in mounts):
            out.append(name)
    return sorted(set(out))


def collect_unstarted_session_evidence(
        store: TaskStore, task_id: str, effect: Mapping[str, Any], *,
        now_ms: int | None = None) -> dict[str, Any]:
    """只读收集“该 reserved session_budget 未启动会话”的证据（fail-closed）。

    生产路径固定使用本模块默认 docker 探针（无调用方可注入 probe）；测试
    依赖注入仅通过测试模块 monkeypatch ``_default_task_container_probe``。
    仅在 verdict=no_session_started 时构造并附带 VerifiedNoStartProof。
    """
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    reserved_ms = int(effect.get("updated_ms") or 0)
    if reserved_ms <= 0:
        raise ProductError("EVIDENCE_INSUFFICIENT",
                           "session_budget 副作用缺 updated_ms")
    reserved_floor = reserved_ms - (reserved_ms % 1000)
    payload = effect.get("detail")
    if not isinstance(payload, Mapping):
        payload = {}
    reserved_sid = str(payload.get("session_id") or "")
    if not reserved_sid:
        raise ProductError("EVIDENCE_INSUFFICIENT",
                           "session_budget 副作用缺 reserved session_id")
    ledger_p = store.task_path(task_id, "state", "sessions.jsonl")
    head_p = ledger_p.with_name(ledger_p.name + ".head.json")
    if not ledger_p.is_file():
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            "缺会话账 state/sessions.jsonl（不得默认零）")
    if not head_p.is_file():
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            "缺会话账链头 state/sessions.jsonl.head.json（基线不可信）")
    try:
        # W3：只读验链，不创建目录、不修补 head、不写锁/元数据。
        ledger = SessionLedger(ledger_p, hard_cap_sessions=1_000_000,
                               read_only=True)
        rows = ledger.read()
    except SessionLedgerError as exc:
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            f"会话账不可取证：{exc.code}: {exc.detail}") from None
    state_p = store.task_path(task_id, "state", "live_service_state.json")
    if not state_p.is_file():
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            "缺 live state（基线不可信，不得默认零会话）")
    try:
        st_doc = json.loads(state_p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            f"live state 不可读：{type(exc).__name__}") from None
    if not isinstance(st_doc, Mapping) or \
            not isinstance(st_doc.get("sessions"), list):
        raise ProductError("EVIDENCE_INSUFFICIENT",
                           "live state 缺 sessions 列表（基线不可信）")
    state_sessions = len(st_doc["sessions"])
    starts = [r for r in rows if r.get("kind") == "session_start"]
    ends = [r for r in rows if r.get("kind") == "session_end"]
    end_by = {str(r.get("session_id")): r for r in ends}
    open_starts = [s for s in starts
                   if str(s.get("session_id")) not in end_by]
    compensated_starts = [
        s for s in starts
        if (end_by.get(str(s.get("session_id"))) or {}).get(
            "state_uncommitted") is True]
    compensated_n = len(compensated_starts)
    matching_reserved = [s for s in starts
                         if str(s.get("session_id")) == reserved_sid]
    rows_after = 0
    latest: tuple[int, str] | None = None
    for r in rows:
        try:
            ms = _utc_iso_to_ms(r.get("ts_iso"))
        except ValueError as exc:
            raise ProductError(
                "EVIDENCE_INSUFFICIENT",
                f"会话账时间戳非法：{exc}") from None
        if ms >= reserved_floor:
            rows_after += 1
        ts = str(r.get("ts_iso") or "")
        if latest is None or ms > latest[0]:
            latest = (ms, ts)
    # 与 state 对账：state.sessions 覆盖未补偿 starts；失权/崩溃未写 state 的
    # 会话在账本 end 行以 state_uncommitted=True 显式补偿，可恢复对账。
    uncompensated_n = len(starts) - compensated_n
    baseline_ok = uncompensated_n == state_sessions
    if not baseline_ok:
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            f"基线不一致：ledger starts={len(starts)} compensated="
            f"{compensated_n} state sessions={state_sessions}")
    probe = _default_task_container_probe
    try:
        probe_res = probe(task_id)
    except ProductError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            f"容器探针异常：{type(exc).__name__}: {exc}") from None
    if isinstance(probe_res, Mapping):
        if "matching" in probe_res:
            raw_names = probe_res.get("matching")
        elif "names" in probe_res:
            raw_names = probe_res.get("names")
        else:
            raise ProductError(
                "EVIDENCE_INSUFFICIENT",
                "容器探针结构畸形：缺 matching/names，不得算 absent")
        if not isinstance(raw_names, (list, tuple)):
            raise ProductError(
                "EVIDENCE_INSUFFICIENT",
                "容器探针结构畸形：matching/names 不是列表")
        c_names = list(raw_names)
    elif isinstance(probe_res, (list, tuple)):
        c_names = list(probe_res)
    else:
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            f"容器探针返回结构非法：{type(probe_res).__name__}")
    if any(not isinstance(x, str) for x in c_names):
        raise ProductError("EVIDENCE_INSUFFICIENT",
                           "容器探针结构畸形：matching/names 含非字符串")
    c_names = sorted({x for x in c_names if x})
    proxy_dir = store.task_path(
        task_id, "evidence", "live_sessions/sessions/proxy_logs")
    if not proxy_dir.is_dir():
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            "缺代理日志目录 evidence/live_sessions/sessions/proxy_logs"
            "（不得当作零记录/absent）")
    proxy_files = sorted(proxy_dir.glob("*.jsonl"))
    if not proxy_files:
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            "代理日志目录无 *.jsonl（不得当作零记录/absent）")
    proxy_total = 0
    proxy_after = 0
    proxy_latest: tuple[int, str] | None = None
    pmeta: list[dict[str, Any]] = []
    for f in proxy_files:
        try:
            fbytes = f.stat().st_size
        except OSError as exc:
            raise ProductError(
                "EVIDENCE_INSUFFICIENT",
                f"代理日志不可读：{f.name}: {exc}") from None
        if fbytes == 0:
            raise ProductError(
                "EVIDENCE_INSUFFICIENT",
                f"代理日志为零字节（不得算 absent）：{f.name}")
        lines = 0
        for line_no, raw in enumerate(
                f.read_text(encoding="utf-8", errors="replace").splitlines(),
                start=1):
            if not raw.strip():
                continue
            lines += 1
            try:
                rec = json.loads(raw)
                ms = _utc_iso_to_ms(rec.get("ts_utc"))
            except (ValueError, TypeError, json.JSONDecodeError):
                raise ProductError(
                    "EVIDENCE_INSUFFICIENT",
                    f"代理日志不可取证：{f.name}:{line_no}") from None
            proxy_total += 1
            if ms >= reserved_floor:
                proxy_after += 1
            ts = str(rec.get("ts_utc") or "")
            if proxy_latest is None or ms > proxy_latest[0]:
                proxy_latest = (ms, ts)
        if lines == 0:
            raise ProductError(
                "EVIDENCE_INSUFFICIENT",
                f"代理日志仅空白（不得当作零记录/absent）：{f.name}")
        pmeta.append({
            "file": str(f.relative_to(store.task_path(
                task_id, "evidence", "live_sessions"))),
            "records": lines, "bytes": fbytes})
    ledger_ok = (len(matching_reserved) == 0 and rows_after == 0
                 and len(open_starts) == 0 and baseline_ok)
    container_ok = len(c_names) == 0
    proxy_ok = proxy_after == 0
    verdict = ("no_session_started"
               if (ledger_ok and container_ok and proxy_ok)
               else "start_evidence_present")
    evidence: dict[str, Any] = {
        "task_id": task_id,
        "effect_key": effect.get("effect_key"),
        "effect_kind": effect.get("kind"),
        "reserved_ms": reserved_ms,
        "reserved_session_id": reserved_sid,
        "reserved_phase": str(payload.get("phase") or ""),
        "checked_utc": now_iso(),
        "verdict": verdict,
        "session_start_absent": ledger_ok,
        "container_absent": container_ok,
        "proxy_absent": proxy_ok,
        "details": {
            "session_ledger": {
                "path": "state/sessions.jsonl",
                "read_only": True,
                "rows": len(rows),
                "session_start_count": len(starts),
                "session_end_count": len(ends),
                "open_session_start_count": len(open_starts),
                "compensated_state_uncommitted_count": compensated_n,
                "reserved_session_id": reserved_sid,
                "reserved_session_id_matches": len(matching_reserved),
                "rows_at_or_after_reserved": rows_after,
                "state_sessions_count": state_sessions,
                "baseline_ok": baseline_ok,
                "latest_ts_utc": latest[1] if latest else None,
                "latest_ts_ms": latest[0] if latest else None,
            },
            "containers": {
                "probe": "docker_ps_a",
                "matching": c_names,
                "count": len(c_names),
            },
            "proxy_logs": {
                "dir": "evidence/live_sessions/sessions/proxy_logs",
                "files": pmeta,
                "records_total": proxy_total,
                "records_at_or_after_reserved": proxy_after,
                "latest_ts_utc": proxy_latest[1] if proxy_latest else None,
                "latest_ts_ms": proxy_latest[0] if proxy_latest else None,
            },
        },
    }
    if verdict == "no_session_started":
        task_row = store.get_task(task_id)
        try:
            head_doc = json.loads(head_p.read_text(encoding="utf-8"))
            head_count = int(head_doc.get("count"))
            if isinstance(head_doc.get("count"), bool) or head_count < 0:
                raise ValueError("head_count")
            ledger_sha = hashlib.sha256(ledger_p.read_bytes()).hexdigest()
            head_sha = hashlib.sha256(head_p.read_bytes()).hexdigest()
            details_json = json.dumps(evidence["details"],
                                      ensure_ascii=False, sort_keys=True)
            proof = _build_verified_no_start_proof(
                task_id=task_id,
                effect_key=str(effect.get("effect_key") or ""),
                session_id=reserved_sid, reserved_ms=int(reserved_ms),
                revision=int(task_row["version"]),
                ledger_sha256=ledger_sha, head_sha256=head_sha,
                head_count=head_count, probe_source="docker_ps_a",
                probe_trusted=True, verdict="no_session_started",
                session_start_absent=True, container_absent=True,
                proxy_absent=True, checked_utc=evidence["checked_utc"],
                details_json=details_json)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise ProductError(
                "EVIDENCE_INSUFFICIENT",
                f"VerifiedNoStartProof 构造失败：{exc}") from None
        evidence["verified_proof"] = proof
    return evidence


def reconcile_unstarted_session_budget_effect(
        store: TaskStore, task_id: str, effect_key: str, *,
        now_ms: int | None = None) -> dict[str, Any]:
    """仅在 collector 产出绑定证明时，把 reserved session_budget 结案。"""
    eff = store.effect(task_id, effect_key)
    if eff is None:
        raise ProductError("EFFECT_NOT_FOUND", effect_key)
    if eff.get("kind") != "session_budget":
        raise ProductError("EFFECT_KIND_INVALID",
                           f"仅 session_budget 可结案，当前 {eff.get('kind')}")
    if eff.get("state") != "reserved":
        raise ProductError("EFFECT_STATE_INVALID",
                           f"仅 reserved 可结案，当前 {eff.get('state')}")
    evidence = collect_unstarted_session_evidence(
        store, task_id, eff, now_ms=now_ms)
    if evidence["verdict"] != "no_session_started":
        raise ProductError(
            "EVIDENCE_START_PRESENT",
            "存在启动证据或证据不足，不得结案为 aborted_before_start："
            + json.dumps({
                "session_start_absent": evidence["session_start_absent"],
                "container_absent": evidence["container_absent"],
                "proxy_absent": evidence["proxy_absent"],
                "details": evidence["details"]}, ensure_ascii=False)[:1500])
    proof = evidence.get("verified_proof")
    if not isinstance(proof, VerifiedNoStartProof):
        raise ProductError(
            "EVIDENCE_INSUFFICIENT",
            "collector 未产出 VerifiedNoStartProof，拒绝低层结案")
    return store._mark_effect_aborted_before_start(proof, now_ms=now_ms)


def _revision_execution_preflight(store: TaskStore, task_id: str, *,
                                  now_ms: int | None = None) -> dict[str, Any]:
    """W4/W6：活动 lease/slot 或 unknown/starting/非会话 reserved 均拒绝结算与重开。"""
    holdings = store.execution_holdings(task_id, now_ms=now_ms)
    if holdings["lease_active"] or holdings["slot_active"]:
        raise ProductError(
            "REVISION_SOURCE_ACTIVE",
            "任务仍有活动 lease/slot（执行可能仍在进行），拒绝结算/重开")
    unresolved = holdings["unresolved_effects"]
    bad = [e for e in unresolved
           if e.get("state") in ("unknown", "starting")
           or (e.get("state") == "reserved"
               and e.get("kind") != "session_budget")]
    if bad:
        raise ProductError(
            "REVISION_EFFECTS_UNRECONCILED",
            "存在未对账/启动中/非 session_budget 未决副作用："
            + ", ".join(f"{e.get('kind')}:{e.get('state')}"
                        for e in bad))
    return holdings


def reconcile_unstarted_session_budget_effects(
        store: TaskStore, task_id: str, *,
        now_ms: int | None = None) -> list[dict[str, Any]]:
    _revision_execution_preflight(store, task_id, now_ms=now_ms)
    closed: list[dict[str, Any]] = []
    for eff in store.list_effects(task_id):
        if eff.get("kind") == "session_budget" and \
                eff.get("state") == "reserved":
            closed.append(reconcile_unstarted_session_budget_effect(
                store, task_id, str(eff["effect_key"]), now_ms=now_ms))
    remaining = store.unresolved_effects(task_id)
    if remaining:
        raise ProductError(
            "REVISION_EFFECTS_UNRECONCILED",
            f"结案后仍有未决副作用 {len(remaining)} 项")
    return closed


def open_task_revision(cfg: ProductConfig, task_id: str, *,
                       evidence_root: Path | None = None,
                       reason: str) -> dict[str, Any]:
    """在原 task_id 下重开 revision-2（与 linked retry 共用家族锁/互斥门）。"""
    assert_production_config(cfg)
    store = TaskStore(cfg.root)
    with _RetryCreateLock(store):
        return _open_task_revision_locked(
            cfg, store, task_id, evidence_root=evidence_root, reason=reason)


def _open_task_revision_locked(cfg: ProductConfig, store: TaskStore,
                               task_id: str, *,
                               evidence_root: Path | None,
                               reason: str) -> dict[str, Any]:
    task = store.get_task(task_id)
    # P1：revision 与 linked retry 互斥（家族无 retry 子任务、源非 retry 成员）
    if task.get("revision_of"):
        raise ProductError(
            "REVISION_FAMILY_HAS_RETRY",
            "源任务本身是 linked retry 子任务，禁止原地 revision")
    if any(t.get("revision_of") == task_id for t in store.list_tasks()):
        raise ProductError(
            "REVISION_FAMILY_HAS_RETRY",
            "源任务已存在 linked retry 子任务，禁止原地 revision")
    if task["state"] not in ("delivered", "blocked"):
        raise ProductError(
            "BAD_STATE",
            f"仅 delivered/blocked 可重开修订，当前 {task['state']}")
    if not store.task_path(task_id, "result", "result.json").is_file():
        raise ProductError("RESULT_MISSING", task_id)
    _revision_execution_preflight(store, task_id)
    closed_effects = reconcile_unstarted_session_budget_effects(
        store, task_id)
    ev = store.task_path(task_id, "evidence")
    ev.mkdir(parents=True, exist_ok=True, mode=0o700)
    sp = store.task_path(task_id, "state", "live_service_state.json")
    orig_state: "bytes | None" = sp.read_bytes() if sp.is_file() else None
    st_base: dict[str, Any] = {}
    if sp.is_file():
        try:
            st_base = json.loads(sp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            st_base = {}
    st_base.pop("accepted_result", None)
    st_base["revision"] = int(st_base.get("revision", 1) or 1) + 1
    sidecar_p = ev / "revisions" / (
        f"revision-{st_base['revision']}_opened.json")
    orig_sidecar: "bytes | None" = (sidecar_p.read_bytes()
                                    if sidecar_p.is_file() else None)
    st_base["revision_fresh_pending"] = True
    st_base["revision_reason"] = reason
    st_base["revision_engine_version"] = _git_head(
        Path(__file__).resolve().parents[2])
    out_st: dict[str, Any] = {}
    written_state: list[bytes | None] = [None]
    written_sidecar: list[bytes | None] = [None]

    def _on_open(res: Mapping[str, Any]) -> None:
        st2 = dict(st_base)
        st2["revision_prior_result_status"] = res["prior_result_status"]
        st2["revision_prior_result_sha256"] = res["prior_result_sha256"]
        sidecar_doc = {
            "task_id": task_id, "revision": st2["revision"],
            "reason": reason,
            "prior_result_status": res["prior_result_status"],
            "prior_result_sha256": res["prior_result_sha256"],
            "archived_result": res["archived_result"],
            "engine_version": st2["revision_engine_version"],
            "budget_cumulative": {"sessions_used": len(st2.get(
                "sessions", [])), "repairs_used": st2.get("repairs_used", 0),
                "active_seconds": st2.get("active_seconds", 0)},
            "frozen_design_reused": store.task_path(
                task_id, "state", "l3_frozen/freeze.json").is_file(),
            "closed_unstarted_effects": closed_effects,
            "opened_utc": now_iso()}
        state_text = json.dumps(st2, ensure_ascii=False, indent=2,
                                sort_keys=True) + "\n"
        sidecar_text = json.dumps(sidecar_doc, ensure_ascii=False, indent=2,
                                  sort_keys=True) + "\n"
        # 先写 state，再写 sidecar；DB commit 在回调返回后发生，保证 worker
        # 第一次看到 queued 时 state/sidecar 均已就绪（§3.2 #1/#7）。
        written_state[0] = state_text.encode("utf-8")
        _write_json(sp, st2)
        written_sidecar[0] = sidecar_text.encode("utf-8")
        _write_json(ev / "revisions" / (
            f"revision-{st2['revision']}_opened.json"), sidecar_doc)
        out_st.update(st2)

    def _restore_if_owned(target: Path, orig: "bytes | None",
                          written: "bytes | None") -> None:
        """字节 CAS 回滚：只在文件仍是本调用者写入内容时恢复，避免覆盖胜者。"""
        if written is None or not target.is_file():
            return
        try:
            current = target.read_bytes()
        except OSError:
            return
        if current != written:
            return
        if orig is not None:
            target.write_bytes(orig)
        else:
            try:
                target.unlink()
            except OSError:
                pass

    try:
        res = store.open_revision(task_id, reason=reason, on_open=_on_open)
    except Exception:
        # 回调内崩溃：按字节 CAS 只恢复本调用者拥有的文件；若其他并发 revision
        # 已写入胜者内容，保留胜者不动（DB 已回滚、归档已清理）。
        _restore_if_owned(sp, orig_state, written_state[0])
        _restore_if_owned(sidecar_p, orig_sidecar, written_sidecar[0])
        raise
    return {**res, "state_update": out_st,
            "closed_unstarted_effects": closed_effects}


# -- F-retry: linked retry child task ---------------------------------------
def _retry_resolve_request_id(request_id: "str | None") -> str:
    if request_id is None or str(request_id).strip() == "":
        return uuid.uuid4().hex
    rid = str(request_id).strip()
    if len(rid) > 128 or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$", rid):
        raise ProductError("RETRY_BAD_REQUEST_ID",
                           "retry_request_id 须为 1..128 位安全字符")
    return rid


def _retry_find_token(store: TaskStore, request_id: str) -> "dict[str, Any] | None":
    for t in store.list_tasks():
        env = t.get("environment") or {}
        if isinstance(env, str):
            try:
                env = json.loads(env)
            except Exception:
                env = {}
        if isinstance(env, Mapping) and env.get("retry_request_id") == request_id:
            return t
        try:
            rp = store.task_path(t["task_id"], "state", "retry_request.json")
            if rp.is_file():
                d = json.loads(rp.read_text(encoding="utf-8"))
                if d.get("retry_request_id") == request_id:
                    return t
        except Exception:
            continue
    return None


def _retry_source_digest(store: TaskStore, source_task_id: str,
                         source_task: Mapping[str, Any]
                         ) -> "tuple[str, dict[str, Any]]":
    env = source_task.get("environment") or {}
    if isinstance(env, str):
        try:
            env = json.loads(env)
        except Exception:
            env = {}
    if not isinstance(env, Mapping):
        env = {}
    contract_sha = str(env.get("contract_sha256") or "")
    cp = store.task_path(source_task_id, "state", "contract.json")
    if not contract_sha and cp.is_file():
        contract_sha = sha256_file(cp)
    if not contract_sha:
        raise ProductError("RETRY_SOURCE_CONTRACT_UNKNOWN",
                           "源任务缺 contract_sha256/contract.json")
    doc = {
        "schema": "simpraxis.product.retry_source_digest.v1",
        "source_task_id": source_task_id,
        "source_contract_sha256": contract_sha,
        "platform_resolution": env.get("platform_resolution"),
        "image": env.get("image"),
        "platform_profile": env.get("platform_profile"),
        "timeouts": env.get("timeouts"),
    }
    return hashlib.sha256(_canon(doc).encode("utf-8")).hexdigest(), doc


def _retry_ledger_usage(store: TaskStore, task_id: str, *,
                        label: str) -> dict[str, Any]:
    """W6：从权威 append-only 会话账（只读验链）计算 sessions/active/repairs。"""
    ledger_p = store.task_path(task_id, "state", "sessions.jsonl")
    head_p = ledger_p.with_name(ledger_p.name + ".head.json")
    if not ledger_p.is_file() or not head_p.is_file():
        raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                           f"{label} 缺 append-only 会话账或链头")
    try:
        led = SessionLedger(ledger_p, hard_cap_sessions=1_000_000,
                            read_only=True)
        rows = led.read()
    except SessionLedgerError as exc:
        raise ProductError(
            "RETRY_SOURCE_BUDGET_UNKNOWN",
            f"{label} 会话账不可取证：{exc.code}: {exc.detail}") from None
    starts = [r for r in rows if r.get("kind") == "session_start"]
    ends = [r for r in rows if r.get("kind") == "session_end"]
    end_by: dict[str, Mapping[str, Any]] = {}
    for e in ends:
        sid = e.get("session_id")
        if not isinstance(sid, str) or not sid or sid in end_by:
            raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                               f"{label} 会话账 end 行非法/重复")
        end_by[sid] = e
    start_ids: set[str] = set()
    active = 0.0
    repairs = 0
    for st in starts:
        sid = st.get("session_id")
        if not isinstance(sid, str) or not sid or sid in start_ids:
            raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                               f"{label} 会话账 start 行非法/重复")
        start_ids.add(sid)
        en = end_by.get(sid)
        if en is None:
            raise ProductError(
                "RETRY_SOURCE_BUDGET_UNKNOWN",
                f"{label} 会话 {sid} 未结束，活动时间不确定，拒绝创建")
        el = en.get("elapsed_s")
        if el is not None:
            if isinstance(el, bool) or not isinstance(el, (int, float)) or \
                    not math.isfinite(float(el)) or float(el) < 0:
                raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                                   f"{label} 会话 {sid} elapsed_s 非法")
            active += float(el)
        else:
            try:
                sms = _utc_iso_to_ms(st.get("ts_iso"))
                ems = _utc_iso_to_ms(en.get("ts_iso"))
            except ValueError:
                raise ProductError(
                    "RETRY_SOURCE_BUDGET_UNKNOWN",
                    f"{label} 会话 {sid} 时间戳不可取证") from None
            if ems < sms:
                raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                                   f"{label} 会话 {sid} 时间倒流")
            active += (ems - sms) / 1000.0
        if "repair" in st:
            if not isinstance(st.get("repair"), bool):
                raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                                   f"{label} 会话 {sid} repair 标记非法")
            if st["repair"]:
                repairs += 1
        else:
            tp = str(st.get("touchpoint") or st.get("task") or "")
            if tp.startswith("b:solve-"):
                m = re.match(r"^b:solve-(\d+)$", tp)
                if not m:
                    raise ProductError(
                        "RETRY_SOURCE_BUDGET_UNKNOWN",
                        f"{label} 会话 {sid} touchpoint 不可判 repairs")
                if int(m.group(1)) > 1:
                    repairs += 1
    extra_ends = set(end_by) - start_ids
    if extra_ends:
        raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                           f"{label} 会话账存在无 start 的 end 行")
    return {"sessions": len(starts),
            "active_seconds": float(active),
            "repairs": int(repairs)}


def _retry_proxy_usage(store: TaskStore, task_id: str, *,
                       label: str, sessions: int) -> int:
    """W6：从 append-only 代理日志计数 provider 请求（费用/请求数不确定即拒绝）。"""
    pdir = store.task_path(
        task_id, "evidence", "live_sessions/sessions/proxy_logs")
    files = sorted(pdir.glob("*.jsonl")) if pdir.is_dir() else []
    if sessions > 0 and not files:
        raise ProductError(
            "RETRY_SOURCE_BUDGET_UNKNOWN",
            f"{label} 有 {sessions} 个会话但缺代理日志，费用/请求数不确定")
    allow = 0
    total_records = 0
    for f in files:
        try:
            if f.stat().st_size == 0:
                raise ProductError(
                    "RETRY_SOURCE_BUDGET_UNKNOWN",
                    f"{label} 代理日志为零字节：{f.name}")
            text = f.read_text(encoding="utf-8")
        except ProductError:
            raise
        except OSError as exc:
            raise ProductError(
                "RETRY_SOURCE_BUDGET_UNKNOWN",
                f"{label} 代理日志不可读：{type(exc).__name__}") from None
        for line_no, raw in enumerate(text.splitlines(), start=1):
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                raise ProductError(
                    "RETRY_SOURCE_BUDGET_UNKNOWN",
                    f"{label} 代理日志损坏：{f.name}:{line_no}") from None
            if not isinstance(rec, Mapping):
                raise ProductError(
                    "RETRY_SOURCE_BUDGET_UNKNOWN",
                    f"{label} 代理日志结构非法：{f.name}:{line_no}")
            total_records += 1
            if rec.get("decision") == "allow":
                allow += 1
    if sessions > 0 and total_records == 0:
        raise ProductError(
            "RETRY_SOURCE_BUDGET_UNKNOWN",
            f"{label} 代理日志仅空白/零记录，费用/请求数不确定")
    return allow


def _retry_family(store: TaskStore, source_task_id: str
                  ) -> "tuple[str, list[str], dict[str, Mapping[str, Any]]]":
    """W6：找到 revision_of 链的家族根并 BFS 收集全部后代（含同源 sibling）。"""
    tasks = store.list_tasks()
    by_id = {str(t["task_id"]): t for t in tasks}
    if source_task_id not in by_id:
        raise ProductError("TASK_NOT_FOUND", source_task_id)
    seen: set[str] = set()
    root = source_task_id
    while True:
        if root in seen:
            raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                               "revision_of 链成环")
        seen.add(root)
        t = by_id.get(root)
        if t is None:
            raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                               f"revision_of 指向不存在的任务 {root}")
        parent = t.get("revision_of")
        if not parent:
            break
        if str(parent) not in by_id:
            raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                               f"revision_of 指向不存在的任务 {parent}")
        root = str(parent)
    children: dict[str, list[str]] = {}
    for tid, t in by_id.items():
        parent = t.get("revision_of")
        if parent:
            children.setdefault(str(parent), []).append(tid)
    family: list[str] = []
    queue = [root]
    visited: set[str] = set()
    while queue:
        cur = queue.pop(0)
        if cur in visited:
            continue
        visited.add(cur)
        family.append(cur)
        queue.extend(sorted(children.get(cur, [])))
    if source_task_id not in visited:
        family.append(source_task_id)
    return root, sorted(family), by_id


def _validate_retry_request_snapshot(store: TaskStore, task_id: str) -> None:
    rp = store.task_path(task_id, "state", "retry_request.json")
    if not rp.is_file():
        return
    try:
        req = json.loads(rp.read_text(encoding="utf-8"))
        inh = req.get("inherited_usage")
        want = str(req.get("inherited_usage_sha256") or "")
        if not isinstance(inh, Mapping) or not want:
            raise ValueError("missing")
        got = hashlib.sha256(_canon(dict(inh)).encode("utf-8")).hexdigest()
        if got != want:
            raise ValueError("digest")
    except Exception:
        raise ProductError("RETRY_SOURCE_BUDGET_UNKNOWN",
                           f"任务 {task_id} retry_request 快照非法/摘要不符") from None


_RESERVE_SESSIONS_KEY = "conservative_reserved_sessions"
_RESERVE_SECONDS_KEY = "conservative_reserved_seconds"
_LEDGER_INHERITED_SESSIONS_KEY = "ledger_inherited_sessions"
_LEDGER_INHERITED_ACTIVE_KEY = "ledger_inherited_active_seconds"
_RETRY_STOP_POLICY = "最多设计+求解+一次修复，到帽即停，不再扩额"


def _parse_conservative_reserve(inh: Any, *, require: bool,
                                missing_code: str = "BUDGET_STATE_MISSING"
                                ) -> "tuple[int, int]":
    if not isinstance(inh, Mapping):
        raise ProductError("BUDGET_STATE_INVALID",
                           "inherited_usage 非对象")
    if _RESERVE_SESSIONS_KEY not in inh or _RESERVE_SECONDS_KEY not in inh:
        if require:
            raise ProductError(
                missing_code,
                "inherited_usage 缺保守 reserve 字段（fail-closed）")
        return 0, 0
    s = inh.get(_RESERVE_SESSIONS_KEY)
    a = inh.get(_RESERVE_SECONDS_KEY)
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0
           for v in (s, a)):
        raise ProductError(
            "BUDGET_STATE_INVALID",
            "inherited_usage conservative_reserved_sessions/seconds "
            "必须为非负整数")
    return int(s), int(a)


def _retry_family_reserve(store: TaskStore, family_ids: list[str]
                          ) -> "tuple[int, int]":
    """家族已有不可变 reserve 取最大值延续（不重复叠加、不可回退释放）。"""
    rs, ra = 0, 0
    for fid in family_ids:
        rp = store.task_path(fid, "state", "retry_request.json")
        if not rp.is_file():
            continue
        try:
            req = json.loads(rp.read_text(encoding="utf-8"))
        except Exception:
            raise ProductError(
                "RETRY_SOURCE_BUDGET_UNKNOWN",
                f"家族任务 {fid} retry_request 快照损坏") from None
        inh = req.get("inherited_usage")
        try:
            s, a = _parse_conservative_reserve(inh, require=False)
        except ProductError as exc:
            raise ProductError(
                "RETRY_SOURCE_BUDGET_UNKNOWN",
                f"家族任务 {fid} reserve 字段非法：{exc.detail}") from None
        rs = max(rs, s)
        ra = max(ra, a)
    return rs, ra


def _retry_snapshot_source_usage(store: TaskStore, source_task_id: str,
                                 source_task: Mapping[str, Any]
                                 ) -> dict[str, Any]:
    """W6：递归聚合整个 retry 家族的 append-only 账本用量（含后代与 sibling）。"""
    root_id, family_ids, by_id = _retry_family(store, source_task_id)
    totals = {"sessions": 0, "active": 0.0, "repairs": 0,
              "gateway_calls": 0, "provider_requests": 0}
    for fid in family_ids:
        t = by_id[fid]
        if fid != source_task_id and t.get("state") not in (
                "delivered", "blocked", "cancelled"):
            raise ProductError(
                "RETRY_ACTIVE_EXISTS",
                f"retry 家族存在未终态任务 {fid} ({t.get('state')})")
        _validate_retry_request_snapshot(store, fid)
        own = _retry_ledger_usage(store, fid, label=f"家族任务 {fid}")
        totals["sessions"] += own["sessions"]
        totals["active"] += own["active_seconds"]
        totals["repairs"] += own["repairs"]
        totals["provider_requests"] += _retry_proxy_usage(
            store, fid, label=f"家族任务 {fid}", sessions=own["sessions"])
    active_ceil = int(math.ceil(float(totals["active"])))
    return {
        "schema": "simpraxis.product.inherited_usage.v1",
        "source_task_id": source_task_id,
        "family_root_task_id": root_id,
        "family_task_ids": sorted(family_ids),
        "sessions": int(totals["sessions"]),
        "active_seconds": active_ceil,
        "repairs": int(totals["repairs"]),
        "raw_active_seconds": round(float(totals["active"]), 2),
        "conservative_rounding": "ceil",
        "gateway_calls": int(totals["gateway_calls"]),
        "gateway_cost": "UNKNOWN",
        "provider_http_requests": int(totals["provider_requests"]),
        "usage_status": "UNKNOWN",
        "source": "append_only_session_ledger",
    }


class _RetryCreateLock:
    """W6：token 查找+创建串行化（进程内/跨进程），并发同 token 只建一个子任务。"""

    def __init__(self, store: TaskStore):
        self.lp = store.root / "state" / "retry_create.lock"
        self.fd: "int | None" = None

    def __enter__(self) -> "_RetryCreateLock":
        self.lp.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fd = os.open(self.lp, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None
        return False


def open_linked_retry(cfg: ProductConfig, source_task_id: str, *,
                      request_id: "str | None" = None,
                      reason: str = "linked-retry") -> dict[str, Any]:
    """F-retry：显式 linked retry child task（幂等 token；不改源任务）。"""
    assert_production_config(cfg)
    store = TaskStore(cfg.root)
    rid = _retry_resolve_request_id(request_id)
    with _RetryCreateLock(store):
        return _open_linked_retry_locked(cfg, store, source_task_id, rid,
                                         reason)


def _open_linked_retry_locked(cfg: ProductConfig, store: TaskStore,
                              source_task_id: str, rid: str,
                              reason: str) -> dict[str, Any]:
    existing = _retry_find_token(store, rid)
    if existing is not None:
        if existing.get("revision_of") != source_task_id:
            raise ProductError("RETRY_TOKEN_CONFLICT",
                               f"retry_request_id={rid!r} 已绑定其它源任务")
        inh_existing = None
        try:
            rp0 = store.task_path(existing["task_id"], "state",
                                  "retry_request.json")
            if rp0.is_file():
                inh_existing = json.loads(rp0.read_text(
                    encoding="utf-8")).get("inherited_usage")
        except Exception:
            inh_existing = None
        return {"status": "retry_existing", "created": False,
                "task_id": existing["task_id"],
                "revision_of": existing.get("revision_of"),
                "retry_request_id": rid,
                "state": existing["state"],
                "submission_key": existing["submission_key"],
                "inherited_usage": inh_existing,
                "retry_request_path": str(store.task_path(
                    existing["task_id"], "state", "retry_request.json"))}
    src = store.get_task(source_task_id)
    sstate = src.get("state")
    srs = src.get("result_status")
    if not (sstate == "blocked" or (sstate == "delivered" and srs == "external_blocked")):
        raise ProductError("RETRY_SOURCE_NOT_TERMINAL",
                           f"源任务须 blocked 或 delivered/external_blocked，当前 state={sstate} result_status={srs}")
    rp = store.task_path(source_task_id, "result", "result.json")
    if not rp.is_file():
        raise ProductError("RETRY_SOURCE_RESULT_MISSING", "源任务缺 result.json")
    try:
        rdoc = store.read_result(source_task_id)
        if not isinstance(rdoc, Mapping):
            raise ValueError
    except Exception:
        raise ProductError("RETRY_SOURCE_RESULT_MISSING", "源结果不可读") from None
    nowms = int(time.time() * 1000)
    holdings = store.execution_holdings(source_task_id, now_ms=nowms)
    if holdings["lease_active"] or holdings["slot_active"]:
        raise ProductError("RETRY_SOURCE_PROCESS_ACTIVE",
                           "源任务仍有活动 lease/slot，拒绝创建重试")
    lease_owner = holdings.get("lease_owner")
    if lease_owner:
        alive = ProductionWorker._owner_process_alive(lease_owner)
        if alive is not False:
            raise ProductError(
                "RETRY_SOURCE_PROCESS_ACTIVE",
                f"源任务执行进程未确认已停（owner={lease_owner},"
                f" alive={alive}），拒绝创建重试")
    unresolved = holdings["unresolved_effects"]
    if unresolved:
        raise ProductError(
            "RETRY_SOURCE_EFFECTS_UNRECONCILED",
            f"源任务存在未决副作用 {len(unresolved)} 项（含 "
            + ",".join(str(e.get("state")) for e in unresolved) + "）")
    source_digest, source_doc = _retry_source_digest(store, source_task_id, src)
    inherited = _retry_snapshot_source_usage(store, source_task_id, src)
    # 保守 reserve：配置新值 + 家族既有值取最大（不可回退释放、不重复叠加），
    # 只注入新 linked retry 的不可变快照与 Gate1 绑定 budget；旧任务/旧记录不动。
    fam_rs, fam_ra = _retry_family_reserve(
        store, list(inherited.get("family_task_ids") or []))
    rs = max(int(cfg.conservative_reserved_sessions), fam_rs)
    ra = max(int(cfg.conservative_reserved_seconds), fam_ra)
    inherited[_RESERVE_SESSIONS_KEY] = rs
    inherited[_RESERVE_SECONDS_KEY] = ra
    # 显式新配置入口：配置了保守 reserve 时，新 linked retry 使用当前
    # cfg.budget_dict（含扩额后的帽），不再沿用源任务旧 budget；未配置 reserve
    # 的普通重试仍保持原有继承语义。新帽须经新 Gate1 批准。
    budget = dict(cfg.budget_dict if (rs or ra) else
                  (src.get("budget") or cfg.budget_dict))
    budget[_RESERVE_SESSIONS_KEY] = rs
    budget[_RESERVE_SECONDS_KEY] = ra
    budget[_LEDGER_INHERITED_SESSIONS_KEY] = int(inherited["sessions"])
    budget[_LEDGER_INHERITED_ACTIVE_KEY] = int(inherited["active_seconds"])
    if rs or ra:
        budget["retry_stop_policy"] = _RETRY_STOP_POLICY
    max_s = int(budget.get("max_sessions", cfg.max_sessions))
    max_a = int(budget.get("max_active_seconds", cfg.max_active_seconds))
    max_r = int(budget.get("max_repair_rounds", cfg.max_repair_rounds))
    cons_s = int(inherited["sessions"]) + rs
    cons_a = int(inherited["active_seconds"]) + ra
    if cons_s >= max_s or cons_a >= max_a or inherited["repairs"] >= max_r:
        raise ProductError("RETRY_BUDGET_EXHAUSTED",
                           f"保守累计已耗超出总帽：sessions={cons_s}/{max_s} "
                           f"active={cons_a}/{max_a} repairs={inherited['repairs']}/{max_r}")
    submission_key = (
        f"retry:{source_task_id}:revision_of={source_task_id}:"
        f"src={source_digest}:request={rid}")
    new_env = {
        "mode": "production", "run_mode": "production", "containers": 1,
        "revision_of": source_task_id,
        "retry_request_id": rid,
        "resolved_source_digest": source_digest,
    }
    task, created = store.create_task(
        submission_key=submission_key,
        statement=str(src.get("statement") or ""),
        track=src.get("track"), question_no=src.get("question_no"),
        toolchain=src.get("toolchain"), title=str(src.get("title") or ""),
        bank_path=str(src.get("bank_path") or ""),
        bank_sha256=str(src.get("bank_sha256") or ""),
        bank_version=str(src.get("bank_version") or ""),
        question_snapshot=src.get("question_snapshot"),
        budget=budget, environment=new_env,
        external_contact_scope=list(src.get("external_contact_scope") or []),
        media_scope=list(src.get("media_scope") or []),
        revision_of=source_task_id)
    ntid = task["task_id"]
    state_p = store.task_path(ntid, "state", "live_service_state.json")
    if not state_p.is_file():
        _write_json(state_p, {
            "schema": "simpraxis.product.live_service_state.v1",
            "task_id": ntid,
            "engine_version": _git_head(Path(__file__).resolve().parents[2]),
            "sessions": [], "solve_attempts": 0, "repairs_used": 0,
            "active_seconds": 0.0, "start_task_bytes": 0,
            "created_utc": now_iso(),
            "revision_of": source_task_id,
            "retry_request_id": rid,
            "inherited_usage": inherited,
        })
    # W6：为新建 retry 子任务建立可信空会话账 genesis（无会话，可被家族
    # 实时预算与只读验链读取；后续会话由 SessionMeter 追加）。
    ledger_p = store.task_path(ntid, "state", "sessions.jsonl")
    if not ledger_p.is_file():
        ledger_p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        ledger_p.write_text("", encoding="utf-8")
        try:
            ledger_p.chmod(0o600)
        except OSError:
            pass
        head_p = ledger_p.with_name(ledger_p.name + ".head.json")
        if not head_p.is_file():
            head_p.write_text(json.dumps({
                "count": 0, "head_sha256": "0" * 64}, sort_keys=True) + "\n",
                encoding="utf-8")
            try:
                head_p.chmod(0o600)
            except OSError:
                pass
    req_p = store.task_path(ntid, "state", "retry_request.json")
    if not req_p.is_file():
        _write_json(req_p, {
            "schema": "simpraxis.product.retry_request.v1",
            "source_task_id": source_task_id,
            "retry_request_id": rid,
            "submission_key": submission_key,
            "resolved_source_digest": source_digest,
            "resolved_source": source_doc,
            "inherited_usage_sha256": hashlib.sha256(
                _canon(inherited).encode("utf-8")).hexdigest(),
            "inherited_usage": inherited,
            "reason": str(reason or ""),
            "created_utc": now_iso(),
        })
    fresh = store.get_task(ntid)
    return {"status": "retry_created" if created else "retry_existing",
            "created": bool(created), "task_id": ntid,
            "revision_of": source_task_id, "retry_request_id": rid,
            "state": fresh["state"], "submission_key": submission_key,
            "resolved_source_digest": source_digest,
            "inherited_usage": inherited,
            "retry_request_path": str(req_p)}
