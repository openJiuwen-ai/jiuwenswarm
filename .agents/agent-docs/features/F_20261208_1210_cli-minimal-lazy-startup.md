---
id: F_20261208_1210_cli-minimal-lazy-startup
title: Process CLI 极简模式与启动依赖按需加载
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/channels/process_cli
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents/harness/common/rails/interrupt
  - jiuwenswarm/agents/harness/code/rails
files:
  - jiuwenswarm/channels/process_cli/commands.py
  - jiuwenswarm/channels/process_cli/display_context.py
  - jiuwenswarm/channels/process_cli/main.py
  - jiuwenswarm/channels/process_cli/repl.py
  - jiuwenswarm/server/runtime/agent_adapter/model_context_config.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/prompt_context.py
  - jiuwenswarm/server/runtime/agent_manager.py
  - jiuwenswarm/runtime/plan.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/resume_protocol.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/agents/harness/code/rails/__init__.py
designs: []
design_note: 用户明确要求联合优化、验证并适配 0.2.10/develop；本次复用已有 MinimalAdapter，调整 CLI 入口和导入边界，不新增运行时架构。
---

# Process CLI 极简模式与启动依赖按需加载

## 关联依据和范围

2026-12-08 的明确开发任务：缩短命令输入到 Agent 回复的时间，同时优化“注册后依赖加载与初始化”和 CLI 极简模式入口。
现行入口契约见 [Process CLI 模式](../../../docs/zh/Process_CLI_Model.md)，对应英文文档同步维护。
本记录描述本次 Swarm 实施，不替代 Core 的 Harness/Rail 契约。未修改 Core、第三方依赖版本或锁文件。

## 实际实现和决定

1. 非交互 `--mode minimal` 和交互 `/mode minimal` 复用已有 MinimalAdapter；参数补全包含 minimal，工作环境为 code，`/plan` 在 Minimal 下明确拒绝。保留现有 code.normal 默认值和模式名称规范化；不生成 minimal.normal。
2. 将原 Deep 模块中的模型上下文、tokenizer 和 KV affinity 配置函数原样移入 `model_context_config.py`。Minimal 调用共享配置模块，避免为了配置加载完整 Deep 适配器及其 Team/Code 依赖。Deep 保留原函数名的真实对象别名，已有 Code/Work 调用继续有效。压缩、模型切换和 tokenizer 选择逻辑保留。
3. 将恢复请求的纯分类函数及演化审批常量移入 `resume_protocol.py`，让 Runtime、AgentManager、prompt context 和 Facade 判断请求时不用加载权限 Rail 实现和审批 UI 辅助模块。旧位置保留真实对象别名；Gateway 新协议和旧 skill evolution interrupt transport 判定保持原样。
4. `interrupt_helpers.py` 按首次使用导入计划审批和 CUA 展示辅助函数；Code rails 包按首次访问加载真实类。导入成功后缓存实际对象，支持旧模块显式导入、类身份、可发现性及未知属性的 AttributeError，不缓存失败或吞掉异常。

选择按功能需要加载，而非后台预热：不增加竞态任务，也不把导入搬到首次工具调用之前的无条件路径。Minimal 仍正常构建权限控制、上下文压缩、事件和持久化设施，并通过实际 Runner、DeepAgent 和 Model 执行。

## 验证方法

基线分别固定 releases/0.2.10 `9d2c3b48bdacd3973812609dc7581ee4e888f338` 和 develop `b897df94addf6b59c023741b6cb92a674acb0416`。
使用 `uv sync --frozen --no-dev --no-install-project` 得到各自锁定依赖，再构建和安装 WHL。Core 分别为 `405f42082e971f22eaa0dce205c5a25693e28dcc` 和 `786194219701c7947e82c0cd449bb9f20d690bd2`。

