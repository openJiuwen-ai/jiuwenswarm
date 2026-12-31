---
id: B_20261231_1559_expert-config-limits
title: 专家与专家团配置写入上限及导入校验（#8005）
type: B
author: dingchi
author_email: dingchi5@huawei.com
modules:
  - agent-runtime
  - agent-server
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentEditor.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentGroupEditor.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/limits.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/tests/agentManagementLayout.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/buildAgentManagementLayout.mjs
  - jiuwenswarm/server/runtime/agent_adapter/management_requests.py
  - jiuwenswarm/server/runtime/assets/adapters/agent.py
  - jiuwenswarm/server/runtime/extension_package_manager.py
  - tests/unit_tests/server/extensions/test_expert_config_limits.py
designs: []
design_note: 本次修复沿用现有专家配置和资产导入协议，补齐写入校验，无独立设计文档。
---

# 专家与专家团配置写入上限及导入校验

[Issue #8005](https://atomgit.com/openJiuwen/jiuwenswarm/issues/8005) · [PR !13803](https://atomgit.com/openJiuwen/jiuwenswarm/merge_requests/13803) · 目标分支 `releases/0.2.12` · 实现提交 `12ca4ed7c8`

## 现象与根因

修复前，直连 RPC 提交 100 个有效技能名、50 名普通成员或 5 万字人设时，原参数校验可以放行。导入 ZIP 时，包体积、文件数及路径检查也无法约束同一人设合并后的长度或团内成员的配置。这些配置可能增加提示词体积、连接数及成员运行开销。复现验证了校验缺口，未测量实际令牌消耗或证明会话耗尽。

创建和编辑时，服务端主要检查非空、技能目录是否存在、成员身份和连接器去重。前端已有的名称、描述长度限制无法约束直接请求。导入路径从清单和文件构造配置，绕过了表单校验。

## 修复决策与适用入口

服务端在正式写入前拒绝超限配置，前端在确认选择或保存时提示并保留输入。以下七条调用路径共用包管理层的限制。该发布分支没有专家团编辑接口。

| 对象 | 创建 | 编辑 | 本地导入 | 统一资产导入 |
| --- | --- | --- | --- | --- |
| 专家 | `agent_templates.create` | `agent_templates.update` | `agent_templates.import_local` | `assets.import`，`kind=agent_template` |
| 专家团 | `agent_groups.create` | 无 | `agent_groups.import_local` | `assets.import`，`kind=agent_group` |

### 七项上限

等于上限时允许通过本项检查。表单提交的名称、描述、人设和团队指令先去除首尾空白。

| 字段 | 上限 | 计数规则 |
| --- | ---: | --- |
| 名称 `name` | 50 | UTF-16 代码单元，与 Web 表单 maxlength 一致。导入优先使用 display_name |
| 描述 `description` | 2,000 | UTF-16 代码单元，导入同时检查 display_description |
| 专家人设 `persona` | 32,768 字节 | UTF-8 编码，同一语言的文件按加载器规则合并后计数，包含分隔符 |
| 团队指令 `instruction` | 32,768 字节 | UTF-8 编码，创建时取专家团表单的 persona，导入时读取清单指令 |
| 技能 `skills` | 50 | 检查包声明，并对每名成员按加载器合并自身技能与共享技能后的数量检查，含团长 |
| 连接器 `mcps` | 20 | 按包内不同的绑定名称计数，重复引用同一连接器只计一次 |
| 成员 `members` | 20 | 含团长，创建时最多 19 名普通成员，导入时按 agents 名册计数 |

导入时各语言版本分别校验，专家团还检查成员子包。两个各 16,384 字节的同语言 Markdown 文件由两个换行符连接后共 32,770 字节，因此会被拒绝。排查时可对照服务端 `_EXPERT_LIMITS` 和前端 `EXPERT_LIMITS`。

直接请求超限返回 `EXPERT_CONFIG_LIMIT_EXCEEDED`，通过 `detail_key` 和 `detail_params.limit` 标识字段与上限。统一导入保留 `ASSET_INVALID_PACKAGE`，在 `details` 中携带同样的信息。界面按 `agentManagement.limits.*` 显示中英文提示。

普通插件复用部分基础校验函数，因此只在专家和专家团写入路径增加限制。已有配置不主动清理或截断，重新保存时须满足上限。此次未调整运行时技能召回、上下文预算或 agent-core。

## 回归证据

在 Windows 上，基于 `5fdaf58850` 的实现提交包含 14 个后端用例和 1 个 React 表单用例，提交前复跑全部通过。

- 后端执行 `python -m pytest -o addopts= -q tests/unit_tests/server/extensions/test_expert_config_limits.py`。覆盖边界、直连 RPC、编辑失败保留原文件、导入失败不落盘、团长与共享技能计数、成员子包及普通插件绑定 21 个连接器仍可创建。
- 前端在 `jiuwenswarm/channels/web/frontend` 执行 `node tests/buildAgentManagementLayout.mjs` 后，运行 `node --test --test-name-pattern="expert editors reject oversized drafts" tests/agentManagementLayout.test.mjs`。超限不触发保存，修正到边界值后可保存。
- 人设长度手测通过。隔离工作空间内通过 `assets.import` 导入 ZIP，32,768 字节成功，32,769 字节被拒绝且未留下专家目录。
- 较早基线 `2ff4efaa76` 上扩大回归范围时，4 个 Windows 长路径比较断言和 2 个前端源码断言失败。6 项均在未修改基线上复现，与上述新增用例分开统计。

调整上限、语言选择、文件合并或共享技能去重规则时，应同时复核表单与服务端边界，并重跑直接调用和 ZIP 导入用例。
