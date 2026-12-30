---
id: F_20261223_2008_trusted-intent-limits
title: 扩大智能审批单轮可信指令窗口
type: F
author: nypdmax
author_email: chengkunck@gmail.com
modules: [agent-harness]
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/root_context.py
  - jiuwenswarm/agents/harness/common/rails/permissions/auto_config.py
  - jiuwenswarm/agents/harness/common/rails/permissions/root_ask_user.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/reviewer_execution.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/reviewer_override_consume.py
designs: []
design_note: 沿用根上下文和已安装的自动审批策略，直接落实已确认的容量调整。
---

# 扩大智能审批单轮可信指令窗口

长指令在同一任务内会反复触发人工审批。将单轮默认上限从 8,000 提高到 16,000，保留累计字符、轮次和 Reviewer 字节预算。详见[可信指令上限规约](../specs/jiuwenswarm/agents/harness/common/rails/permissions/S_01_trusted-intent-limits.md)。

使用现有策略快照收紧审批范围，避免恢复历史时依赖全局配置或修改上下文协议。结构化澄清先按现有格式计量，再构造合法轮次，避免超限回答在转人工前抛出异常。

## 验证

据 [!13152 的验证说明](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13152/discuss)，对照基线为 develop 的 `96c89ff34a`，使用隔离 Linux 环境、Python 3.11 和该分支冻结依赖。对照组关闭覆盖率，修复组沿用默认配置。40 项聚焦用例通过。扩大回归范围后，修复组 2533 项通过，对照组 2502 项通过，两组均有 5 项跳过、6 项失败，失败与跳过集合相同。未在该基线上重跑真实模型端到端测试。

可在合入版本 `a8fa729df` 用 `python -m pytest tests/unit_tests/agentserver/permissions/test_auto_reviewer.py -k long_intent_preserves_utf8_payload_boundary` 单独复查字节边界。此命令仅对应其中一个参数化用例。

针对单轮 16,000、累计 48,000 字符与 65,536 字节载荷分别覆盖边界内、边界值和超限场景。验证 Team 的指令末尾限制完整到达 Reviewer，超限时不调用模型，旧会话自动确认不会绕过收紧后的限制。