- 导入边界回归启动独立 Python 进程，在目标模块加载前设置阻断器，验证 AgentManager 不加载完整 interrupt helpers，Minimal 上下文配置不加载 Work/Code/CUA/Code planning 模块。
- 现有 CLI、上下文、审批转换、Minimal 实际 SDK/工具/权限恢复测试使用 `pytest -q -o addopts= -o log_cli=false --asyncio-mode=auto`。清空 addopts 时显式保留项目的 asyncio auto 设置。
- 性能对照使用安装的 WHL。CLI-only 对照仅修改基线 WHL 的四个 CLI 文件并更新 RECORD；其 Runtime/Agent 导入保留基线。这样与联合候选的 Minimal 对照能单独衡量导入优化。普通模式作为联合变化前后的参照。
- 命令启动前在父进程记录 perf_counter_ns；sitecustomize 仅安装探针，不提前导入产品模块。在原始注册日志调用、Runtime.start、Agent 装配、Model.stream、实际 HTTP 和 CLI 输出记录单调时钟。五阶段首尾衔接，不重复累加嵌套 spans。
- 本地 OpenAI 兼容 HTTP/SSE 服务返回固定正文，通过实际 CLI → Runtime → Agent → Model → HTTP 路径执行；该服务是可控模型对照，不是真实远端大模型。新进程交错顺序采样、预热单列，并另做无探针核对；系统文件缓存保持自然状态。

## 实际结果

- 固定基线上的上下文、审批转换和导入边界：106 passed。
- 完整 CLI 加 Minimal/权限/恢复回归：1115 passed，2 skipped。

本分支安装 WHL 的本地 HTTP/SSE 对照，单位秒，保留全部样本：

| 对照 | 模式 | n | 解释器/核心 | 注册 | 注册后依赖 | Runner/扩展 | Agent→派发 | 派发累计 | CLI 回复均值 | CLI 回复中位数 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| cli-only | code.normal | 3 | 1.185 | 4.135 | 2.945 | 0.484 | 4.632 | 13.381 | 14.414 | 14.634 |
| cli-only | minimal | 5 | 1.368 | 4.204 | 3.413 | 0.513 | 2.762 | 12.261 | 13.074 | 11.431 |
| joint | code.normal | 3 | 1.087 | 3.652 | 0.502 | 1.606 | 5.700 | 12.547 | 13.586 | 13.063 |
| joint | minimal | 5 | 1.381 | 4.625 | 0.589 | 1.766 | 2.974 | 11.335 | 12.193 | 10.606 |

仅比较 Minimal，注册后阶段 3.413→0.589 秒，派发累计 12.261→11.335 秒，CLI 回复均值 13.074→12.193 秒。普通模式到联合 Minimal 的 CLI 回复均值为 14.414→12.193 秒。延迟后仍被需要的依赖成本保留在 Runner/Agent 阶段。

无探针核对每组仅一次：release 的 CLI-only/Joint Minimal 为 11.578/13.001 秒，develop 为 9.188/9.415 秒；这两组单次结果均未证明额外按需导入提速。importtime、预热和实模型结果均单列，未混入上表。预热中出现 72–83 秒样本，原始记录保留，不用于这批缓存自然预热后的主表。

- 安装包实际远端模型 `release-joint-minimal-real-direct-no-proxy`：进程退出 0，收到回复 20.653 秒。
- 安装包实际远端模型 `release-joint-minimal-real-read-file-plain-retry`：进程退出 0，收到回复 15.068 秒。
- read_file 实模型验证：随机内容未写入提示词，独立文件内容与最终回复逐字一致，并观察到实际工具调用。
- 实模型首轮继承代理时超时；独立 HTTPX 继承代理也超时，禁用代理继承后收到 HTTP 200。成功验证仅在子进程移除 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY，max_tokens=256、temperature=0，未改系统环境。
- 另一次 release 读文件在工具返回后，第二次模型请求超时；保留失败，未确定归因。release 无探针重试和 CLI-only 基线对照均成功，develop 带探针的完整读文件也成功。
- 两个安装包的真实 PTY 均通过 Work→Minimal、/plan on 拒绝和退出 0；该交互检查不调用模型。
- 对目标分支 `6b4125dbe66c400479a63844fe202b1b40c0634a` 的真实合并结果回归：1221 passed, 2 skipped in 206.40s (0:03:26)；无文本冲突。

候选与安装包逐个核对 Python 文件：release 1827 个、develop 1949 个全部一致；各自对照依赖版本分别 273/274 个一致，CLI-only 相对原 WHL 的有效代码差异严格为四个 CLI 文件。所有 Joint Minimal 的首次 Model.stream 快照均不含完整 Deep/Code 适配器、Code planning rail 和 CUA approval rail。

## 边界和遗留

