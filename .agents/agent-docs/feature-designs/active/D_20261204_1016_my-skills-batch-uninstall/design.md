---
id: D-20261204-1016-my-skills-batch-uninstall
title: 我的技能批量卸载设计方案
slug: my-skills-batch-uninstall
status: in-development
stage: active
approved-date: 2026-12-04
author: william9200000
author_email: wangchen309@h-partners.com

reviewers: []
created: 2026-12-04
updated: 2026-12-04
domain: tooling
modules:
- web-ui
- agent-server
- skill-management
- enterprise-skills
tags:
- skills
- uninstall
- web
scope: Web「我的技能」列表增加批量卸载。新增 skills.uninstall_batch，逐项复用现有卸载；单条卸载、详情页卸载、TUI 与技能广场不改协议。
related: []
type: D
files: []
legacy_module_refs:
- jiuwenswarm/channels/web/frontend
- jiuwenswarm/server
- jiuwenswarm/server/runtime/skill
- jiuwenswarm/common
- jiuwenswarm/extensions/runtime_management_extension
legacy_path: .agents/agent-docs/designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md
module_note: 按原文职责关联既有登记模块；原声明的公共配置、测试、脚本及资源影响路径保留于 legacy_module_refs 和 files，不作为独立业务模块。各模块的具体边界以原文及实际文件清单为准。
legacy_module_decisions:
  jiuwenswarm/common:
    disposition: mapped
    targets:
    - skill-management
    reason: 技能批量卸载的消息字段与入口服务，已有 skill-management 明确覆盖。
  jiuwenswarm/extensions/runtime_management_extension:
    disposition: mapped
    targets:
    - skill-management
    reason: 本批涉及的文档均明确是技能卸载、批量卸载或列表分页；SkillManager/skills handler 与 skill-management 定义一致。只为这些文档承接旧适配层引用，不把整个扩展目录全局归到技能管理。
---

# 我的技能批量卸载设计方案

## 1. 设计定位与阅读说明

本文给出 Web「技能 → 我的技能」列表的批量卸载方案：用户一次勾选多张技能卡片，确认后由新接口逐项卸载，并看到哪些已删除、哪些失败。

先看第 2 章的当前行为与本次边界，再看第 4 章为什么新增批量接口、为什么允许部分成功。接口字段以第 5.3 节为准，页面状态以第 5.6 节为准。本文是开发前草案，尚未评审；实施、偏差和验证结果以后写入 features，不回填本文。

## 2. 背景、目标与范围

### 2.1 背景与问题

「我的技能」今天只能一次卸载一个技能。列表卡片菜单和详情页都会调用 `skills.uninstall`，确认框是 `window.confirm`。服务端对应 `SkillManager.handle_skills_uninstall`：按名称删除技能目录、安装账本和启用配置。内置技能与预置技能会拒绝；仍被技能包引用的成员会拒绝；目录没有删掉时返回失败，账本保留。这些规则来自当前实现，以及 `B_20261201_1448_skill-uninstall-remove-failure`、`B_20261103_0936_skill-action-param-type-validation`。

因此用户要清掉多个本地技能或自行安装的技能时，只能反复点菜单、确认、等待刷新。批量如果只在页面上循环调用单条接口，会把同一次操作拆成多次确认和多次刷新，技能包和它的成员还会因为删除顺序互相挡住。

已核对的调用链：

- 页面：`SkillPanel` 的 `handleUninstall` 发送 `skills.uninstall`，名称取已安装插件的 `plugin_name`，没有插件名时用技能 `name`。内置和预置卡片不展示卸载菜单（`isAdminManagedSkill`）。
- 开源与 WebSocket：`ReqMethod.SKILLS_UNINSTALL` 经 `dispatch` 和 `management_routes` 进入 `handle_skills_uninstall`。
- 企业 HTTP：浏览器登记为 `POST /skills/actions/uninstall`；南向 `pod_rest_map` 把它收成 `DELETE /skills/{name}`。路径上必须有名称，缺名称会在网关组装阶段失败（`B_20261124_1704_skills-uninstall-missing-name-400`）。
- `handle_skills_web_uninstall` 是另一条带租户校验的入口，当前卡片卸载没有走到它。

### 2.2 目标与关键场景

用户在「我的技能」列表用一次确认卸掉当前可卸载的多个技能。内置和预置仍然不能卸。已经删掉的项从列表消失；失败项留在列表里，并说明原因。单条卸载的成功与失败语义保持不变。

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 列表里有多个可卸载技能，用户想一次去掉 | 每个技能单独确认、单独请求、单独刷新 | 进入勾选，确认一次，结束后列表只保留未成功的项 |
| 勾选里同时有可卸载技能和内置/预置技能 | 内置/预置没有卸载入口 | 内置/预置不能勾选；若请求里仍然带上，该项失败，其他项继续 |
| 勾选了一个技能包，以及只存在于该包内的成员 | 成员在包还在时不能单独卸载 | 先卸包；成员已随包目录消失时，该项记为成功 |
| 只勾选仍被技能包引用的外部成员，没有勾选包 | 单条卸载返回仍被技能包引用 | 批量里该项同样失败，包和其他技能保持原样 |
| 其中一个目录被占用，其余可以删除 | 单条失败时不删除账本 | 该项失败且文件还在；同批其他项的结果各自成立 |
| 请求不是合法的技能列表，或超过 50 个 | 无批量入口 | 整单拒绝，不删除任何技能 |

