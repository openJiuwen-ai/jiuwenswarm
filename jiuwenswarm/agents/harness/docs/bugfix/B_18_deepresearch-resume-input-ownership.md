# B_18 DeepResearch 中断答复归属

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 日期 | 2026-12-04 |
| 缺陷 | BUG20261204431325：精简 HTML 报告后请求正式报告，权限答复导致大纲交互失败 |
| 基线 | `b6fd2ec0a54a73ca7abbbd58812e2406c0ecb7d9` |
| 关联规约 | [S_17 N9.1](../specs/S_17_host-assembly-and-interaction-conversion.md) |

## 根因与边界

AgentCore 的中断恢复会把同一份 `InteractiveInput` 提供给整批待恢复工具。
DeepResearch `_resume_input` 在 ID 不匹配时，只要答案唯一就消费，因而把其他工具的权限答复当成大纲答案。
`wait_outline` / `wait_feedback` 解析失败后写入 `interaction_invalid` 错误终态。
另一张问答卡即使 JSON 结构正确，也会被错误消费；单纯增加结构校验不能修复归属。

旧兜底来自停止恢复时历史卡片 ID 断裂的兼容需求。保留恢复能力，不继续依靠输入数量猜测来源。
本修改仅涉及 DeepResearch rail / execution，不改变 AgentCore 整批重放、外部请求字段或权限判定。
Relay 的答复排队与 adapter 释放时序由跨仓配套修复验证。

## 修复行为

- 等待中的研究仅接受当前 workflow、当前 revision 生成的交互 ID；恢复调用 ID 被还原成 workflow ID 时仍能读取当前卡答复。
- 无本卡答复、来源不明旧卡返回原交互，保留等待 phase、revision、conversation 和 SDK checkpoint，不调用 SDK。
- 在内部 state 保存 `pending_interaction`，重挂时复用原问题、选项和大纲；推进及终态清除该快照。
- 旧 state 无卡片快照时，根据 checkpoint/cache 重建大纲卡，或按原研究问题重建反馈卡。无映射旧答案需要用户重新回答当前卡，随后恢复原研究，不从头研究。
- 本卡的明确取消/错误仍结束当前交互；其他卡的取消不能结束研究。
- 本卡答案解析失败保留原有 `interaction_invalid` 明确失败。Relay 提交答案后会将该卡标记已处理，同 ID 重发不能恢复可答状态；本修复不增加格式错误后自动重答的能力。正常 HTTP 入口已约束答案结构，任意文字与空答复本身不是解析错误。

## 回归证据

使用当前工作树锁定依赖（Python 3.11，agent-core `f8fa8655525`，DeepSearch `4b7c2af`）。
从 Git 基线导出独立临时目录，只放入新增测试，最终选取 14 个定向用例，基线 13 失败、1 通过：
权限答复进入错误终态，其他合法问答触发 SDK，其他卡取消错误取消研究，缺答案错误结束。
测试中 SDK 为替身，不启动真实研究或修改共享运行环境。

修复后 `test_deepresearch_execute_tool.py` 全文件 191 项与相邻真实 Core、工具注册、
追问上下文等 5 文件共运行 **251 项通过**。
新增 `test_deepresearch_main_agent_core.py::test_real_core_two_pending_cards_keep_answers_separate`
用真实 AgentCore handler 与两个原生中断卡验证任意答题顺序：基线 1 失败（先答权限）、1 通过；
修复后 2 通过。此测试保留真实工具重放与状态管理，只替换模型与 SDK，不能等同线上 E2E。

复核曾发现“格式错误仍重发同 ID”会与 Relay 的已处理卡去重冲突，因此将该额外行为收回。
新增 8 项本卡坏答案测试在收窄前均失败，恢复原有明确失败后全部通过；没有增加自动重答功能。

命令（为测试进程配置独立 `JIUWENSWARM_DATA_DIR`）：

```bash
.venv/bin/python -m pytest tests/unit_tests/agentserver/test_deepresearch_execute_tool.py -o addopts="--asyncio-mode=auto"
.venv/bin/python -m pytest tests/unit_tests/agentserver/test_deepresearch_main_agent_core.py -k two_pending_cards -o addopts="--asyncio-mode=auto"
```

主回归文件为 `tests/unit_tests/agentserver/test_deepresearch_execute_tool.py`。
范围包括精确 ID、停止恢复旧卡重挂、双卡两种回答顺序、另一合法问答、旧 revision、
未答保持等待、本卡格式错误明确失败、本卡取消、完成后重复提交及交互快照清理。