- 连接器/解析器的 Core 注册链未在本次修改。仍需使用的 Core import、Runner、扩展、权限和上下文压缩不会因 Minimal 被移除。
- “注册后依赖加载与初始化”是最后注册日志到 Runtime.start 之间的经过时间，包含该窗口中的依赖加载，不是 lint 检查。延迟后若某模块在 Agent 装配阶段仍被需要，其成本仍计入命令到 Model 派发和回复的总耗时。
- Windows/Python 3.11.15，隔离 home/config/data 并使用既有 `JIUWENSWARM_DATA_LAYOUT=legacy`；未验证默认 profile 迁移、Linux/macOS、Web/TUI 外观、前端构建和完整远端 CI。
- 性能数字仅适用于所列硬件、依赖和样本；真实模型网络与生成时间单列，不把一次实模型成功解释为稳定 P95 或生产环境保证。

## 资料同步和交付判断

更新中英文 Process CLI 使用文档；增加导入边界回归，并继续运行现有行为回归。未新增公共 Runtime/E2A 协议或更改权限授权规则。
索引由 sync_documents.py 更新，仅纳入本次记录；证据目录保留版本、安装包哈希、逐次打点日志与测量脚本，配置中的真实凭据不进入 PR。

## 2026-12-08 后续复核与修复

复核发现两处需要修正的行为：审批模块改为延迟加载后，Work 计划审批及 Work/Code 共用 CUA 审批的 builder 会捕获导入异常并返回 None，装配器因此可以跳过审批 rail；另外，冷进程中的 `from interrupt_helpers import *` 缺失七个延迟导出名称。前述正常路径测试不能覆盖这两种故障或兼容场景。

本次删除两个审批 builder 的异常吞咽，让导入和初始化失败直接中止对应装配，异常保留原始类型及上下文；Cron 的 CUA 提前返回 None 保持原样。不新增基于 CUA 开关的装配分支，正常挂载位置和配置读取时机保持原样。为 interrupt helpers 显式声明原有 49 个通配导出名称，包括旧的重导出；普通导入仍保持延迟加载，显式请求或通配请求取得真实对象，失败不缓存。

影响范围是共享后端消费者，适用于使用相同 builder/helper 的 CLI、Web、TUI 等渠道。CLI 的 Minimal 模式参数接入仅影响 CLI。常驻 Worker 仍在 `preload_shared_execution_code` 预加载 Deep，不能将进程式 CLI 的导入收益直接推广到其他渠道或每次请求。

- 修复后的导入边界、CUA 审批、Cron 和必需 rail 组合回归：101 passed。
- 重新构建、安装 WHL 后，两个版本各自的冷通配导出集合与原基线 49 个名称完全一致；七个延迟名称保持真实对象身份，重复通配导出稳定，普通 import 不加载计划/CUA 审批模块。
- 安装 WHL 的故障注入：两类审批模块的导入失败和初始化失败均终止实际 rail 装配，解除故障后重试成功；Cron CUA 跳过保持有效。该验证不执行桌面操作。
- 修复后的 CLI、Minimal SDK/权限/恢复及共享 AgentServer/上下文/审批消费者回归：1484 passed，2 skipped。
- 两个版本共 8 次安装包实际 CLI 场景全部通过：Work 缺失计划或 CUA 审批、Code 缺失 CUA 审批均退出 1，服务端收到 0 次模型请求；同时阻断两类审批模块时，Minimal 正常请求并输出回复。模型服务为本地可控 HTTP/SSE，不是远端大模型。

此前性能表保留为修复前那一版候选的历史采样；本轮修复后的验证单列，不能将历史采样直接当作新包的测量。


### 修复后最终复验记录

对已拉取目标分支 `2913f5da4696041219af479930a48dbb8ae889a4` 的实际合并结果回归：1484 passed, 2 skipped in 230.81s (0:03:50)；无文本冲突，依赖声明及锁文件与固定基线一致。合并预览后仅补充文档验证记录，修复的 Python 代码及回归用例保持不变。

测试进程全部退出后，串行运行安装 WHL 的正常 CLI → Runtime → Agent → Model → 本地 HTTP/SSE 链路：

| 模式 | 探针 | 命令到 CLI 回复 s |
| --- | --- | --- |
| minimal | 打点 | 8.990 |
| code.normal | 打点 | 10.070 |
| minimal | 无探针 | 8.008 |

每格仅 1 次冒烟，用于确认修复后正常回复和导入边界，不能证明稳定提速或 P95。打点 Minimal 的首次模型请求前仍未加载完整 Deep/Code 适配器、Code planning、计划审批及 CUA 审批模块。新包的五阶段原始打点与无探针结果单列保存；既有历史 A/B 表不混入新样本。未做 Web/TUI/IM 完整联调或远端 CI 验收。