### 2.3 本次范围与非目标

- 本次包含：Web「我的技能」列表的勾选、全选、确认、进度和结果；新方法 `skills.uninstall_batch`；开源 WebSocket 与企业 HTTP 都能到达同一处理函数；中英文文案；用户文档里的卸载说明补上批量入口。
- 本次不包含：技能广场、技能图谱、技能详情页的批量操作；TUI `/skills uninstall`；修改单条 `skills.uninstall` 的路径、参数和成功条件；物理回收站或卸载撤销；跨用户、跨租户的批量管理。

### 2.4 术语与上下文（按需）

- **卸载**：从当前用户的技能目录移除该技能，并清掉安装账本和启用配置。页面上的「批量删除」用这一现有语义，按钮文案用「卸载」，与卡片菜单一致。
- **可卸载技能**：不是内置、也不是预置的已安装技能，含本地技能、用户安装技能，以及非内置/预置的技能包。判定与今天是否展示卸载菜单相同。
- **技能包**：目录被识别为标准技能包或容器技能包。包内成员可能没有独立目录，外部成员是包点名、但目录在包外面的技能。
- **部分成功**：同一次请求里，有的项已经删除，有的项没有删除。已删除的项不因为同批其他失败而恢复。

## 3. 设计约束、假设与待决问题

- 已确认约束与依赖：批量的每一项必须走现有 `handle_skills_uninstall`，从而继续拒绝内置/预置、拒绝仍被技能包引用的成员，并在目录删除失败时保留账本。企业南向不能把批量名称放进 `DELETE /skills/{name}`，否则缺名称或多项名称会重复 `B_20261124_1704` 那类组装错误。名称和 `origin` 的类型不合法时，在删除之前拒绝；这与 `#5882` 的单条校验同一原则。终端可见文案同时提供中文和英文。
- 关键假设：一次批量由当前会话的使用者发起，权限与单条卸载相同，不新增管理员角色。技能包成员是否「只活在包目录里」，可以用删除前的 `referencing_skillpacks` 和删除后的「未找到」结果判断。该假设若在某种包形态上不成立，影响的是该项被显示成「未找到」还是「已随包删除」，不改变目录的实际删除方式。
- 待决问题：无独立的技术分叉。第 4 章的选择是本草案的目标；在确认前不视为已批准。若确认时要改成整批回滚、或把入口放到详情页，需要先改本文再实现。

## 4. 总体方案与设计取舍

### 4.1 方案概览

页面在「我的技能」列表增加勾选模式。确认后提交一个 `skills.uninstall_batch` 请求，正文是技能项列表，不把名称放进 URL 路径。服务端先做整单校验；校验通过后只读地分出技能包，先卸载技能包，再卸载其余项。每一项调用现有卸载。返回与请求顺序一致的逐项结果。页面按结果刷新列表：全部成功则退出勾选；有失败则留下失败项并显示原因。

```mermaid
flowchart LR
  user[我的技能列表] --> pick[勾选可卸载技能]
  pick --> ask[一次确认]
  ask --> api[skills.uninstall_batch]
  api --> check[整单校验]
  check -->|不合法| stop[不删除并返回错误]
  check -->|合法| packs[先卸载技能包]
  packs --> rest[再卸载其余技能]
  rest --> done[按原顺序返回逐项结果]
  done --> list[刷新列表并展示结果]
```

箭头表示一次用户操作里的先后关系。整单校验失败时不会进入后面的删除。技能包与其余技能之间不是同一个文件系统事务，前面的包一旦删除成功就不会因后面的项失败而恢复。

### 4.2 关键决策

#### D-01 新增批量方法，逐项复用现有卸载

- 选择与依据：新增 `skills.uninstall_batch`。删除动作仍调用 `handle_skills_uninstall`，不复制一套删目录和清账本的逻辑。现有单条规则已经覆盖内置、预置、技能包引用和目录删除失败。
- 代价与成立条件：批量接口本身没有新的删除能力。现有卸载的限制会原样出现在逐项结果里。
- 实现体现：第 5.2 节、第 5.3 节、验证 `batch-uninstall-V-01` 至 `V-04`。
- 相关候选：R-01、R-02。
- 确认依据：草案，待确认。

#### D-02 允许部分成功，整单不合法时一项都不删

- 选择与依据：目录删除已经发生后，现有实现不能把技能文件和账本一起回滚。`B_20261201_1448` 要求目录没删掉就不能报成功。因此合法批量按项提交；请求结构、类型或数量不合法时，在第一次删除之前返回错误。
- 代价与成立条件：调用方必须阅读逐项结果，不能把 `success: false` 理解成「一个都没删」。超时或连接断开时，已经提交的项保持已删除。
- 实现体现：第 5.3 节、第 5.8 节、验证 `batch-uninstall-V-03`、`V-05`、`V-06`。
- 相关候选：R-03。
- 确认依据：草案，待确认。

