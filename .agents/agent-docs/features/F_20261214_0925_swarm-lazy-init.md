---
id: F_20261214_0925_swarm-lazy-init
title: Swarm 按需加载与初始化
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
- agent-runtime
- agent-harness
- agent-server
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
- jiuwenswarm/server/runtime/agent_adapter/a2ui_snapshot.py
- jiuwenswarm/server/runtime/agent_adapter/control_input_execution.py
- jiuwenswarm/server/runtime/agent_adapter/interface.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
- jiuwenswarm/server/runtime/agent_adapter/model_context_config.py
- jiuwenswarm/server/runtime/agent_adapter/prompt_context.py
- jiuwenswarm/server/runtime/agent_adapter/stream_execution.py
- jiuwenswarm/server/runtime/agent_adapter/stream_projection.py
- jiuwenswarm/server/runtime/agent_adapter/stream_projector.py
- jiuwenswarm/server/runtime/agent_adapter/user_turn.py
- jiuwenswarm/server/runtime/agent_manager.py
- tests/unit_tests/agentserver/test_minimal_runtime.py
- tests/unit_tests/agentserver/test_startup_import_boundaries.py
designs: []
design_note: 按用户明确要求拆分既有实现与验证；不增加独立设计或 Core 改动。
---

# Swarm 按需加载与初始化实施记录

## 范围与历史

2026-12-14 按用户要求将原合并 PR !11939 拆为两个独立评审单元；本分支基于 `develop` 的 `a3d90cc41c26cbfa472ad4c2638fcc423c8e82ac`。
[原合并实施与历史测量](https://gitcode.com/hw_liuyu/jiuwenswarm/blob/9fd42dd8434d8bc3a13c8bf50fe62875cd312955/.agents/agent-docs/features/F_20261208_1210_cli-minimal-lazy-startup.md) 保留在固定 Git 版本。本记录只承接本 PR 的范围，历史耗时不冒充本轮新基线测量。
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

2026-12-14 定向集成回归首轮：**2 failed, 1974 passed in 290.37s (0:04:50)**。两项新增测试沿用了旧三工具预期，实际目标分支已有 `read_project_instructions`；保留该工具并更新精确预期后，完整 Minimal 相关复验 **57 passed in 54.37s**。独立冷进程导入/生命周期复验 **22 passed in 106.98s (0:01:46)**。重叠用例不累加；产品代码无需为这两处测试预期调整。

两个版本分别验证 CLI-only Minimal、optimization-only Code/原始 Minimal 透传、两类改动合用的 Minimal/Code，共 **10 次真实源码 CLI 子进程**；均向本地固定 HTTP/SSE 模型发出请求、收到正文且退出 0。每个案例使用独立 legacy profile。测试产品源码与独立候选逐字节核对；这是源码入口功能验收，不是新 WHL、真实外网模型或性能基准。

配置/KV 提取函数与当前目标源码的结构对照一致；Core 和依赖声明保持。未运行格式化或静态检查；远端 CI 和维护者评审尚未纳入验收。
