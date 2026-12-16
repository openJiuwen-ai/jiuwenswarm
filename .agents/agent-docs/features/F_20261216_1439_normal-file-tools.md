---
id: F_20261216_1439_normal-file-tools
title: normal 补充文件编辑与搜索工具
type: F
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
  - jiuwenswarm/agents/harness/minimal
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/agents/harness/minimal/prompt.py
  - tests/unit_tests/agentserver/test_minimal_runtime.py
  - tests/unit_tests/agentserver/test_eval_mode_assembly.py
designs: []
design_note: 用户明确授权在最新 releases/0.2.10 的 normal 模式补充四个现有文件工具，不另建方案。
---

# normal 补充文件编辑与搜索工具

## 范围与决策

2026-12-16，以 upstream/releases/0.2.10 的 `25cafdca3bb7404c7e8f5344c972e98051c2a6af`
为实现基线。SWE55 轨迹分析发现 normal 依赖 Shell 脚本进行编辑和搜索，并出现未注册编辑工具调用。
本次只补工具及对应使用说明，不修改系统提示词、停止条件、依赖版本、沙箱策略或权限策略。

复用 agent-core 已有 EditFileTool、GrepTool、GlobTool、WriteFileTool，直接绑定会话现有的
SysOperation。保留 bash/read_file，不整体叠加 Code 的 SysOperationRail，避免重复注册和引入无关能力。
评测裁剪后仍保留当前平台的基础工具，非评测态额外保留 skill_tool。工具实例与卡片继续按会话创建，
模型切换、重载、权限和清理由现有 MinimalAdapter / DeepAgentSpec 生命周期承担。

本记录局部替代旧模式记录中“只提供两个/三个工具”的限制，不改写历史测试结论。
当前契约见 [S_01_minimal-mode](../../../jiuwenswarm/agents/harness/minimal/docs/specs/S_01_minimal-mode.md)。

## 验证

新增本地 OpenAI-compatible 模型桩驱动真实 MinimalAdapter / Core 工具调用的行为测试，
分别覆盖裁剪开/关时四个文件工具、读后编辑、文件副作用、模型看到的工具集合无重复，
以及非评测态手动/自动权限配置下拒绝 edit_file/write_file 后文件保持不变。
同步更新历史恢复、模型切换、工具参数及评测裁剪已有断言。

验证环境使用项目 Python 3.13.5 虚拟环境及依赖声明锁定的 Core
`6b080b3e5e87c764d405c397534b6b2b33966d67` 源码；不使用本机其他开发分支的 Core。
实际执行：

- `python -m pytest tests/unit_tests/agentserver/test_minimal_runtime.py -o addopts= -o log_cli=false -q --tb=short`：64 passed，2 xfailed，235.27 秒。
- `python -m pytest tests/unit_tests/agentserver/test_eval_mode_assembly.py -k minimal_tools_drop_skill_tool_in_eval_mode -o addopts= -o log_cli=false -q --tb=short`：1 passed，32 deselected。
- `git diff --check` 与 `git diff --cached --check` 均通过；文档同步工具完成索引更新。

四个新增工具经过本地模型桩、真实适配器与 Core 执行链路；文件创建、读后编辑、搜索和拒绝写入都核对了独立文件状态或模型收到的工具结果。
Windows 的 grep 分别记录默认 ripgrep 路径与系统搜索回退路径，未将两者混为全部通过。
模型切换、历史恢复、取消、并发会话和原有权限回归沿用完整 test_minimal_runtime.py 验证。
未进行真实模型、Linux 一体机、远端沙箱或 SWE-bench 复测，不能据此宣称请求数或耗时已降低。

## 已知限制与检视

锁定 Core 的 GrepTool 在 Windows 构造带引号的 ripgrep 可执行路径时缺少 PowerShell 调用符，
实际有匹配也可能返回 No matches found。首轮 Windows 工具执行测试记录了两个 xfail，
模拟无 ripgrep 的 Windows 回退路径也曾通过真实 PowerShell 搜索验证。

检视后，Normal 根据 AgentServer 的操作系统选择内容搜索工具。Windows 使用 `bash`，非 Windows 注册
`grep`。`bash` 和 `read_file` 的说明共用这一选择。Windows 的回归检查聚焦于模型请求中的工具清单和说明。

本次检视修正用锁定 Core 重跑 Windows 的 `test_minimal_runtime.py` 和 `test_eval_mode_assembly.py`。
首轮 93 项通过、2 项按平台跳过。更新两处历史恢复用例的工具清单断言后，首轮 3 个失败项定向复测均通过。
另在 Ubuntu WSL 上用相同版本的 Core 直接调用装配后的 `GrepTool`，系统 grep 回退返回了探针文件的匹配行。

本次不修改 Core 或升级依赖。自检范围为明确的四工具装配、模型实际看到的声明、参数复用、
权限拒绝、评测裁剪、会话生命周期及相关文档；不代表整个仓库或完整 SWE-bench 验收通过。
新增工具沿用原有会话 SysOperation，没有叠加另一套注册 Rail 或引入额外停止策略。