#### D-03 先卸技能包，再把「随包消失」的成员记为成功

- 选择与依据：成员在包还存在时会被 `SKILL_REFERENCED_BY_PACK` 挡住。容器包成员的目录在包目录里面，包删除后成员再卸会得到「未找到」。批量在删除前记录每个名称被哪些包引用；包卸载成功之后，若该项返回未找到，且引用它的包已在本请求中卸掉，则该项改为成功，并带 `removed_with_pack: true`。
- 代价与成立条件：这个改写只发生在同一次请求、且只改写「未找到」。其他失败码保持失败。单条卸载的返回值不改。
- 实现体现：第 5.7 节、验证 `batch-uninstall-V-07`、`V-08`。
- 相关候选：无。按请求原顺序逐项卸载会让「包 + 成员」稳定失败，所以没有把该顺序当作可接受方案。
- 确认依据：草案，待确认。

#### D-04 页面只勾选今天允许卸载的技能，服务端仍自行拒绝

- 选择与依据：勾选范围与 `isAdminManagedSkill` 一致：内置和预置显示禁用勾选，并提示不能卸载。服务端不信任勾选结果，仍然执行现有拒绝。全选只作用于当前筛选、搜索和类型胶囊下可见且可卸载的卡片。
- 代价与成立条件：筛选条件变化时清空已选，避免用户在看不见的集合上确认删除。
- 实现体现：第 5.6 节、第 5.11 节、验证 `batch-uninstall-V-09`。
- 相关候选：无。
- 确认依据：草案，待确认。

#### D-05 一次最多 50 项，页面等待 120 秒

- 选择与依据：现有 Web 请求默认约 15 秒。目录删除在文件被占用时会重试，50 项连续删除用 120 秒作为这一次请求的等待上限。超过 50 项的请求在删除前拒绝。页面上超过 50 的勾选不能点卸载，由用户减少勾选后再提交，不自动拆成多次请求。
- 代价与成立条件：50 是次数上限，不是耗时保证。120 秒内没有响应时，页面把结果视为未知并刷新列表。
- 实现体现：第 5.3 节、第 5.8 节、验证 `batch-uninstall-V-05`、`V-10`。
- 相关候选：R-04。
- 确认依据：草案，待确认。

#### D-06 批量正文携带名称和可选 origin，南向使用无路径占位符的 POST

- 选择与依据：企业单条卸载的南向是 `DELETE /skills/{name}`，只能表达一个路径名称。批量使用 `POST /skills/actions/uninstall-batch`，名称在正文的 `items` 里。有 `origin` 时按名称加 origin 定位，避免同名技能删错；定位规则在 origin 非空时复用 `_find_web_uninstall_installation` 的账本兜底，命中后再把规范化名称交给 `handle_skills_uninstall`。origin 为空时与今天卡片卸载一样，只按名称调用 `handle_skills_uninstall`。
- 代价与成立条件：origin 非空但账本无法唯一命中时，该项失败，不退回成「只按名称删另一条」。
- 实现体现：第 5.3 节、验证 `batch-uninstall-V-02`、`V-11`。
- 相关候选：R-02。
- 确认依据：草案，待确认。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 页面循环调用 `skills.uninstall` | 不新增协议，每项一次现有请求 | 确认、刷新和失败提示会被拆开；页面无法先卸包再解释「未找到」；企业路径仍然一次只能带一个名称 | 产品改为「逐项确认」时可以不用批量接口 |
| R-02 / D-01、D-06 把 `skills.uninstall` 的 `name` 扩成数组 | 少一个方法名 | 单条调用方和 `DELETE /skills/{name}` 都按一个名称解析；数组会改变现有契约，并再次碰到路径占位符 | 单条南向改为正文传名、且所有调用方一起迁移时 |
| R-03 / D-02 整批成功才提交，失败则恢复已删技能 | 用户看到的要么全删、要么全留 | 现有卸载在目录删除成功后就清账本，没有恢复事务；把失败伪装成全未发生会违反目录删除失败必须报失败的规则 | 出现独立的技能目录快照与恢复机制之后 |
| R-04 / D-05 前端按 50 项自动分批连续提交 | 用户可以一次勾选超过 50 项 | 前一批已删除、后一批超时时，结果比单次上限更难解释 | 批量改为可查询的后台任务之后 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 责任 | 不承担 |
| --- | --- | --- |
| `SkillPanel` | 勾选、确认、提交、展示逐项结果、成功后刷新列表 | 不判断目录是否真的删除，以接口结果为准 |
| `webHttpClient` / WebSocket 分发 | 把 `skills.uninstall_batch` 送到现有技能处理入口 | 不在网关拆成多次 `DELETE /skills/{name}` |
| `SkillManager.handle_skills_uninstall_batch` | 校验、排序、调用现有卸载、整理逐项结果 | 不实现另一套删目录逻辑 |
| `handle_skills_uninstall` | 单项的定位、拒绝、删目录、清账本 | 不知道自己处于批量中 |

