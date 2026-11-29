"""pytest 收集前引导。

litellm==1.99.4 在 Python 3.10 下的打包疏漏（NotRequired 急切导入，详见
orchestrator/gateway/__init__.py 的锁版本内修垫片）：测试模块在文件顶部直接
`from litellm.exceptions import ...`，早于对 orchestrator.gateway 的导入，
故在 conftest 阶段先导入本包，确保 typing 垫片在任何 litellm 导入前生效。
"""
import os

import pytest

import orchestrator.gateway  # noqa: F401  # 副作用：安装 py3.10 typing 兼容垫片


@pytest.fixture(autouse=True)
def _hermetic_phase2_quota_root(tmp_path, monkeypatch):
    """默认把 Phase 2 台账根重定向到本测试专属临时目录（全仓 hermetic）。

    为何隔离：Task0 起 quota ledger/批次凭据路径只认 SIMPRAXIS_PHASE2_ROOT
    （orchestrator/common/runtime_paths.py），而 source scripts/00_env.sh 后
    shell 已导出真实账根 /mnt/artifacts/simpraxis/phase2；早期 milestone1
    测试只重定向 SIMPRAXIS_PHASE1_ROOT，若不兜底会把 write_approval 凭据与
    preflight_blocked 审计行写穿真账（2026-10-17 QA 第 1 轮实证：固定
    batch_id 凭据首跑落真账、重跑即「批次凭据已存在，禁止覆盖」）。

    与测试体内 setenv/delenv 的优先级：本夹具与测试函数共用同一个
    function-scoped monkeypatch 实例，夹具先设默认值，测试体内自行
    monkeypatch.setenv("SIMPRAXIS_PHASE2_ROOT", ...) 直接覆盖、delenv 则按
    缺省回退语义生效（撤销时 LIFO 统一还原到 shell 原值）。

    付费例外：SIMPRAXIS_ALLOW_PAID=1 表示显式授权的真实付费批次（test_04
    双守卫），实呼必须落真实账——检测到该变量时夹具完全不动 env。
    """
    if os.environ.get("SIMPRAXIS_ALLOW_PAID") == "1":
        yield
        return
    monkeypatch.setenv("SIMPRAXIS_PHASE2_ROOT",
                       str(tmp_path / "_phase2_hermetic"))
    yield


@pytest.fixture(autouse=True)
def _hermetic_rsi_r0_env():
    """RSI-R0 路径 env 全量快照/还原（评审 MINOR-7：跨测试状态泄漏）。

    ``R0Runner._bind_campaign`` 会把 campaign 落成**进程级** env（这是 CLI 的正确
    行为：路径解析必须只有一个真值）。但测试里它会在函数返回后留下
    ``SIMPRAXIS_RSI_R0_ROOT/CAMPAIGN``，而各用例的 fixture 只"还原到进入时的值"，
    于是 A 用例的 campaign 会漏进 B 用例 —— 实测 ``-k rsi_r0`` 三次运行的失败
    集合各不相同（1/2/3 个）。这里按前缀整体还原，谁也别想漏出去。
    """
    prefix = "SIMPRAXIS_RSI_R0"
    saved = {k: v for k, v in os.environ.items() if k.startswith(prefix)}
    yield
    for key in [k for k in os.environ if k.startswith(prefix)]:
        del os.environ[key]
    os.environ.update(saved)


