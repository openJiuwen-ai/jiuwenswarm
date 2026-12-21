---
id: B_20261221_1458_cron-retry-model-failure-answer-leak
title: 定时任务模型不可用时重试诊断泄漏到助手回答与前端报错
type: B
author: liangfuqi
author_email: liangfuqi1@h-partners.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/utils
  - jiuwenswarm/common/i18n
files:
  - jiuwenswarm/server/utils/stream_utils.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/common/i18n/catalog/en.yaml
  - jiuwenswarm/common/i18n/catalog/zh.yaml
  - tests/unit_tests/agentserver/test_stream_retry_notice.py
  - tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py
  - tests/unit_tests/agentserver/test_goal_runtime_adapter.py
designs: []
design_note: 移植 0.2.11 同源修复（#6790）并适配 0.2.10 现有接口；不涉及新协议，无独立设计文档。
---

# 定时任务模型不可用时重试诊断泄漏到助手回答与前端报错

## 现象与影响

定时任务（cron）执行期间模型服务不可用时，Core 会重试 2 次，随后终态失败。用户在一体机
（Web 前端）看到多条原始 provider 报错，重试期间的部分诊断文本还混入助手回答
（`chat.delta` / `chat.final`）与历史记录。终态失败原因若含 provider 原始响应体、内网 URL
或凭据，也会原样透传到前端错误气泡。

复现条件：模型端点超时/限流/鉴权失败，`llm_output(retrying=true)` 重试帧被消费，或
`controller_output.task_failed` / `execution.error` 携带非安全诊断文本。
涉及范围：Web 普通会话与定时任务；TUI 与旧消费者沿用同一 `chat.notice` 事件结构。

## 关联设计与当前契约

无独立设计文档。移植 0.2.11 的 `stream_utils` 重试/失败解析修复，复用 0.2.10 已有的
`resolve_preferred_language()`（0.2.11 的 `configured_preferred_language()` 在 0.2.10
不存在）、`mask_sensitive()` 与 `t()` 文表接口。前端 `wsEventDedup.ts` 已按
`notice_type=model_retry` 的 `attempt / max_attempts / member_name / content` 构造去重键，
本修复沿用该事件结构与字段名，不修改前端。未发现覆盖该流式事件的正式 spec，本次不新增。

## 根因与修复决策

1. **重试帧复用 `llm_output` 类型**。Core `StreamController` 把重试诊断编码为
   `llm_output` + `payload.retrying=True`，与非重试回答同型；公共解析层和 `interface_deep`
   非流式主循环都直接读取 `content` 拼进助手正文，导致重试报错出现在回答与 `chat.final`。
   - 修复：新增 `is_model_retry_payload`（仅 `payload.retrying is True` 判定，避免普通回答
     或字符串 `"true"` 误判）与 `parse_model_retry_notice`，重试帧统一投影为
     `chat.notice` / `notice_type=model_retry` / `level=warning`，保留 `attempt`、
     `max_attempts`、`error_code` 正整数元数据；流式主循环与非流式 `process_message_impl`
     均跳过重试帧并单条转发通知。
2. **诊断文本未脱敏、解析路径分裂**。原 `controller_output.task_failed` 在 typed 分支、
   `_run_failure` 与 dict 分支各写一份，SDK 对象与序列化 dict 行为不一致，且直接把原始 text
   透传；`execution.error` 的 `message` 非空时原样返回。
   - 修复：`model_failure_summary` 剥离 `[Retry N/M]`、`[181001]`、`model call failed,
     reason:` 前缀，按换行/JSON 边界/URL/敏感标记截断首行，经 `mask_sensitive` 后截断至
     160 字符；`task_failure_text` 统一解析 SDK 对象与 dict 的 `task_failed`，空文本按语言
     偏好返回 `task.failure`；`_execution_error_payload` 对 `message` 同样脱敏，为空或仅剩
     `execution error` 时依次回退 `error` → `detail` → `execution error`。
