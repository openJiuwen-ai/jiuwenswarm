---
id: F_20261214_0925_swarm-lazy-init
title: Swarm 按需加载与初始化
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
- jiuwenswarm/runtime
- jiuwenswarm/agents/harness
- jiuwenswarm/server/runtime
files:
- jiuwenswarm/agents/harness/code/rails/__init__.py
- jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
- jiuwenswarm/agents/harness/common/rails/interrupt/resume_protocol.py
- jiuwenswarm/agents/harness/common/rails/response_prompt_rail.py
- jiuwenswarm/agents/harness/minimal/skill_preparation.py
- jiuwenswarm/runtime/plan.py
- jiuwenswarm/runtime/service.py
- jiuwenswarm/server/runtime/a2ui/channel.py
- jiuwenswarm/server/runtime/a2ui/integration.py
- jiuwenswarm/server/runtime/agent_adapter/interface.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
- jiuwenswarm/server/runtime/agent_adapter/model_context_config.py
- jiuwenswarm/server/runtime/agent_adapter/prompt_context.py
- jiuwenswarm/server/runtime/agent_adapter/user_turn.py
- jiuwenswarm/server/runtime/agent_manager.py
- tests/unit_tests/agentserver/test_minimal_runtime.py
- tests/unit_tests/agentserver/test_startup_import_boundaries.py
designs: []
design_note: 按用户明确要求拆分既有实现与验证；不增加独立设计或 Core 改动。
---

# Swarm 按需加载与初始化实施记录

## 范围与历史

2026-12-14 按用户要求将原合并 PR !11938 拆为两个独立评审单元；本分支基于 `releases/0.2.10` 的 `9057834754c8e185e2c55f9e3423544667da5437`。
[原合并实施与历史测量](https://gitcode.com/hw_liuyu/jiuwenswarm/blob/50ed88794548237de3a90b49e1ff150801eac985/.agents/agent-docs/features/F_20261208_1210_cli-minimal-lazy-startup.md) 保留在固定 Git 版本。本记录只承接本 PR 的范围，历史耗时不冒充本轮新基线测量。
Core 源码、依赖 pin、pyproject.toml 和 uv.lock 均不修改。

## 实现与边界

- Runtime、Plan、AgentManager 与 prompt-context 的恢复判断使用轻量协议；Code/CUA rail 的旧名称保留真实对象的延迟导出。
- 从完整 Work 适配器中抽出同一套上下文、tokenizer、KV affinity 配置函数，保留旧路径重导出。Minimal 不再为取得这些函数导入完整 Work 适配器。
- 仅模式已知的 Minimal 工厂延迟创建 SkillManager；选定 Skill 在模型前准备，skill_tool 在授权后、真正执行前准备。失败通过 AbortError 终止执行。默认 Facade 构造和其他模式的既有装配语义保留。
- 非 Web 渲染与非 Team 缓冲不提前加载 A2UI 集成；develop 的个人版不提前加载企业 A2UI 快照，企业、Web 和 Team 真正使用时仍调用原实现。
- 当前目标分支的 Normal/eval、turn-config scope、AgentsMd 提示词、企业委派审批恢复等行为保留；恢复协议扩展在轻量模块内保持当前分类语义。
- 不更改 CLI 支持的模式，也不依赖 CLI 接入 PR。Minimal 已存在的服务/Runtime 调用方可独立使用优化；CLI 的 Minimal 帮助、REPL 入口和环境映射由另一 PR 完善。

## 性能口径

历史固定模型、每组五次测试中曾观测到 Minimal 首段回复缩短，但部分第三阶段成本仍后移到 Runner/Agent；code.normal 稳定收益未确认。该结果仅适用于历史源码、依赖和环境。本轮目标分支已经更新，不复用旧秒数为新版本提速承诺。
Core 引入的 parser/MCP/Symphony 聚合加载保留，本 PR 不宣称移除了这些依赖。

## 验证

2026-12-14 定向集成回归：**2 failed, 1899 passed in 311.83s (0:05:11)**。两项 Runtime 失败在不含优化的 CLI-only 对照中同样复现：`test_agent_server_stop_joins_startup_before_closing_preparation`（当前启动生命周期预期）及 `test_runtime_catalogs_require_one_started_lifecycle`（当前 Normal 模式目录预期）。未在本 PR 修复基线问题；其余范围通过。

两个版本分别验证 CLI-only Minimal、optimization-only Code/原始 Minimal 透传、两类改动合用的 Minimal/Code，共 **10 次真实源码 CLI 子进程**；均向本地固定 HTTP/SSE 模型发出请求、收到正文且退出 0。每个案例使用独立 legacy profile。测试产品源码与独立候选逐字节核对；这是源码入口功能验收，不是新 WHL、真实外网模型或性能基准。

配置/KV 提取函数与当前目标源码的结构对照一致；Core 和依赖声明保持。未运行格式化或静态检查；远端 CI 和维护者评审尚未纳入验收。
