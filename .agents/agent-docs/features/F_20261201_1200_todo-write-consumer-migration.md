---
id: F_20261201_1200_todo-write-consumer-migration
title: 对齐共享 todo_write 的宿主消费链路
type: F
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
- jiuwenswarm/agents/harness
- jiuwenswarm/server/runtime/agent_adapter
- jiuwenswarm/channels/web/frontend
files:
- jiuwenswarm/agents/harness/code/rails/code_task_planning_rail.py
- jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- jiuwenswarm/channels/web/frontend/src/features/subagent/subagentActivityPresentation.ts
- pyproject.toml
- uv.lock
designs: []
design_note: 按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。
---

# 对齐共享 todo_write 的宿主消费链路

## 本批范围

agent-core 已统一为 `TodoWriteTool`，宿主仍引用旧的四工具会在导入和运行时失败。
本批更新官方 core 依赖至 `bd670c47a83bb464632dcd55e70d8c4c790b2574`，同时迁移宿主调用、
权限、配置、前端和测试。保留 Code/Work 的原有语言及非 Todo 提示词，下一批再做文字精简。

1. Code 复用 core 的注册入口，移除旧 Code Todo 类和 `todo_modify` 兼容补丁。
2. 待办按整表与 revision 更新；Code 提醒先读 `todo_snapshot`，不再要求调用已移除的工具。
3. 主 Agent 展示与中断取消显式传递 `deep_config.sys_operation`，与计划循环使用相同文件系统。
4. 权限只给 `todo_write` 宿主静态授权。旧四工具不再自动授权；用户待办的 insert/complete/remove 保持原用途。
5. Web 子 Agent 活动按整表替换待办，清除已移除条目；旧会话展示名称继续识别。Browser/IDE 展示兼容新名称。
6. 普通、分布式和 ADX 配置同步新接口，plan mode 仍禁止待办写入。

## 拆分来源与边界

原完整分支 `prompt/brief-v4-02-submit` 的固定快照为
`2e2bb36773bc53ee38c12f6af1e102ad8b65e7f2`，本批基线为
`5f10394ad13968442e751ce4224720a3d0cff043`。按接口迁移选择文件和共用文件中的代码段，
主要来源于 yanzhijun 的 `99573eb16` 及后续消费链路、测试修复；保留来源署名，不改写原分支提交。

本批仅替换 Code 中引用旧 Todo API 的段落及 Avatar/用户待办说明中的失效名称。
这些是接口迁移必需的提示词同步，不包含一般 Harness 精简、`call_goal` 白名单或 Work 默认英文。
第二批必须在本批合入 develop 后更新基线；不能以未合入的私有分支为目标来声称通过正式 PR 的文件数检查。

## 验证与限制

使用现有 Python 3.13.5 与官方 core `bd670c47`，不安装环境或构建 wheel。
第一组 221 项通过，另有一条未改动的 PDF 路径测试因 Windows 反斜杠与正斜杠断言失败；
首次命令覆盖了仓库 addopts，漏传 async auto，导致 Office 的 7 项 fixture 错误。
按仓库要求加上 `--asyncio-mode=auto` 后，Office 与原版 runtime prompt 两文件 121 项全部通过，
两组共 342 个不同用例通过。未修改 PDF 断言、放宽 timeout 或删除失败测试。

验证覆盖共享 Todo 注册、提醒、revision、提供方文件系统、中断取消、权限、Office、配置模板，
以及第一批仍保留原版 runtime prompt。相关日志与 JUnit 在仓库外 prompt_capture/runtime 的
`swarm-split-todo-1201` 和 `swarm-split-todo-runtime-1201` 文件中。

前端测试在正式工作区运行，10 项 activity、41 项 store 测试通过；本批 8 个前端文件与该工作区
逐文件核对一致后才沿用结果。本次不把单元测试解释为 SWE-bench、真实远端沙箱或云端抓包验收。
