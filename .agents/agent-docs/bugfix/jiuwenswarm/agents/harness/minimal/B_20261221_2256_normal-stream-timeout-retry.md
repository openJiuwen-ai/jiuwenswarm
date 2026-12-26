---
id: B_20261221_2256_normal-stream-timeout-retry
title: Normal 流式响应超时与重试缺失
type: B
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
  - jiuwenswarm/agents/harness/minimal
  - jiuwenswarm/common
files:
  - jiuwenswarm/agents/harness/minimal/spec.py
  - jiuwenswarm/common/config.py
  - deploy/adx/conf/gateway-config.template.yaml
  - tests/unit_tests/agentserver/test_minimal_runtime.py
  - tests/unit_tests/test_agentos_context_fields.py
  - tests/unit_tests/test_resource_config.py
designs: []
design_note: 基于 Normal 现有运行契约与 Core 流式超时及重试能力的局部修复。
---

# Normal 流式响应超时与重试缺失

## 现象与根因

2026-12-21 一体机 Office30 实验的原始 SSE 中，9 条失败请求在 HTTP 200 后开始输出工具参数，随后静默 60.002–60.003 秒被取消，8 条涉及 write_file、1 条涉及 bash。成功请求也曾静默 55.329 秒后继续输出。实际 AgentOS 模型未配置空闲超时，落到 Core 的 60 秒默认值；Normal 关闭了模型异常检测 Rail，无法使用其有限重试策略。静默在上游返回路径中的具体发生位置仍待定位。

## 修复决策

启用 Normal 的 `enable_model_anomaly_detection_rail`。在 AgentOS 模型加载时补充缺省 `stream_idle_timeout: 300`，同时配置 ADX 默认对话模型模板。动态注册和持久化的 AgentOS 模型均经读取路径生效；仅修改模板无法覆盖已有 `models.agentos` 条目。保留显式数值或 null，不修改持久化原对象，不新增重试实现。运行契约见 `S_01_minimal-mode`。

## 回归证据及范围

以 releases/0.2.10 的 `b53f5f6ee8` 为基线，使用 Windows Python 3.13.5 和锁定的 Core 源码 `21f92431f927d22feffc9431c17d39ece5b8f2b2`，在现有开发环境上执行 `test_minimal_runtime.py`、`test_agentos_context_fields.py`、`test_resource_config.py`，110 项通过，2 项 Windows grep 用例跳过。

真实本地 HTTP 流在工具调用未结束时停顿，评测态和非评测态均重试并收到最终答复，未执行未结束的工具调用。模型请求正文不含客户端空闲超时字段。配置测试验证缺省、显式数值、null 和原始配置不变。一体机尚未复跑；普通文本形式的畸形工具标记导致的 empty_patch 需单独分析。