def pytest_configure(config):
    # Phase 1：真实付费/真实飞书事件测试打 paid 标记，裸跑 pytest 时函数体内自行 skip
    # （需显式 SIMPRAXIS_ALLOW_PAID=1 才触网）；不新增 pytest.ini/setup.cfg/pyproject.toml。
    config.addinivalue_line("markers", "paid: 真实付费/真实飞书，需显式批准（SIMPRAXIS_ALLOW_PAID=1）")
    # Task0b：读活 KB 仓/活数据层的测试打 kb_integration 标记，与 paid 同构——
    # 裸跑自行 skip，需显式 SIMPRAXIS_KB_INTEGRATION=1 且活 KB 在场才执行（非放水）。
    config.addinivalue_line("markers", "kb_integration: 活 KB 仓/活数据层测试，需显式开关（SIMPRAXIS_KB_INTEGRATION=1）")
    # Phase 2.5 Task1：读活账本（phase1/phase2/phase25 三账）的集成测试，
    # 裸跑自行 skip，需显式 SIMPRAXIS_LEDGER_INTEGRATION=1 才执行。
    config.addinivalue_line("markers", "ledger_integration: 需要活账本（phase1/phase2/phase25 三账）的集成测试，裸跑默认 deselect")
    # Phase 2.5 Task4 返修（M2/M3/M4）：真起兄弟容器的集成测试，与
    # kb_integration 同构——裸跑自行 skip，需显式 SIMPRAXIS_DOCKER_INTEGRATION=1
    # 且本机 docker daemon 在场才执行（非放水；Task 5 首次付费前必须真跑录证）。
    config.addinivalue_line("markers", "docker_integration: 真 docker 兄弟容器测试，需显式开关（SIMPRAXIS_DOCKER_INTEGRATION=1）")
    # Phase 2.7 Task0（C-4）：真容器内测试打 container 标记，裸跑**收集期 deselect**
    # （不是 skip——硬规则 7 禁止 skip；也不新增第三条 -m 排除，否则 CLAUDE.md 的
    # 两排除收尾命令就不再逐字一致）。
    config.addinivalue_line("markers", "container: 真容器内测试，需显式开关（SIMPRAXIS_CONTAINER=1）")
    # Phase 2.7 Task7（锁内适配 3）：里程碑验收套读的是**已落盘的收尾证据**
    # （冷跑日志与 json、证据包、三签、机判件、活账/活库），在证据建成之前
    # 必然红。它与 container 同构：裸跑收集期 deselect，需显式
    # SIMPRAXIS_MILESTONE_CLOSEOUT=1 才执行——这样 CLAUDE.md 的两排除收尾
    # 命令仍是**逐字**的（冷跑里不出现 --ignore 这类「少收一条」的口子），
    # 而验收套在自己的车道里带日志留证。
    config.addinivalue_line("markers", "milestone_closeout: 里程碑收尾验收套（读已落盘证据），需显式开关（SIMPRAXIS_MILESTONE_CLOSEOUT=1）")


def pytest_collection_modifyitems(config, items):
    """container / milestone_closeout / kb_integration 裸跑 deselect（非 skip）。

    保持 CLAUDE.md 收尾命令仍只有两排除项（``-k "not test_04" -m "not paid"``）：
    那些只能靠额外 ``-m "not kb_integration"`` 才不跑的用例，若只在体内
    ``require_kb_integration()`` 自 skip，会先被**真实收集**——一旦漏写守卫
    （评审 L5-01：5 个用例标记了 kb_integration 却不自 skip），裸跑就会
    ``docker image inspect``、读活数据层、跑 ``check_solutions.py``，无数据的
    机器上变假失败。这里与 container 同构，在收集期一次性 deselect，需显式
    ``SIMPRAXIS_KB_INTEGRATION=1`` 才收集（体内 require_kb_integration 仍在场，
    负责「活 KB/数据层缺失」的二次 skip）。
    """
    gates = {
        "container": os.environ.get("SIMPRAXIS_CONTAINER") == "1",
        "milestone_closeout":
            os.environ.get("SIMPRAXIS_MILESTONE_CLOSEOUT") == "1",
        "kb_integration":
            os.environ.get("SIMPRAXIS_KB_INTEGRATION") == "1",
    }
    gated = {name for name, enabled in gates.items() if not enabled}
    if not gated:
        return
    keep, drop = [], []
    for it in items:
        if any(it.get_closest_marker(name) for name in gated):
            drop.append(it)
        else:
            keep.append(it)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
