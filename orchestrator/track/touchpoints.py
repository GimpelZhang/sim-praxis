"""Track 触点指令（actor 面子；与 S1/S2d 同样的「brief + request.json + response.json」契约）。

Track 1（工程）：plan_install / work_session / diagnose_repair / write_pack
Track 2（问答）：decompose_question / write_answer

**硬约束（写进每条指令）**：
* 一切安装/运行都在**任务容器内**（``image=sim-praxis/track-base:1``，容器内
  ``runner`` 有免密 sudo）；不得改宿主、不得读宿主 ``~/access`` 或凭据。
* 证据必须落盘为**原始产物**（日志/telemetry/视频），``response.json`` 只写
  指针与摘要；宿主会复算 sha 并核对数值，自述不算证据。
* 不得写入 KB、不得 push；交付件由宿主打包（``assemble_pack.py``）。
"""
from __future__ import annotations

TOUCHPOINT_INSTRUCTIONS_TRACK = {
    "plan_install": (
        "任务：你是 Track 1 工程复现的执行者（fresh 会话）。目标：在**任务容器**里规划并完成\n"
        "官方入门样例所需环境的安装。\n"
        "工作方式：你**已经在任务容器内**（Ubuntu 22.04，用户 runner 有免密 sudo，网络可用）。"
        "直接用 `sudo apt-get ...` / `pip install ...` 安装；不要试图再起容器。\n"
        "必须：① 记录实际执行的安装命令与版本到 `artifacts/install_log.txt`（含命令退出码）；\n"
        "② 在 `response.json` 写 {\"ok\": true|false, \"engine_version\": \"...\", "
        "\"notes\": \"...\", \"install_log\": \"artifacts/install_log.txt\"}；\n"
        "③ 不得修改宿主 venv/系统包；不得访问 ~/access、~/.bashrc。\n"
        "若安装需要账号/许可，停止并在 response.json 写 ok=false 与原因（不得自行注册）。"),
    "work_session": (
        "任务：运行官方入门样例，产生**真实步进**与**功能指标**证据。\n"
        "要求：① 在任务容器里跑；至少记录能证明真实步进的原始日志（step/iteration 计数、\n"
        "仿真时间或物理状态序列）；② 功能指标写入 `artifacts/official_sample/report.json`：\n"
        "{\"entry\": \"<脚本>\", \"exit_code\": 0, \"steps\": <int>, \"metrics\": {<name>: <number>},\n"
        "（Gazebo 题：metrics 必须含 box_z_final、box_x_final、sim_time_s 三个键，单位 m/s）\n"
        " \"raw_logs\": [{\"path\": \"<相对路径>\", \"sha256\": \"<64 hex>\"}]}；\n"
        "③ 原始日志必须真实落盘（宿主会复算 sha 并核对 steps 与日志一致）；伪造/只有编译通过\n"
        "一律会被拒。④ 失败时把 stderr 落盘并在 response.json 写 ok=false 与首失败点。"),
    "diagnose_repair": (
        "任务：上一轮验收失败（request.json 含 reasons 与 detail）。请**定位首失败点**并在容器内\n"
        "修复后重跑官方样例。禁止：改验收口径、伪造日志、跳过隐藏变体。\n"
        "把修复动作写 `artifacts/repair_<attempt>.md`，重跑证据仍落 `artifacts/official_sample/`。"),
    "write_pack": (
        "任务：把本轮可复现材料整理成**复现包目录** `pack/`（宿主随后生成 manifest 并复验）：\n"
        "至少含 README.md（安装/运行/产物说明 + 环境版本）、`run_sample.py`（能一键重跑官方样例）、\n"
        "以及所需的 world/config 文件；不得包含凭据、宿主绝对路径或 >10MB 文件。\n"
        "response.json 写 {\"ok\": true, \"pack_dir\": \"pack\", \"files\": [...]}。"),
    "decompose_question": (
        "任务：阅读 request.json 的题面（Track 2 工程题），产出：\n"
        "① `subquestions`：题面逐个子问（id + 原文要点）；② `claims`：**最多 3 条**可检验主张，\n"
        "每条 {id, statement, proposition, metric}：proposition ∈ {increase_gt, decrease_gt, "
        "equivalent, abs_gt}（量级/方向未知用 abs_gt）；**metric 必须逐字取自** "
        "{\"peak_touch_force_n\"（跌落冲击的触点力峰值 N）, "
        "\"steady_force_rel_error\"（稳态法向力相对 m·g 的相对误差）}——本机只有这两个实证面，"
        "其余主张如实写边界；③ 方案骨架。不要长篇推演。\n"
        "只写 response.json，不写代码。不得声称做过任何实验。"),
    "write_answer": (
        "任务：根据 request.json 的宿主实证结果（claims 的 host 判词与 evidence、被剔除主张、\n"
        "子问清单）写答案报告 `report.md`：\n"
        "① 逐子问回答（可引用实证或说明边界）；② 每条主张：结论 + 证据指针（不复制数值口径，\n"
        "数值以宿主为准）；③ 边界节：明确列出未做/不可做的部分与原因；**凡宿主判词为\n"
        "INCONCLUSIVE 的主张，其 id（见 request.json claims[].id）必须逐字出现在 boundaries\n"
        "文本中**（验收按此字面检查，缺 id 即拒）。\n"
        "response.json 写 {\"ok\": true, \"subquestions\": [{id, answered, answer_ref, "
        "boundary_reason}], "
        "\"boundaries\": \"<文本>\"}。不得编造未提供的证据。"),
}

SUPPORTED_TRACK_TOUCHPOINTS = tuple(TOUCHPOINT_INSTRUCTIONS_TRACK)
