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
---

# server.run_command 未传递会话目录和模型快照

## 现象与影响

[Issue #7360](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7360) 报告 0.2.10-1127 Windows 安装版中，原探针包通过 `/mock-ops-sess` 调用 cwd/model/messages，前两项为 null。附件日志第 6 行是新会话且 projectDir 为空；第 23 行 messages 包含本轮用户消息，不能证明历史丢失。原包直接调用三个 Ops，仅做 JSON 结构转换，没有空值兜底或历史过滤。

## 关联契约、根因与修复决策

当前契约见 [命令事件 CMD-01/CMD-11](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md)、[目录查询](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_03_session-workspace-ops.md) 和 [模型查询](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_04_session-model-ops.md)。本次完善已有命令入口，不改变事件字段或 Ops 返回类型。

旧入口创建了 SessionContext，但只读取 `_project_dir`，没有保留请求已采集的上下文，也没有传入当前 Agent 的模型快照。命令在正常模型/运行时准备之前即可短路返回，因此模型查询只能回看保存信息；目录查询遗漏实际 cwd，projectless 场景尤为明显。

修复优先保留本次请求的绑定；未采集的字段只从相同 session 的工作区快照、已准备的权限工作区和 Agent 当前配置获取。cwd 与项目根分开，projectless 不生成虚假项目根。异会话和外部 Harness 的 Agent 资料不被借用。没有运行时模型资料时继续沿用原有保存信息查询，确实未知时仍为 null。

没有把整套运行时准备或模型解析前移到命令入口：这会令只读命令引入模型初始化等额外副作用。没有使用 Core 的 ambient cwd 或进程 cwd 作兜底：它们不能证明属于目标会话。

## 回归证据与适用范围

- 比较基线：develop `f9f759055f586ab2e4ace8b47622078ed44e5284`；releases/0.2.10 `79d0d6b210589c56521e4cee55c8d7ce35d97998`。候选为本次两个分支的修复差异。
- Windows / Python 3.12.10；按各分支锁定源码执行。Develop 的 Core/Gateway 为 `4f6a92b4` / `463c4dcf`；0.2.10 为 `76b5a0a6` / `5634c2b0`，未修改依赖锁。
- 两分支分别运行命令事件、命令适配、七项查询事件、模型查询、原生命令边界和 projectless 工作区六个测试文件，各 214 项通过。新增 7 项回归在原入口模块上均因目标断言失败，无 setup 错误。
- 原包 SHA256：`45cd27baea95ba01d42799a5a019fa848d018f216b4153587ff60f653bf42702`。原样安装，经真实 DeepAdapter 命令方法、EventBus、Ops 和持久化历史，两分支各完成修复前后 6 组对照：首次命令、项目 cwd、projectless cwd、请求快照、既有历史和未知模型。修复后返回本会话目录与已配置模型，历史保持完整，未知模型仍为 null。
- 定向命令：`python -m pytest tests/unit_tests/extensions_v2/test_server_run_command.py tests/unit_tests/extensions_v2/test_server_run_command_adapter.py tests/unit_tests/extensions_v2/test_session_query_events.py tests/unit_tests/extensions_v2/test_session_model_ops.py tests/unit_tests/agentserver/test_evolve_command_edges.py tests/unit_tests/agentserver/test_projectless_agent_workspace.py -q -o addopts= --asyncio-mode=auto`。
- 原包验证使用受控的已有 Agent 配置和工作区，不调用模型 API；未重放原 Windows 服务包、Gateway/Front/Worker 跨进程链路或浏览器操作。不能把本地回归结果等同远端 CI 或原安装包完整验收。

## 防错模式与资料同步

CMD-11 和 F_30 已说明命令上下文的事实来源、会话隔离和未知值边界。新增回归覆盖请求作用域退出、并发会话、实际 cwd 与项目根分离、首次命令及拒绝借用异会话资料。模型名字符串和历史数组沿用原契约，不将测试报告中的对象预期写成新的 API 保证。

## 遗留

原 0.2.10-1127 安装包的加载提交和现场实际 cwd/model 值未提供；上述结果限定为本次分支源码与原始探针的受控验证。