必须保持的保证：

1. 整单校验失败时，技能目录、安装账本和启用配置都与请求前相同。
2. 某一项只有在现有卸载返回成功，或满足 D-03 的「随包消失」改写时，批量结果才把该项标为成功。
3. 单项返回目录删除失败时，该项账本仍在，与 `B_20261201_1448` 相同。
4. 内置和预置在批量中仍然不可卸载。
5. 单条 `skills.uninstall` 的请求和成功响应字段保持现状。

### 5.2 关键类与函数设计（按需）

不新增类。批量处理放在现有 `SkillManager` 上。页面把纯判断抽成独立函数，便于按现有前端测试方式验证，不把批量规则写进 `PageCard`。

#### 5.2.1 关键类定义与说明

无新增类。`PageCard` 已有 `selected`，勾选模式下用它反映是否选中。勾选框由 `SkillPanel` 放在卡片旁，不给 `PageCard` 增加批量业务属性。

#### 5.2.2 关键函数定义与说明

| 函数 / 所属模块 | 完整签名与变更类型 | 职责与调用方 | 输入输出及行为约束 |
| --- | --- | --- | --- |
| `SkillManager.handle_skills_uninstall_batch` | `async def handle_skills_uninstall_batch(self, params: dict) -> dict`；新增；公开处理入口 | WebSocket 与 HTTP 技能处理在方法为 `skills.uninstall_batch` 时调用 | 见第 5.3 节。校验失败时不调用单项卸载 |
| `SkillManager._prepare_uninstall_batch` | `def _prepare_uninstall_batch(self, items: list[dict]) -> tuple[list[dict], dict \| None]`；新增；内部 | 仅由批量入口调用 | 返回去重后的项，或一个整单错误。去重键为 `(name, origin)`，保留第一次出现的顺序 |
| `SkillManager._classify_uninstall_batch_item` | `def _classify_uninstall_batch_item(self, item: dict) -> dict`；新增；内部 | 删除前只读分类 | 给出是否技能包、解析到的目录、删除前 `referencing_skillpacks` 的包名。不写文件、不改账本 |
| `isBatchUninstallableSkill` | `(skill, enterpriseEdition: boolean) => boolean`；新增；前端内部 | 勾选框是否可点 | 与 `isAdminManagedSkill` 相反。预置和内置返回 false |
| `buildBatchUninstallItems` | `(selected: SkillItem[], installedSkillMap) => BatchItem[]`；新增；前端内部 | 确认后组请求 | `name` 与今天卡片卸载相同：`plugin_name`，否则 `skill.name`。`origin` 仅在卡片上有非空 origin 时带上。按 `(name, origin)` 去重 |

`_prepare_uninstall_batch` 的整单错误在任一删除之前返回。单项名称无法通过路径安全检查时，不把整单判失败，留给现有卸载按项返回失败，这样一项非法名称不会挡住同批其余合法技能。

### 5.3 接口定义与消息契约（按需）

新方法名为 `skills.uninstall_batch`。它是草案契约。

| 入口 / 消息 | 调用方 / 消费者 | 输入与成功结果 | 失败语义 |
| --- | --- | --- | --- |
| `skills.uninstall_batch` | Web「我的技能」勾选确认后调用。开源走 WebSocket；企业浏览器走 `POST /skills/actions/uninstall-batch`，南向同一路径、正文转发 | 处理完成后返回 `results`。全部成功时 `success` 为 true | 整单不合法时 `success` 为 false，且 `results` 为空，没有删除。部分失败时 `success` 为 false，`results` 仍列出每一项 |

请求字段：

| 字段 | 类型、必填与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- |
| `items` | 数组，必填 | 去重后 1 至 50 项。元素必须是对象 | 本次要卸载的技能 |
| `items[].name` | 字符串，必填 | 去空白后非空 | 与单条卸载的名称相同 |
| `items[].origin` | 字符串，可省略 | 出现时必须是字符串；空白视为省略 | 同名安装的来源身份。省略时只按名称查找 |

`items` 不是数组、元素不是对象、`name` 不是非空字符串、`origin` 出现但不是字符串、或去重后为 0 或大于 50：整单失败，`error_code` 分别为 `invalid_params` 或 `batch_too_large`。此阶段不删除。

响应字段：

