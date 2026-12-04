---
id: B_20261201_1432_existing-session-login-model-switch
title: 已有单 Agent 会话切换登录模型时清除旧模型选择
type: B
author: XinchenZzz
author_email: 279219073@qq.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/agent_adapter/session_assembler.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - tests/unit_tests/agentserver/test_moa_session_lifecycle.py
designs: []
design_note: 恢复单 Agent 会话已有选模契约，沿用请求级鉴权和会话元数据写入机制。
---

## 故障现象

[Issue #7465](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7465) 在 Windows 日构建中报告，已有单 Agent 会话从自配模型切到免费模型后提示服务不可用，新会话可以直接用免费模型。

## 根因与修复

Gateway 对登录模型请求透传本轮模型名和请求级登录凭据。已保存的 `model_selection` 会优先于普通模型名参与 AgentServer 的选模，导致免费模型客户端把旧的内部资源 ID 发给上游。新会话没有这条持久化选择，因此可以直接使用免费模型名。

`session_assembler.py` 的会话装配路径确认本轮携带登录模型凭据且模型名没有重申已保存的普通模型后，在一次元数据写入中清除 `model_selection`、保存免费模型名并复位 `moa_enabled`。忙碌实例的兼容归一化保留切换意图。普通模型的同名或别名追问保留稳定选择，稳定资源 ID 直接由资源路由解析。会话在写入前消失时，流式和一元聊天入口均返回生命周期错误码，避免重建数据。

## 验证

- 原始故障对照使用本地 Gateway、AgentServer、Worker 和 HTTP 模型替身。原样基线的旧会话发出内部资源 ID 并收到 404。修复后发送正常模型名，新旧会话和 WebSocket 重连均收到回复。
- 在前一版修复提交 `3ab77ef7d` 上完成真实华为云 GLM-5.2 验证。同一单 Agent 会话先用 `deepseek-flash` 收到回复，再切换到免费模型并收到新回复。
- 检视补充用例覆盖真实元数据文件、同名和别名重申、忙碌实例与写入前会话消失。检视修复前每个分支新增场景中有 6 项失败，修复后 `develop` 定向回归 136 项通过。更新后的分支通过本地完整服务链路与 HTTP 模型替身复测，原会话切换及 WebSocket 重连均收到回复。
