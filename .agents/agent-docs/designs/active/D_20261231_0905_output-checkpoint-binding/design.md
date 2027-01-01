---
id: D-20261231-0905-output-checkpoint-binding
type: D
title: 输出检查订阅授权和模型复核
slug: output-checkpoint-binding
stage: active
status: in-development
reviewers: []
created: 2026-12-31
updated: 2026-12-31
domain: core
scope: 输出检查订阅授权和模型复核
author: CodehubTTG
author_email: tangtiangu@huawei.com
modules: [extension-runtime]
files:
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/handler_ops/model.py
  - jiuwenswarm/extensions_v2/model_invocation.py
  - jiuwenswarm/extensions_v2/output_checkpoint.py
  - tests/unit_tests/extensions_v2/test_checkpoint_binding.py
  - tests/unit_tests/extensions_v2/test_ras_end_to_end.py
---

# 输出检查订阅授权和模型复核

## 装配

AgentServer 总线登记订阅前校验条件并注入唯一标识。以包名和会话范围双重允许列表决定是否装配。每次调用使用真实 Runtime 的活跃 Ops、任务和包代次，停服、卸载和重载撤销旧订阅。通用 EventBus 的转发协议保持不变。

## 模型服务

ops.model.invoke 仅向有权运行的后台检查开放非流式消息推理。服务从真实调用复制模型配置，使用独立客户端及消息，不传入工具。拒绝无可用模型、容量不足和非法输入。原会话读取与 ops.model.list 不变。

[实现与验证](../../../feature-impl/F_20261231_0905_output-checkpoint-binding.md)
