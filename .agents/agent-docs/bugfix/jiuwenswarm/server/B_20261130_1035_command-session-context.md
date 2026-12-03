---
id: B_20261130_1035_command-session-context
title: server.run_command 未传递会话目录和模型快照
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
designs: []
design_note: 按现有会话查询和命令事件契约修复入口资料采集，无独立设计变更。
modules:
  - jiuwenswarm/server/runtime/commands
  - jiuwenswarm/extensions_v2
files:
  - jiuwenswarm/server/runtime/commands/adapter_commands.py
  - tests/unit_tests/extensions_v2/test_server_run_command_adapter.py
  - jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md
  - jiuwenswarm/extensions_v2/docs/features/F_30_server-run-command.md
  - pyproject.toml
  - uv.lock
---

# server.run_command 未传递会话目录和模型快照

## 现象与影响

[Issue #7360](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7360) 报告 0.2.10-1127 Windows 安装版中，原探针包通过 `/mock-ops-sess` 调用 cwd/model/messages，前两项为 null。附件日志第 6 行是新会话且 projectDir 为空；第 23 行 messages 包含本轮用户消息，不能证明历史丢失。原包直接调用三个 Ops，仅做 JSON 结构转换，没有空值兜底或历史过滤。

## 关联契约、根因与修复决策

当前契约见 [命令事件 CMD-01/CMD-11](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md)、[目录查询](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_03_session-workspace-ops.md) 和 [模型查询](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_04_session-model-ops.md)。本次完善已有命令入口，不改变事件字段或 Ops 返回类型。

旧入口创建了 SessionContext，但只读取 `_project_dir`，没有保留请求已采集的上下文，也没有传入当前 Agent 的模型快照。命令在正常模型/运行时准备之前即可短路返回，因此模型查询只能回看保存信息；目录查询遗漏实际 cwd，projectless 场景尤为明显。

修复优先保留本次请求的绑定；未采集的目录字段只从相同 session 的工作区快照、已准备的权限工作区和 Agent 目录配置获取。cwd 与项目根分开，projectless 不生成虚假项目根。异会话和外部 Harness 的 Agent 资料不被借用。模型快照只采用确认应用到当前会话的 `_active_request_model`；没有运行时模型资料时继续沿用原有保存信息查询，确实未知时仍为 null。

没有把整套运行时准备或模型解析前移到命令入口：这会令只读命令引入模型初始化等额外副作用。没有使用 Core 的 ambient cwd 或进程 cwd 作兜底：它们不能证明属于目标会话。

## 回归证据与适用范围

### 初版证据

- 比较基线：develop `f9f759055f586ab2e4ace8b47622078ed44e5284`；releases/0.2.10 `79d0d6b210589c56521e4cee55c8d7ce35d97998`。候选为本次两个分支的修复差异。
- Windows / Python 3.12.10；按各分支锁定源码执行。Develop 的 Core/Gateway 为 `4f6a92b4` / `463c4dcf`；0.2.10 为 `76b5a0a6` / `5634c2b0`，未修改依赖锁。
- 两分支分别运行命令事件、命令适配、七项查询事件、模型查询、原生命令边界和 projectless 工作区六个测试文件，各 214 项通过。新增 7 项回归在原入口模块上均因目标断言失败，无 setup 错误。
- 原包 SHA256：`45cd27baea95ba01d42799a5a019fa848d018f216b4153587ff60f653bf42702`。原样安装，经真实 DeepAdapter 命令方法、EventBus、Ops 和持久化历史，两分支各完成修复前后 6 组对照：首次命令、项目 cwd、projectless cwd、请求快照、既有历史和未知模型。修复后返回本会话目录与已配置模型，历史保持完整，未知模型仍为 null。
- 定向命令：`python -m pytest tests/unit_tests/extensions_v2/test_server_run_command.py tests/unit_tests/extensions_v2/test_server_run_command_adapter.py tests/unit_tests/extensions_v2/test_session_query_events.py tests/unit_tests/extensions_v2/test_session_model_ops.py tests/unit_tests/agentserver/test_evolve_command_edges.py tests/unit_tests/agentserver/test_projectless_agent_workspace.py -q -o addopts= --asyncio-mode=auto`。
- 原包验证使用受控的已有 Agent 配置和工作区，不调用模型 API；未重放原 Windows 服务包、Gateway/Front/Worker 跨进程链路或浏览器操作。不能把本地回归结果等同远端 CI 或原安装包完整验收。

### 2026-11-30：!11268 评审修订

- 评审指出构建期默认模型可能覆盖已保存选择，实测成立。基线 `7b33d5c803740fdb7d663e3616b3cb9554d676a6` 上，Agent 尚未跑回合且保存名称为 B 时，原入口返回构建默认 A；保存信息只有模型 ID 时也错误返回 A。现改为只读取 `_apply_model_to_react_agent` 成功路径写入的 `_active_request_model`。未应用时不注入快照，保存名称返回 B、只有 ID 或无资料时返回 null；确认应用后返回实际模型，请求绑定的快照继续优先。
- !11268 本轮同时统一会话身份归一化：沿用 `_session_adapter_key` 比较 owner/target，并把规范化后的身份交给原生 continuation。工作区 getter 采用可调用性检查，缺失时只读取其余已有事实。
- 相对 `_project_dir` 继续返回未知，不按进程 cwd 展开；这是 CMD-11 的既有事实来源边界，补回归固定该行为，没有修改为进程目录兜底。
- 评审前新增的 6 个目标用例全部失败：2 个保存模型优先级、3 个归一化身份、1 个 getter 缺失；均因目标断言或预期缺失方法失败，无 setup 错误。本轮最终六个相关测试文件共 223 项通过，包括真实原生模型应用路径和原生 continuation 的身份验证。
- 原始 ZIP 未改动，本轮补充修订前后各 5 组真实 DeepAdapter/EventBus/Ops/持久化历史对照：保存名称、保存 ID、无保存信息、原生应用模型、请求模型覆盖。验证继续使用受控 Agent 资源，无外部模型 API 或完整进程链重放。
- 本节是 !11268 的后续修订和本轮实际结果；上方两分支各 214 项及原包各 6 组属于初版历史证据，不作为另一分支已同步本次评审修改的证明。

### 2026-11-30：develop 补齐已合入 0.2.10 的评审修订

- 合入后核验发现，develop `ddf05e5e` 的入口仍与 !11266 初版一致；原包 8 组统一验收中 3 组模型优先级失败，共用的 6 个评审回归也全部失败。0.2.10 的 !11268 已包含完整修订，这说明两个 PR 均已合入不足以证明两个分支行为一致。
- 本次将 !11268 的评审提交 `9b78785c4` 补入 develop，并跟进到上游基线 `f38d1220bca16c3afad63a44d65825955c14704d`。命令入口和测试内容与已验证的评审修订保持一致，依赖仍为 develop 锁定的 Core `4f6a92b4` / Gateway `463c4dcf`。
- Windows / Python 3.12.10 下重新执行上述六个测试文件，223 项通过。用户原始 ZIP 保持同一 SHA256，经真实 DeepAdapter/EventBus/Ops/历史入口执行 8 组受控验收全部通过：首次未应用模型、保存名称、保存 ID、已应用模型、请求覆盖、项目 cwd、projectless cwd、已有历史。此前错误返回构建默认 A 的保存选择场景已恢复为保存名称 B 或合法的未知值。
- 本轮只提交 develop 的补齐，不改 0.2.10；验证边界继续为锁定源码和受控 Agent 资源，未重放原安装版或完整进程链。Issue #7360 保持开启，不使用自动关闭关联。

### 2026-12-03：额外空 chat.final 的独立收尾问题

- 同请求的额外空 final 来自内部结束标记携带 `execution_id` 后漏过 Gateway 过滤，原 2026-11-27 日志已存在。Gateway 根因、协议约束及回归维护在 [agent-gateway !555](https://gitcode.com/openJiuwen/agent-gateway/merge_requests/555)，与上文命令上下文取值修复分别归因。
- Gateway !555 已通过 squash 提交 `243086d92e659a5ee34a57fa0466694460e38346` 合入官方 develop，正式合入点为 `6426e3b93cb7b5dd9550b53b40906e9d9f950e3d`。其中包含评审补齐的 push 完成标记与取消指令区分、WeChat 缓冲区标记兼容。
- 母仓基于最新 develop `fa32e12d2840349e7ebad69f39359ce87eee338b` 更新普通依赖、Harmony extra 和 uv source 三处声明，统一固定官方 `openJiuwen/agent-gateway` 的正式合入提交，并重新生成 `uv.lock`。Core `a3153f529f70af16ec3576f2a289a3845f28dce3` 与协议 `15146004031aa4b8328b944491d6c3b8473bcfea` 沿用该基线，不保留个人 fork 生产依赖。
- 锁文件同步 Gateway 的上游依赖元数据，包括取消已被上游移除的直接 `h11` 声明；其他依赖版本不随此次更新升级。
- 早期候选记录：develop `ff079ac0` / Gateway `2eff764b` 的 frozen 环境曾有四个下游文件 342 项通过，并以未修改的原 ZIP 验证首次命令、真实 GLM-5.2 回合后的命令各仅一条有内容的 final。该结果限定于早期候选，不作为最新 develop 和正式安装依赖的验证结论。
- 本轮 `uv sync --frozen --group dev` 成功，普通安装、Harmony 和 uv source 三处声明及锁文件均指向官方提交。独立读取实际安装分发的 `direct_url.json`：Gateway 为 `6426e3b`，Core 为 `a3153f5`，协议为 `1514600`；模块均来自当前 `.venv`，不使用 Gateway 源码路径覆盖。`uv lock --check --offline` 通过。
- Windows / Python 3.12.10 的上述正式安装环境中，流完成边界、命令事件、命令适配、Session Delivery、Session Query、DeepAdapter 流结束与 Runtime 七个文件共 449 项通过；发布依赖及构建门禁另有 52 项通过。旧 PR CI 报告中的失败明确为发布门禁拒绝个人 fork，本轮已通过相同入口及其构建回归。
- 原始 ZIP（SHA256 `45cd27baea95ba01d42799a5a019fa848d018f216b4153587ff60f653bf42702`）原样安装，通过真实 WebSocket → 已安装 Gateway → Front/Supervisor → Windows IPC → Worker/AgentRuntime 连续执行两次命令，每次仅一条非空 final，保留执行标识、cwd 与会话历史；尚未确定模型时为合法的 null。本轮未调用远端模型。Worker 正常退出，相关进程、监听、IPC 和锁均清理。
- 验证使用隔离数据目录和公开 `JIUWENSWARM_DATA_LAYOUT=legacy` 设置；Harmony 声明已核对，但本轮没有进行 Harmony 平台打包、Windows 新布局迁移或现场安装包验证。Issue #7360 保持开启。

## 防错模式与资料同步

CMD-11 和 F_30 已说明命令上下文的事实来源、会话隔离和未知值边界。新增回归覆盖请求作用域退出、并发会话、实际 cwd 与项目根分离、首次命令及拒绝借用异会话资料。模型名字符串和历史数组沿用原契约，不将测试报告中的对象预期写成新的 API 保证。

## 遗留

原 0.2.10-1127 安装包的加载提交和现场实际 cwd/model 值未提供；上述结果限定为本次分支源码与原始探针的受控验证。