| 字段 | 类型、必填与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- |
| `success` | 布尔，必填 | 仅当 `results` 全部成功时为 true | 整单是否全部完成 |
| `total` | 整数，必填 | 等于去重后的项数；整单拒绝时为 0 | 实际处理项数 |
| `succeeded_count` | 整数，必填 | 成功项个数 | 含随包消失的项 |
| `failed_count` | 整数，必填 | 失败项个数 | 与 `results` 中失败项一致 |
| `error_code` | 字符串，整单拒绝时必填 | `invalid_params` 或 `batch_too_large` | 只表示整单没有开始删除 |
| `results` | 数组，处理过时必填 | 顺序与去重后的请求顺序一致 | 逐项结果 |
| `results[].name` | 字符串 | 请求中的名称 | 页面用它和 origin 对应卡片 |
| `results[].origin` | 字符串或空 | 与请求一致 | 同名技能的区分 |
| `results[].success` | 布尔 | | 该项是否已不需要再卸载 |
| `results[].error_code` | 字符串，失败时填写 | 见下方对照 | 页面选择文案 |
| `results[].error_message` | 字符串，失败时填写 | 现有卸载的 `detail` 或 `error_message` | 文案键缺失时的兜底 |
| `results[].detail_key` | 字符串，有则填写 | 沿用单项已有键，例如目录忙时的 `skills.inventoryBusy` | 页面优先用它做国际化 |
| `results[].referencing_skillpacks` | 字符串数组，有则填写 | 沿用单项字段 | 说明挡住卸载的包 |
| `results[].removed_with_pack` | 布尔，默认 false | 仅 D-03 改写时为 true | 表示目录随已卸掉的包一起消失 |

单项 `error_code` 由批量层把现有卸载结果收成稳定值，不改单条接口的原始字段：

| 现有卸载结果 | 批量 `error_code` |
| --- | --- |
| `error_code` 或 `code` 为 `prebuilt_not_removable` | `prebuilt_not_removable` |
| `code` 为 `SKILL_REFERENCED_BY_PACK` | `SKILL_REFERENCED_BY_PACK` |
| `error_code` 为 `SKILL_REMOVE_FAILED` | `SKILL_REMOVE_FAILED` |
| `code` 为 `SKILL_INVENTORY_BUSY` | `SKILL_INVENTORY_BUSY` |
| `error_code` 为 `not_found`，或 `detail` 以「未找到 skill:」开头 | `not_found` |
| 其他失败 | `uninstall_failed` |

企业与开源的登记点：

- `ReqMethod.SKILLS_UNINSTALL_BATCH = "skills.uninstall_batch"`
- `dispatch` 的技能处理表和 `management_routes` 指向 `handle_skills_uninstall_batch`
- `pod_rest_map` 增加 `("skills.uninstall_batch", "POST", "/skills/actions/uninstall-batch")`
- 前端 `webHttpClient` 使用同一路径。调用时传入 `timeoutMs: 120000`

批量方法不要求单条卡片请求里没有的 `service_id` / `agent_id`。会话标识仍由页面现有的 `withSession` 附带。

### 5.5 数据模型与事实归属（按需）

批量不新增存储。每一项成功后的事实与单条卸载相同：技能目录移除，安装账本和启用配置去掉，索引按现有卸载刷新。`removed_with_pack` 只出现在响应里，不写入账本。

删除前读取的「被哪些包引用」只用于同一次请求的结果整理。包目录一旦删除，这项读取结果不再代表磁盘上的当前引用。

### 5.6 状态机与生命周期（按需）

页面选择态只存在于「我的技能」列表。详情、广场和图谱不进入该状态。

```mermaid
stateDiagram-v2
  [*] --> Browsing
  Browsing --> Selecting: 点击批量卸载
  Selecting --> Browsing: 取消，或离开我的技能列表
  Selecting --> Confirming: 已选 1 至 50 项并点击卸载
  Confirming --> Selecting: 取消确认
  Confirming --> Submitting: 确认
  Submitting --> Browsing: 全部成功，或结果未知并已刷新
  Submitting --> Selecting: 部分失败，仅保留失败项
  Submitting --> Selecting: 整单拒绝，勾选保持不变
```

| 当前状态 | 输入 / 条件与转移主体 | 下一状态 | 写入 / 事件顺序 | 非法或重复操作 |
| --- | --- | --- | --- | --- |
| 浏览 | 用户点击「批量卸载」 | 勾选 | 不发请求 | 列表仍在加载时按钮不可用 |
| 勾选 | 用户切换筛选、搜索或类型胶囊 | 勾选 | 清空已选 | 清空后卸载按钮不可用 |
| 勾选 | 用户离开「我的技能」或进入详情 | 浏览 | 清空已选 | |
| 提交中 | 响应尚未返回 | 提交中 | 已发出的请求继续 | 不能再次提交，不能改勾选 |
| 提交中 | 全部 `results` 成功 | 浏览 | 先提示成功，再刷新列表 | |
| 提交中 | `results` 里有失败 | 勾选 | 刷新列表；勾选改为仍失败且仍在列表中的项 | 成功项不再保持勾选 |
| 提交中 | 超时或响应无法解析 | 浏览 | 提示结果未知，并刷新列表 | 不根据本地勾选宣称哪些已删除 |

勾选模式下，点击卡片切换勾选，不打开详情。卡片上的单独卸载菜单在勾选模式下不显示，避免同一次操作里夹进另一个确认框。退出勾选后，卡片点击和菜单恢复现状。

### 5.7 正常执行流程

