---
id: F_20261221_1527_compose-experience
title: 接入 Symphony 统一路由和编排经验自动执行
type: F
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [symphony-integration]
files:
  - jiuwenswarm/common/i18n/catalog/zh.yaml
  - jiuwenswarm/common/i18n/catalog/en.yaml
  - pyproject.toml
  - uv.lock
  - jiuwenswarm/agents/harness/common/rails/symphony/orchestration_rail.py
  - jiuwenswarm/agents/harness/common/rails/symphony/skillpack_route.py
  - jiuwenswarm/agents/harness/common/tools/symphony_toolkits.py
  - jiuwenswarm/runtime/symphony/service.py
  - tests/unit_tests/symphony/test_experience_routing.py
  - tests/unit_tests/agentserver/test_agent_reload_scope.py
  - tests/unit_tests/agentserver/test_skillpack_direct_route.py
  - tests/unit_tests/agentserver/test_skillpack_inventory_guard_concurrency.py
  - tests/unit_tests/agentserver/test_skillpack_picker_request_context.py
  - tests/unit_tests/agentserver/test_skillpack_route_budget.py
  - tests/unit_tests/agentserver/test_skillpack_route_scope.py
  - tests/unit_tests/test_config.py
  - docs/en/Symphony.md
  - docs/zh/Symphony-技能编排与分发.md
designs: [D-20261221-1454-compose-experience]
design_note: 跨仓设计由 agent-core 维护。
migration_source: .agents/agent-docs/features/F_20261221_1527_compose-experience.md
migration_revision: 19547a49f30c641c6a7b946b1df5d5bef4c59056
migration_blob: f64468a74d7c5a399051aa402cddbaea28839414
migration_sha256: cf4b51ba2a5d5fb3d6c88d505875f6d27ed69969531b4e5244f274072f283149
---

# 接入 Symphony 统一路由和编排经验自动执行

## 实施与取舍

依据 agent-core 的 [D-20261221-1454-compose-experience](https://gitcode.com/openJiuwen/agent-core/blob/d9b35d900264495db0c601b8b82a5255ada13c99/.agents/agent-docs/designs/active/D-20261221-1454-compose-experience/design.md) 和本仓 [S_01_compose-experience](../specs/jiuwenswarm/agents/harness/common/rails/symphony/S_01_compose-experience.md)。保留 SkillPack 本地召回与版本快照，移除独立模型匹配和自动复用问答。由 Rail 把服务端预判与本轮会话绑定，工具层组装会话能力、按需传回普通决策，运行时对接 Core。没有改变包格式、安装、沉淀和工具权限策略。

独立检视后补齐中断时请求身份保持、普通编排避免重复传入候选限制、自动候选预算预检、最后一次调用后的版本校验，以及命令包装器失败判定。停止时只展示可安全摘取的已写入文件、调用名称和原因，保留原工具回执。

## 验证与发布条件

- 2026-12-21，宿主基线 9df5cefce0。提取锁定的 Core 5c6e67e39c773981b38f86527ab1a70bf5045de6，逐一核对与 agent-core 2b1782dcd 涉及的 6 个 Python 文件基线相同，仅覆盖这些文件，并使用锁定的 agent-security e6a70fb 源码。Python 3.12 下 554 项通过。用相同测试集对照原锁定 Core，545 项通过，9 项因缺少新接口跳过。两次均按仓库约定排除 6 项源码静态检查。
- 范围覆盖路由、真实 Agent 的脚本模型调用、编排工具、服务、库存并发、手选、拒绝、权限与澄清中断、执行前失效、执行中版本变化、停止反馈、配置以及专家派发。正常预判后无重复路由，自动命中时无复用问答或新图。
- deepseek-flash 的八个合成任务对照详见 agent-core F_20261221_1520_compose-experience。两组各 8/8 符合预期，路由请求共 14 次降至 8 次，Token 从 7808 增至 7866，路由累计用时从 19.07 秒降至 8.06 秒。仅为单轮路由测量，不含主智能体、图规划或真实工具执行。

## Core 合入后的联调

- [agent-core !4651](https://gitcode.com/openJiuwen/agent-core/merge_requests/4651) 已进入 develop。以 Swarm 57f4b63764 为基线，pyproject.toml 和 uv.lock 从 22d431aa3 同步至 0b0f253130d2b5d740661f2d6e62c51f5430825f。Core 两版本的 pyproject.toml 一致，保留其余依赖。uv lock --offline 和 uv lock --check --offline 均通过，共 343 个包。
- 首次在线解析时 PyPI 连接中断。使用已获取的精确 Git 源码和现有 Python 3.12.13 环境运行定向测试。Core 0b0f25313、agent-security e6a70fb、agent-gateway e5d59d94a 共用当前依赖锁中的版本。660 项通过，排除 6 项源码静态检查。包含自动复用、普通路由复用、并发、中断恢复、状态变化、权限审批、中英文反馈和依赖一致性。未重装全部依赖或构建容器。
- 预判、执行和停止提示跟随回合语言，协议码保持稳定。保留旧 SDK 能力检查以兼容分步升级，旧 SDK 支持手选及普通按需编排。
