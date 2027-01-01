---
id: S_30_model-before-bind
title: 模型绑定前推荐与请求隔离
type: S
author: CodehubTTG
author_email: tangtiangu@huawei.com
modules: [extension-runtime, agent-runtime]
files:
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/event_types/model_before_bind.py
  - jiuwenswarm/extensions_v2/event_handlers/model_before_bind.py
  - jiuwenswarm/extensions_v2/handler_ops/model.py
  - jiuwenswarm/server/runtime/agent_adapter/model_routing.py
  - jiuwenswarm/server/runtime/agent_adapter/relay_thinking.py
---

# 模型绑定前推荐与请求隔离

## 请求边界

Swarm 先解析基准模型，再调用 prepare_request_model。model_routing.enabled 缺省为 false。
非空 JIUWENSWARM_MODEL_ROUTING_ENABLED 覆盖进程配置。只有请求明确发送布尔
enable_routing=true，且有唯一有效的 model-routing 订阅时，才允许选路。
保留 ACP、显式 model_selection、固定模型组与附着订阅的原行为。图像、空任务及不完整输入不发送给插件。

进程内按租户、用户、会话、请求和独立成员复用决定。并发等待者共享一次决策，
取消单个等待者不影响其他等待者。每个适配器只保留最近 128 个选择，缓存不含原文和客户端。
跨进程、重启或缓存淘汰后不能依赖进程内选择记录恢复，调用方须保留可信任务身份。

## model.before_bind v1

Swarm 通过注册元数据和 Runtime 已发布的处理器标识确定唯一目标。事件只发送任务文本、
基准模型 ID、主任务或成员标志、思考意图、剩余时间和输入状态，不发送授权上下文。
插件的 on_before_bind 使用无参 ops.model.list()，沿用现有脱敏查询。
目录中的 enabled 不代表用户拥有执行权限。命中时调用 ops.model.select(model_id, "complex_task")。
只有当前回调、任务和会话可暂存建议。相同建议返回同一编号，冲突使原建议失效。

插件对原事件调用一次 event_next。Swarm 的 model_before_bind_core 确认当前会话与输入，
记录到达处理链末尾并返回 default。插件有有效提议时返回带相同编号的 ack。
单独收到 default、插件异常、超时和过期订阅都不能触发换型。宿主按当前授权及目录版本
构造候选，失败时复核基准。取消向上传递。已开始推理后撤权则终止，不切回基准重放工具。

## 模型使用与协议

RequestModelLease 在任务内提供私有模型、窗口和上下文，工具续轮使用同一绑定。
调用结束或流关闭时清理。临时选择不写回会话默认值。模型名称、凭据、上下文及用量来自同一条目。
thinking.compat_profile 默认为 develop。relay_v1 独立于选路开关，保留显式 effort，
根据最终型号、客户端和端点适配思考字段，避免在同一请求混用多个协议。

## 联合验证与发布

使用已包含 openjiuwen.core.single_agent.request_model 的 Core 和实际插件 ZIP。
在插件仓运行 python extensions/model-routing/build.py，将 W06_EXTENSION_ZIP 指向构建产物。
在 Swarm 仓执行 python -m pytest -o addopts= --asyncio-mode=auto tests/unit_tests/model_routing tests/integration_tests/test_relay_auto_routing.py。
联调用例运行真实 Runtime、模型工厂和 ReAct，在 HTTP 传输层截取请求，使用模拟响应。

部署前先将 Core 合入上游。将 pyproject.toml 中全部 agent-core Git 引用和 rev 统一更新到
该可获取的提交，执行 uv lock，核查 uv.lock 的依赖变更，再执行 uv sync --frozen 并重跑上述测试。
旧 Core 缺少请求绑定模块时，主请求沿用原模型，团队上下文原样传递，不执行选路或 relay_v1 适配。
验证目标目录向当前用户提供唯一、可用且有稳定 ID 的 glm-5.3 后再启用。
回退时关闭总开关并重载，排空正在运行的任务后卸载插件。思考适配可单独恢复 develop。