1. 用户在列表进入勾选，勾选可卸载卡片。全选只选中当前可见且可卸载的卡片。
2. 已选数量为 1 至 50 时可以确认。确认框说明数量，并列出不超过 5 个显示名；更多时用「等 N 个」带过。
3. 页面提交 `skills.uninstall_batch`，等待上限 120 秒。
4. 服务端校验并去重。失败则返回整单错误。
5. 对保留下来的项做只读分类：能解析到目录、且该目录是标准技能包或容器技能包的，记为包；同时记录每个名称在删除前被哪些包引用。
6. 先按请求顺序卸载包，再按请求顺序卸载其余项。每一项调用 `handle_skills_uninstall`。origin 非空时，先用 `_find_web_uninstall_installation` 得到规范化名称和 origin，再把这对值传给现有卸载。
7. 若后续项的结果是「未找到」，且它在删除前引用列表中的某个包已在本请求中卸载成功，则把该项改写为成功，`removed_with_pack` 为 true。
8. 按去重后的请求顺序组装 `results`。页面刷新列表。全部成功则退出勾选并提示已卸载数量。存在失败则留在勾选态，只保留失败项，并用该项的 `detail_key`、`error_code` 或兜底说明显示原因。

```mermaid
sequenceDiagram
  participant UI as 我的技能页面
  participant API as 批量卸载
  participant One as 现有单项卸载
  UI->>API: items 含技能包与其成员
  API->>API: 校验，并记录删除前的包引用
  API->>One: 卸载技能包
  One-->>API: 包已删除
  API->>One: 卸载成员
  One-->>API: 未找到
  API->>API: 引用该成员的包已在本请求删除，改写为成功
  API-->>UI: results
  UI->>UI: 刷新列表
```

上图只覆盖「包和包内成员在同一次请求里」的顺序。外部成员在包被卸掉后，现有卸载会找到仍然存在的目录并继续删除，不走「未找到」改写。只勾选外部成员、不勾选包时，现有卸载返回仍被包引用，批量保持该失败。

### 5.8 异常、中断与重试处理

- 提交前失败：整单 `invalid_params` 或 `batch_too_large`。没有目录或账本变化。页面保持原勾选，并提示整单原因。
- 部分步骤成功：`results` 里成功项已经删除，失败项保持原安装状态。页面刷新后只保留失败项的勾选。用户可以修正原因后再次提交，例如先卸掉挡住成员的技能包，或关闭占用文件的程序。
- 超时或结果未知：页面不能从本地勾选推断哪些已删除。提示结果未确认，刷新列表，退出勾选。刷新后仍在的技能可以再次进入批量卸载。
- 重复请求与重试：对已删除的名称再次卸载，现有逻辑返回未找到。批量不把普通的未找到改成成功；只有 D-03 的同请求改写例外。重复的 `(name, origin)` 在一次请求内只处理一次。
- 取消或中断：确认前取消不发请求。请求发出后，页面取消按钮不可用；服务端不提供中途停掉已经开始的单项删除。已调用成功的单项保持已删除。

目录被占用、技能目录正被其他操作锁住、内置/预置、仍被包引用，都是单项失败，同批继续处理后面的项。

### 5.9 并发与一致性（按需）

批量不额外包住整段的目录锁。每一项沿用现有卸载自己的锁和提交点。两项之间，另一次安装或卸载可以插入。因此批量结果描述的是各项完成时的事实，不是请求开始时的冻结快照。

同一页面在提交中拒绝第二次批量，也拒绝同时走卡片上的单条卸载。其他客户端仍可能并发卸载同一技能；后到的一项得到未找到或目录忙，不把前一次已经成功的删除改回失败。

### 5.11 按需专项设计

页面与文案：

- 入口在「我的技能」列表工具栏，详情打开时不显示。按钮文案为「批量卸载」。
- 可卸载卡片显示可操作勾选框。内置和预置卡片的勾选框禁用，悬停说明不能卸载。
- 底部操作条显示已选数量、卸载和取消。已选为 0 或大于 50 时，卸载不可用；大于 50 时说明单次最多 50 个。
- 确认使用现有通用确认框。确认按钮在提交中显示进行中，并禁止重复点击。
- 成功提示：「已卸载 N 个技能」。部分成功：「已卸载 N 个，M 个未卸载」。未知：「卸载结果未确认，请查看当前列表」。
- 失败原因优先使用返回的 `detail_key`。没有键时按 `error_code` 使用下面的文案，再没有则显示 `error_message`。

| `error_code` | 中文 | 英文 |
| --- | --- | --- |
| `prebuilt_not_removable` | 内置或预置技能不能卸载 | Built-in and prebuilt skills cannot be uninstalled |
| `SKILL_REFERENCED_BY_PACK` | 该技能仍被技能包引用 | This skill is still referenced by a skill pack |
| `SKILL_REMOVE_FAILED` | 技能文件未删除，请解除占用后重试 | The skill files could not be removed. Close the program using them and retry |
| `SKILL_INVENTORY_BUSY` | 沿用现有 `skills.inventoryBusy` | 沿用现有英文 |
| `not_found` | 未找到该技能 | The skill was not found |
| `uninstall_failed` | 卸载失败 | Uninstall failed |
| `invalid_params` | 批量卸载请求无效 | The batch uninstall request is invalid |
| `batch_too_large` | 单次最多卸载 50 个技能 | You can uninstall up to 50 skills at a time |

