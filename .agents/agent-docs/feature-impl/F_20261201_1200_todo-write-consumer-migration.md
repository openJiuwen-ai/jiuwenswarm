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
- deploy/adx/conf
files:
- deploy/adx/conf/gateway-config.template.yaml
- jiuwenswarm/agents/harness/code/prompt/code_prompt_builder.py
- jiuwenswarm/agents/harness/code/prompt/code_todo_tool_prompts.py
- jiuwenswarm/agents/harness/code/rails/code_task_planning_rail.py
- jiuwenswarm/agents/harness/code/tools/__init__.py
- jiuwenswarm/agents/harness/code/tools/code_todo_tools.py
- jiuwenswarm/agents/harness/common/rails/avatar_rail.py
- jiuwenswarm/agents/harness/common/rails/permissions/tool_capabilities.py
- jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
- jiuwenswarm/agents/harness/common/tools/todo_compat.py
- jiuwenswarm/agents/harness/common/tools/user_todo_tool.py
- jiuwenswarm/channels/browser/frontend/src/webview/chat.html
- jiuwenswarm/channels/ide/packages/shared-webview/chat.html
- jiuwenswarm/channels/web/frontend/src/components/ChatPanel/toolCategory.ts
- jiuwenswarm/channels/web/frontend/src/features/subagent/subagentNormalizer.ts
- jiuwenswarm/channels/web/frontend/src/features/subagent/subagentActivityPresentation.ts
- jiuwenswarm/channels/web/frontend/src/types/subagent.ts
- jiuwenswarm/channels/web/frontend/tests/subagentActivityPresentation.test.mjs
- jiuwenswarm/channels/web/frontend/tests/subagentStore.test.mjs
- jiuwenswarm/resources/config.team.distributed.leader.yaml
- jiuwenswarm/resources/config.team.distributed.teammate.yaml
- jiuwenswarm/resources/config.yaml
- jiuwenswarm/server/runtime/agent_adapter/code_agent_rail.py
- jiuwenswarm/server/runtime/agent_adapter/interface_code.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- pyproject.toml
- tests/unit_tests/agents/harness/code/test_code_task_planning_rail.py
- tests/unit_tests/agents/harness/code/test_code_todo_tool_prompts.py
- tests/unit_tests/agentserver/permissions/test_auto_decision.py
- tests/unit_tests/agentserver/permissions/test_tool_capabilities.py
- tests/unit_tests/agentserver/permissions/test_tool_decision_facts.py
- tests/unit_tests/agentserver/test_deep_adapter_interrupt.py
- tests/unit_tests/office/test_conversation_capabilities.py
- uv.lock
designs: []
design_note: 按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。
path_time: '12:00'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261201_1200_todo-write-consumer-migration.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: todo-write-consumer-migration
path_date: '2026-12-01'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261201_1200_todo-write-consumer-migration.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: bca0ba7295570c9bda759e90c6af367c2f889033
  migration_sha256: dea6a88f346df4080e1e487c4ce25572ee70e7ddc71aaac194d4b69b9b845217
- migration_source: .agents/agent-docs/features/F_20261201_1200_todo-write-consumer-migration.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: bca0ba7295570c9bda759e90c6af367c2f889033
  migration_sha256: dea6a88f346df4080e1e487c4ce25572ee70e7ddc71aaac194d4b69b9b845217
migration_source: .agents/agent-docs/features/F_20261201_1200_todo-write-consumer-migration.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: bca0ba7295570c9bda759e90c6af367c2f889033
migration_sha256: dea6a88f346df4080e1e487c4ce25572ee70e7ddc71aaac194d4b69b9b845217
---

# 对齐共享 todo_write 的宿主消费链路

## 本批范围

agent-core 已统一为 `TodoWriteTool`，宿主仍引用旧的四工具会在导入和运行时失败。
本批更新官方 core 依赖至 `5eba664c40daed81a1304c2ab6bebbb4d961b153`，同时迁移宿主调用、
权限、配置、前端和测试。保留 Swarm 自有的 Code/Work 原语言政策及非 Todo 文案，下一批再做文字精简；
core 已合入的提示词变化仍会随依赖升级带入。frontmatter 的 files 同时记录本批修改和删除的文件。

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

## 拆分时的验证与限制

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

## 2026-12-01 安装依赖对齐

st_gateway 在 pip 安装阶段遇到不同 Git 来源的同名 E2A 包：Swarm 固定 `10ad4a2e`，
固定 Gateway `47ffa704` 则要求 `15146004`。本轮按用户要求将 Swarm 普通依赖、dev 可选依赖、
uv override 与 sources 中的 E2A 统一为 `15146004031aa4b8328b944491d6c3b8473bcfea`，
Gateway 自身版本不变。同时将全部7处 core 引用更新至本次 fetch 得到的官方 upstream/develop
`5eba664c40daed81a1304c2ab6bebbb4d961b153`，保留各 core extra 的声明。

通过 uv 重新解析锁文件，仍为339个包，只有 core、E2A 的 Git 来源和项目中相应的依赖引用变化，
其他包的版本、来源及两包的依赖内容均保持不变；`uv lock --check --offline` 通过。
首次访问 pypi.org 遇到 TLS EOF 后，使用现有缓存离线解析完成，没有改成镜像地址扩大锁文件差异。

使用现有 Python 3.13.5，将本次新 core 的干净缓存源码加入导入路径，并核对实际导入位置与完整 SHA，
CodeTaskPlanningRail 与共享 Todo 元数据两个文件的26项回归全部通过。没有把旧环境中安装的 core bd670c47
误当成新 core 验证；也没有据此声称安装新 wheel 后或 Linux 容器中的完整运行已通过。

pip 普通安装解析预演通过：使用 `pip install --dry-run --ignore-installed --no-build-isolation`，
通过华为云镜像解析整个项目，不使用 uv override 或 `--no-deps` 绕过依赖。
解析报告确认 core 为5eba664c、E2A 为15146004、Gateway 仍为47ffa704，同名 E2A 不再存在两个来源。
命令、日志和解析报告保存在仓库外 `prompt_capture/runtime/swarm-todo-dependency-align-1201-*`。

本次 pip 预演环境为 Windows/Python 3.13，不能代替 Linux/Python 3.11 的远端 st_gateway；
仍需推送后重跑 CI。上节 core bd670c47 下的历史结果没有改写，本轮没有安装现有环境或构建 wheel。