3. **回退文案硬编码语言**。无安全 reason 的重试文案原为硬编码英文，空 `task_failed`
   文案原为中文硬编码。
   - 修复：新增 `model_retry.notice`、`model_retry.notice_no_reason`、`task.failure` 中英文
     文案，计数器括号随语言偏好（中文全角、英文半角括号）。
4. **非流式 dict 分支判据与 typed 分支不一致**（检视 P3）。非流式 else 分支只认
   `("chat.error", ERROR_EVENT_TYPE)`，遗漏 `"error"` 且不记录 `_run_error_type`。
   - 修复：对齐 typed 分支的 `("chat.error", "error", ERROR_EVENT_TYPE)` 判据，提取
     `error`/`message`，并在 `terminal_failure is None` 时写入 `_run_error_type`。

拒绝的方案：

- 仅在前端去重/隐藏多条报错：重试诊断已进入助手回答和 `chat.final`，后端才是根因边界。
- 过滤掉重试提示、只保留终态报错：丢失“正在重试”可见状态；`chat.notice` 已支持单独渲染
  且前端已有去重键。
- 仅按字符串匹配重试文案（如 `[Retry`）判定：依赖 provider 文案，误伤普通回答；改用 Core
  显式 `retrying` 字段。
- 修改 Core 重试帧结构：Core 底层设计不在本仓且需跨仓协同，本次按业务层隔离处理。

## 回归证据与适用范围

环境与基线：worktree `/home/lfq/work/jiuwenswarm-fix-cron-retry`，0.2.10 分支
`cron-retry-error-forward-1221`，测试用主工作区 `.venv` Python（Linux/WSL2），候选提交
`1cd22f36a0` 与检视修复 `9367f797c3`。

```bash
PYTHONPATH=/home/lfq/work/jiuwenswarm-fix-cron-retry \
  /home/lfq/work/jiuwenswarm-release0.2.10/.venv/bin/python -m pytest \
  tests/unit_tests/agentserver/test_stream_retry_notice.py \
  tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py \
  tests/unit_tests/agentserver/test_goal_runtime_adapter.py \
  tests/unit_tests/common/test_i18n_translate.py \
  -q --no-cov
```

结果：`176 passed in 11.59s`（首轮 130 passed，检视修复后补用例与 i18n 目录一致性校验）。
覆盖：重试帧转通知且不进流式/非流式回答与 final、8 组脱敏/截断参数化（前缀、Bearer、JSON、
api_key、sk-、200 字符截断）、无 reason 文案中英文、`task_failed` SDK/dict 双形态、
`execution.error` 的 `message` 脱敏与 `error`/`detail` 回退、非流式 `execution.error`
记录 `error_type`、空 `task_failed` 语言偏好、历史落盘不含原始诊断。

未执行/未覆盖：真实模型服务与一体机端到端定时任务未复测（本环境无真实 provider）；前端
去重用例未改动（沿用 0.2.10 既有 `wsEventDedup` 契约）；CI 流水线结论以平台为准。
重验条件：`stream_utils` 解析函数签名、`interface_deep` 流式/非流式消费路径、前端
`model_retry` 字段契约或 Core 重试帧结构变化时需重跑上述用例。

## 防错模式与资料同步

可复用约束：模型输出流内复用通用 `llm_output` 类型承载控制/诊断帧时，必须用显式标记识别，
并在全部消费路径（流式、非流式、历史落盘、子代理帧）统一隔离，不能只在单个出口处理；
出站诊断文本在唯一解析入口统一脱敏并截断，不按字段分别信任。本次无正式 spec 可写入，约束
记录于本 B 文档与回归用例；未修改模块 `AGENTS.md`。

## 遗留与后续

- PR #12921 待检视通过并合入 `releases/0.2.10`；主工作区未提交的无关改动（`uv.lock`、
  `docs/zh/02-agentserver-mtls.md`）未触碰。
- 如 0.2.11 后续调整重试通知字段或文案，需同步核对本仓 `model_retry.notice*` 文案与前端
  去重键的一致性。
- 检视建议 NH-12921-001（`re.I` 与函数内 import 的 lint 提示）按评审意见未处理，可与全仓
  风格统一时一并清理。