文案键放在 `skills.batchUninstall` 下，同时写入 `zh.json` 与 `en.json`。品牌名和协议字段名不进文案键。

测试定位：

| 元素 | `data-testid` |
| --- | --- |
| 进入批量 | `skill-panel-my-batch-enter` |
| 操作条 | `skill-panel-my-batch-bar` |
| 全选 | `skill-panel-my-batch-select-all` |
| 卡片勾选 | `skill-panel-my-skill-card-batch-checkbox`，`data-variant` 为现有卡片 `listKey` |
| 执行卸载 | `skill-panel-my-batch-delete` |
| 取消勾选 | `skill-panel-my-batch-cancel` |

勾选框在列表中同时存在多个，用卡片已有的 `listKey` 作 `data-variant`。确认框沿用通用确认框已有定位，不另做一套对话框。

安全与授权：批量使用与单条卸载相同的会话和技能处理入口。名称仍由现有 `_safe_path_name` 约束，不能借批量访问技能目录之外的路径。origin 类型不合法时整单拒绝，避免把错误类型收成空 origin 后删到另一条同名技能。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

现有单条调用方保持不动：`SkillPanel` 的 `handleUninstall`、详情页卸载、TUI `skills.uninstall`、企业 `DELETE /skills/{name}`。批量是新增方法和新增页面状态。

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| I-01 | `jiuwenswarm/common/schema/message.py`；`jiuwenswarm/server/dispatch.py`；`jiuwenswarm/server/runtime/agent_adapter/management_routes.py` | 登记新方法，并指向批量处理函数 | 方法能进入技能处理，而不是 `HTTP_METHOD_NOT_HANDLED` |
| I-02 | `jiuwenswarm/server/runtime/skill/skill_manager.py` | 实现校验、分类、顺序卸载和结果整理 | `batch-uninstall-V-01` 至 `V-08`、`V-11` |
| I-03 | `jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py`；`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts` | 登记无路径占位符的 POST | 企业转发不会因为缺少 `{name}` 失败 |
| I-04 | `SkillPanel` 与新建的批量纯函数；`zh.json`、`en.json` | 勾选、确认、结果和文案 | `batch-uninstall-V-09`、`V-10`；locale 键两侧都有 |
| I-05 | `docs/zh/技能.md`、`docs/en/Skills.md` | 在卸载说明中补上列表批量入口 | 与页面入口一致 |

I-01 与 I-03 可以和 I-02 一起完成，页面依赖响应字段稳定后再接 I-04。实现时若发现网关还有本仓 `pod_rest_map` 以外的方法白名单，把同一方法补进该白名单；未登记时的表现是方法无法处理，而不是静默丢弃。

兼容核对：旧的 `skills.uninstall` 请求体只有一个 `name`，处理函数仍是 `handle_skills_uninstall`。批量不读取、不改写这条路径。已安装技能的目录布局和账本格式不变。

### 6.2 文档同步

- spec：当前没有独立的技能卸载 spec。本次契约以第 5.3 节为开发前定义。实现阶段若把该契约收进 spec，引用本设计标识，不在 spec 里复制整篇方案。
- 架构 / 模块约定：不调整模块职责。
- 开发计划：无独立计划。确认后的实施范围、偏差和验收证据记在对应 feature。
- 其他入口：中英文用户文档的卸载小节；前端 locale。TUI 帮助文本不改。

## 7. 兼容与迁移（按需）

- 影响对象：已经在用 `skills.uninstall` 的 Web 卡片、详情页、TUI 和企业 `DELETE /skills/{name}`。已安装的技能数据。
- 处理策略：保留这些入口和数据格式。批量是新方法。旧客户端不认识新方法时，行为与今天相同。
- 必要步骤与失败处置：服务端先登记方法，再开放页面按钮。只发了页面、服务端未登记时，页面按整单失败提示，不本地移除卡片。
- 回退边界：去掉页面按钮并停止调用新方法后，单条卸载仍可用。已经批量卸掉的技能不会因为回退代码而恢复。

## 8. 验证设计与通过条件

