---
id: B_20261128_1245_minimal-workspace-binding
title: minimal 首次请求的工作目录绑定与实际输入不一致
type: B
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - tests/unit_tests/agentserver/test_minimal_runtime.py
designs: []
design_note: 修正 minimal 首次目录绑定实现；不改变运行后禁止切换会话根目录的契约，不恢复旧 E2A 导入入口，无独立设计。
---

# 现象与根因

PinchBench 在首轮报 `runtime_workspace_changed:new_session_required`。
首次定位通过已安装 compat1 的真实 AgentServer、Front/Worker 和未经修改的
BenchRunner 客户端复现了相同错误；这是当时临时测试包的复现记录。

旧客户端创建默认项目会话时不提供项目目录，到 `chat.send` 才提供
`project_dir/workspace_dir/cwd`。Host 根据会话的默认项目身份清理 `project_dir`，
但仍保留合法的 `workspace_dir` 请求覆盖。Minimal 初始化只读原请求的
`project_dir` 和实例配置，因此绑定了 projectless 临时目录；后续校验却读取
Facade 已接受的 `inputs.workspace_dir`，在同一条请求内误判为切换根目录。
这是 Minimal 装配遗漏，已有的根目录校验本身不应移除。

# 修复决策与范围

将有效 inputs 传入 Minimal 会话初始化，优先读取归一化项目身份、原请求/metadata
及实例的明确项目身份；无明确项目时，接受已通过 Facade 检查的 `workspace_dir`。
权限、系统操作和工具初始化均复用这一绑定。Facade 未接受的覆盖不能从原参数重新复活，
裸 cwd 不作为项目身份。已有 Session 继续复用原绑定，根目录变更仍被拒绝。

本修复不调整默认模式、工具、权限开关、依赖范围或已有会话的目录校验。
目录绑定由 minimal 修复；旧 E2A 导入路径则由 BenchRunner 适配现行接口，
不在 Swarm 正式分支恢复 develop 已清理的兼容入口。

# 行为证据

- 修复前：新增目录回归中 4 项失败、3 项通过；真实 WebSocket 链路中，同时提供三种目录字段
  与仅提供 workspace_dir 的首轮请求均复现相同 ValueError。
- 历史 compat2：真实 WebSocket 链路中，这两种首轮请求及创建时未显式选择模式的旧客户端调用
  均收到 PONG，业务请求实际只注册 bash/read_file/skill_tool 三个工具。
- 源码定向回归 45 项通过，覆盖关闭权限、手动权限、智能权限，检查 Bash 使用相对路径写出的实际文件，
  以及运行后换根目录拒绝、拒绝后继续原目录、矛盾目录、裸 cwd 和目录归一化失败回退。
- 验证环境为 Windows/Python 3.13.5，模型为本地可控 OpenAI-compatible HTTP 服务。
  历史 compat2 安装包回归和旧客户端联调证据随该包的 verification.json 发布；
  该包仍含临时 E2A 兼容，与整理后的源码分支不同，不等同于 PinchBench/SWEbench 评分。

## 移除 E2A 兼容后的复查

- 正式分支的 `common/e2a` 与开发基线 `db3827080` 完全一致；两个旧模块不存在，
  现行 `request_wire` 和外部 `e2a.models` 可用，本地 ReqMethod 仍正确转换为字符串。
- 同一 Windows/Python 3.13.5 环境重跑 minimal、目录绑定、请求方法转换、模式目录与模式矩阵，762 项通过。
- 临时客户端副本仅把两处旧导入更新为现行路径，连接真实源码 AgentServer；三种首轮调用均完成
  相对路径写文件，同目录继续、换根拒绝及拒绝后回原目录均通过。BenchRunner 源文件没有修改。
  此证据不表示未经适配的旧客户端能直接使用正式分支；仍未运行在线模型或完整 benchmark。

# 资料与后续

中英文 E2A 文档已补充 Minimal 首轮工作目录规则。临时试验过程保存在本地 build_artifacts，
历史临时测试包保留原始源码归档标签，正式分支只保留 minimal 功能与目录修复。
若改变 Host 请求归一化、Minimal 初始化顺序
或目录/权限绑定，需要重跑实际 session.create → chat.send 和相对路径文件副作用验证。
