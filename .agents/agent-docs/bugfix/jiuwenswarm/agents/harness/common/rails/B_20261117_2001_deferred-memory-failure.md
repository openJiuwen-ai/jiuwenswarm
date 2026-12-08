---
id: B_20261117_2001_deferred-memory-failure
title: 延迟调用记忆工具时传播失败状态
type: B
author: ToNy_St4rk
author_email: dengjiahao9@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/rails
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
  - jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py
  - jiuwenswarm/channels/web/frontend/src/features/tool-events/toolEventNormalizer.ts
designs: []
design_note: 修复 Issue 6151 和 7320 中已有工具结果契约的状态传播，无独立设计。
---

# 延迟调用记忆工具时传播失败状态

[Issue #6151](https://gitcode.com/openJiuwen/jiuwenswarm/issues/6151) 报告记忆操作失败后，Web 仍显示绿色“完成”。

提交 2bd1a7ae2 在记忆 Provider 接入层为旧版错误对象补充 `success: false`。直接调用已正确生成失败事件。通过 `tool_call` 调用时，包装层的 `success: true` 表示调度成功，目标操作的失败保留在 `data.result`。事件层优先读取包装层状态，导致前端误判。

事件层现在检查目标结果对象的显式失败，沿用工具结果事件的 `success: false`、`status: "error"` 和 `is_error: true`。中英文 E2A 协议记录该行为。成功、等待中以及普通文本返回的判定沿用已有逻辑。

在 Windows 上使用锁定的 agent-core 2f4bedb9c 验证。模拟 SDK 返回旧版错误，经实际记忆 Rail 注册的工具直接调用及经实际 `ToolCallTool` 调用，两条路径均生成失败事件。回归覆盖成功、等待中以及显式失败的目标结果。原 Issue 的 wheel 与真实记忆服务环境尚未复测。

## 2026-12-01：Issue 7320 的拒绝与旧错误结果

[Issue #7320](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7320) 暴露另一条入口：
渐进式工具 Rail 拒绝结果和新版记忆适配器的安全错误仅含 `error`，不会经过旧 Provider 的
`success: false` 补齐。事件层过去不识别此结构，Web 缺少明确结果时默认成功。

事件层增加仅含非空字符串 `error` 的错误对象识别，仍优先采用已有显式结果；带其他业务字段、
空值或对象形式的 `error` 不单独判失败。目标结果通过 `tool_call` 包装时沿用已有真实目标失败投影。
Web 仅对 `raw_output` / `rawOutput` 中的旧结构化错误对象补相同兜底，保留实时与历史恢复一致性；
不从模型可见的纯文本或 Python repr 中猜测执行状态。
core 拒绝出口另补 `success: false`，其契约与回归在 core 维护。

本次不修改 `pyproject.toml` 或 `uv.lock`：新 core 尚未提交，Swarm 必须能消费当前锁定依赖产生的
旧错误结构。测试使用独立目录装配锁定的 core `4f6a92b4`、Gateway `47ffa704` 和协议 `10ad4a2e`，
不以最新 core checkout 替代宿主依赖契约。

修复前前端 `raw_output` / `rawOutput` 两个旧结果场景均误报成功，修复后结果归一化 19 项通过；真实历史恢复入口的
拒绝回放及 reviewer 状态回归 14 项通过，实际 `ToolGroupDisplay` 渲染回归 12 项通过。
锁定依赖下的结果投影及 reviewer 元数据回归共 81 项通过，包含非空显式状态、`pending: true`
屏蔽旧错误兜底及原有嵌套显式失败语义。独立检视指出的状态覆盖问题已修复并复查关闭。
本地浏览器确认三种静态测试事件的失败标题、徽标和原文：旧拒绝、新拒绝、记忆锁超时。
原 CI 的模型、服务端配置和浏览器完整会话未复跑。代码与文档保持未提交。

### 主因 A 的前序依赖与交付范围

本次跨仓修复覆盖问题单 B 项的拒绝状态传播，以及 A 项的锁超时重试标志和安全提示。
A 项的等待预算调整由 agent-memory 前序提交
[`8140673d`](https://gitcode.com/openJiuwen/agent-memory/commit/8140673df39a4d982eb9a1858535c6248585813a)
承担：内置 SDK 等锁 130 秒、HTTP 写入超时 300 秒，已在本地 mem2.0 基线中。
这不承诺消除锁竞争，也不会自动改变外部 HTTP 记忆服务配置。只移植本次未提交 diff 到旧发布线，
不能解决旧服务仍以 10 秒等锁的问题；交付时必须包含或确认前序预算修复及服务端实际配置。