本章只定义预期。执行结果以后记在 feature，不写回本文。

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| `batch-uninstall-V-01` | 两个可卸载的普通技能 | 调用批量接口，一次传入两项 | 两项成功；目录和账本都已去掉；列表刷新后不再出现 | 服务端单测，使用临时技能目录 |
| `batch-uninstall-V-02` | 一项可卸载，一项内置或预置 | 同一请求 | 可卸载项删除；另一项 `prebuilt_not_removable`；整单 `success` 为 false | 服务端单测 |
| `batch-uninstall-V-03` | 一项目录删除失败，另一项可删除 | 让现有删除返回失败 | 失败项 `SKILL_REMOVE_FAILED` 且账本仍在；另一项成功 | 服务端单测 |
| `batch-uninstall-V-04` | 只传入仍被技能包引用的外部成员 | 批量只含该成员 | `SKILL_REFERENCED_BY_PACK`；成员目录还在 | 服务端单测 |
| `batch-uninstall-V-05` | 空数组、`name` 为数组、`origin` 为对象、去重后 51 项 | 分别请求 | `invalid_params` 或 `batch_too_large`；技能目录与请求前一致 | 服务端单测 |
| `batch-uninstall-V-06` | 同一请求里同一 `name` 与 `origin` 出现两次 | 发送重复项 | 只删除一次；`results` 只有一项 | 服务端单测 |
| `batch-uninstall-V-07` | 勾选容器技能包及其包内成员 | 同一请求 | 包成功；成员为成功且 `removed_with_pack` 为 true；成员目录不单独残留 | 服务端单测 |
| `batch-uninstall-V-08` | 勾选标准技能包及其外部成员 | 同一请求 | 包先成功；外部成员随后按普通卸载成功，目录被移除 | 服务端单测 |
| `batch-uninstall-V-09` | 列表同时有可卸载技能和内置技能，并带筛选 | 进入勾选、全选、切换筛选 | 内置不可选；全选只含当前可见可卸载项；切换筛选后已选为空；勾选时点击卡片不进入详情 | 前端纯函数测试，加页面人工核对 |
| `batch-uninstall-V-10` | 已选 51 项；另一次在提交中再次点击 | 查看卸载按钮和重复提交 | 超过 50 不能提交；提交中不能发出第二请求 | 前端纯函数与页面核对 |
| `batch-uninstall-V-11` | 两条同名、origin 不同的安装，只传其中一条的 origin | 批量卸载该条 | 只删除 origin 匹配的那条；另一条仍在 | 服务端单测 |
| `batch-uninstall-V-12` | 现有单条卸载用例 | 继续调用 `skills.uninstall` | 请求、成功和目录删除失败的结果与批量上线前一致 | 现有卸载单测 |

前端纯函数放在与 `skillPanelUtils` 同类的测试入口中，覆盖可卸载判断、请求去重和结果到剩余勾选的归并。页面点击、确认和刷新在实现阶段用浏览器走通 `batch-uninstall-V-09` 的主路径。服务端定向测试使用临时目录，不依赖真实企业网关；企业路径登记用路由表测试确认方法对应 `POST /skills/actions/uninstall-batch`。

## 9. 设计风险与已知限制

### 9.1 设计风险（按需）

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| 某种技能包的成员在包删除后仍然留下独立目录，同时卸载返回未找到 | 该项可能被标成随包删除，但目录还在 | 改写只在删除前引用关系包含已成功卸掉的包时发生 | `batch-uninstall-V-07` 检查成员目录已不在；若实现时发现残留，取消该改写并返回未找到 |
| 连续删除接近 50 项且多次碰到文件占用重试，超过 120 秒 | 页面看到未知结果，前面的项可能已经删除 | 提示未知并刷新；不自动分批 | 页面核对超时分支；服务端不把超时当成整单失败回滚 |

### 9.2 已知设计限制

- 单次 50 项。更大规模需要使用者分次确认。
- 请求发出后不能中途取消已经开始的单项删除。
- 批量没有独立的撤销。技能包成员若本来可以靠包内备份恢复，仍走现有单成员恢复，不在本方案里批量恢复。
- 勾选模式不覆盖详情页。详情里仍是一次卸载一个。
- 两项之间没有批量级快照。并发安装或卸载会反映到单项结果里。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-04 | 无（尚未评审） | 依据当前单条卸载实现建立批量卸载草案 | 待确认 | 初稿。范围、部分成功、50 项上限和技能包顺序见第 4 章 |
| 2026-12-04 | 用户 | 确认方案并开始实现 | 确认 D-01 至 D-06 | 按已确认方案进入开发。部分成功、先卸技能包、单次 50 项、按钮文案用「卸载」保持不变 |

## 11. 参考与交接

- 关联设计、架构和 spec：无已有批量卸载设计。行为约束来自当前 `SkillManager.handle_skills_uninstall`，以及 bugfix `B_20261201_1448_skill-uninstall-remove-failure`、`B_20261124_1704_skills-uninstall-missing-name-400`、`B_20261103_0936_skill-action-param-type-validation`。这些记录继续有效；本方案不替代它们对单条卸载的结论。
- 开发交接：确认前不实现。确认时需要接受的选择是 D-01 至 D-06，尤其是部分成功、先卸技能包、单次 50 项、按钮文案用「卸载」。验收场景为 `batch-uninstall-V-01` 至 `V-12`。未决的产品改口（整批回滚、详情页批量、自动分批）会改变目标，需要先修订本文。
- 关联实施归档：尚无。

[实施记录 F_20261204_1044_my-skills-batch-uninstall](../../../features/F_20261204_1044_my-skills-batch-uninstall.md)
