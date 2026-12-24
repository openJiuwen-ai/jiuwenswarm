---
id: S_01_trusted-intent-limits
title: 智能审批可信指令上限
type: S
author: nypdmax
author_email: chengkunck@gmail.com
modules: [jiuwenswarm/agents/harness/common/rails/permissions]
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/root_context.py
  - jiuwenswarm/agents/harness/common/rails/permissions/root_ask_user.py
  - jiuwenswarm/agents/harness/common/rails/permissions/auto_config.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/reviewer_execution.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/reviewer_override_consume.py
---

# 智能审批可信指令上限

根上下文最多保存 20 轮可信输入，每轮最多 16,000 个 Unicode 码点，累计最多 48,000 个。普通输入去除首尾空白，结构化澄清按包含问题、选项、回答的紧凑 JSON 计数。当前输入超限标记 `intent_input_too_large`。历史窗口无法完整保留时，系统保留最近的完整轮次并标记 `intent_history_window_truncated`。

已安装的 `permissions.auto.intent_max_turn_chars` 和 `intent_max_total_chars` 分别默认使用上述字符上限。仅接受不超过对应上限的正整数，无效值独立回退到默认值。审批时对完整窗口应用部署方收紧的限制，已有阻断原因优先。超限时不得消费旧会话自动确认或请求 Reviewer，待审调用交由人工处理。配置不写入可信上下文，也不改写已保存的轮次。

必需证据另受脱敏前后各 65,536 字节的 UTF-8 JSON 预算约束。可信指令和工具参数必须完整，超限转人工。可选团队任务按剩余空间保留。

验证入口为 `tests/unit_tests/agentserver/permissions/` 下的 `test_root_context.py`、`test_auto_config.py`、`test_auto_permission_pipeline.py` 和 `test_auto_reviewer.py`。
