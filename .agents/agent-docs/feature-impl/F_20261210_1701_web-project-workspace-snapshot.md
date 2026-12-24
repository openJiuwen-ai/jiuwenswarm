---
id: F_20261210_1701_web-project-workspace-snapshot
title: Web 项目多目录与聊天目录快照
type: F
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules: [jiuwenswarm/channels/web/frontend, jiuwenswarm/server/runtime/session, jiuwenswarm/runtime]
files:
  - jiuwenswarm/server/runtime/session/project_store.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ProjectDirectoryList.tsx
  - tests/unit_tests/runtime/test_session_create_provisioner.py
designs: [D-20261208-1508-multi-root-workspace]
path_time: '17:01'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261210_1701_web-project-workspace-snapshot.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: web-project-workspace-snapshot
path_date: '2026-12-10'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261210_1701_web-project-workspace-snapshot.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: e2601d55e83593927b03e81ce71edc93c09c47d8
  migration_sha256: ba0ea29481b360591423c29f4cf7f1891e4b40267a05367f3194b4b6dc68ade1
- migration_source: .agents/agent-docs/features/F_20261210_1701_web-project-workspace-snapshot.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: e2601d55e83593927b03e81ce71edc93c09c47d8
  migration_sha256: ba0ea29481b360591423c29f4cf7f1891e4b40267a05367f3194b4b6dc68ade1
migration_source: .agents/agent-docs/features/F_20261210_1701_web-project-workspace-snapshot.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: e2601d55e83593927b03e81ce71edc93c09c47d8
migration_sha256: ba0ea29481b360591423c29f4cf7f1891e4b40267a05367f3194b4b6dc68ade1
---

# Web 项目多目录与聊天目录快照

项目登记表保存按顺序排列的主目录和附加目录。两个 Web 新建入口和侧栏编辑器共用文件夹列表。编辑通过既有 `project.rename` 方法提交，服务端在同一把锁内检查版本、同模式同目录同名冲突、目录边界并保存。未指定版本的客户端仍可改名。

创建 Web 聊天时，服务端把 `cwd` 和有序的 `workspace_roots` 存入会话的 `metadata.json`。恢复和后续请求以会话快照为准。只有原主目录的历史聊天保留原主目录。权限组件继续接收本次会话的目录；普通 Web 用户消息中的项目路径由运行时环境块提供。

`runtime.paths` 在 `<environment_context>` 中列出实际 cwd 和目录清单，保留 develop 的其他路径提示。运行时从主目录读取有长度限制的 `AGENTS.md`，沿用已有项目技能发现逻辑。

回归用例 `test_web_project_roots_survive_promotion_and_cold_restore` 创建两个真实项目目录，在 S1 首条消息前交换主附目录，然后新建 S2。它清除会话缓存，检查两者的磁盘数据、请求输入和模型调用前渲染出的提示。

已在独立实例中用 Edge 验证侧栏新建、输入区新建入口、添加和提升目录、取消和保存编辑。通过 Web 网关创建 S1，编辑主目录，刷新后创建 S2，两份会话元数据依次保存了 `orders-api` 和 `orders-web` 作为 cwd。

左侧「项目」按创建时间倒序排列，单独的置顶区仍按置顶顺序展示。编辑器将添加文件夹放在清单末行，附加目录支持悬停、键盘聚焦和触屏切换主目录，行末的 × 可移除文件夹。已在 Edge 验证创建后和刷新后的顺序、逐行悬停、键盘操作及保存后重开。

工作和 Code 模式分别用单 Agent、集群走通了两目录实测。每种组合先后核对初始聊天、提升附目录后重开的原聊天、提升后新建的聊天。每轮使用两份同名文件中的独立随机值，并核对主目录 AGENTS.md 中的标签、运行时环境块及工具返回值。Code 集群需要由 `swarm.code_runtime_prompt` 显式把会话附加目录传给提示词组件；新测试覆盖负责人和成员，以及只有主目录的会话。
