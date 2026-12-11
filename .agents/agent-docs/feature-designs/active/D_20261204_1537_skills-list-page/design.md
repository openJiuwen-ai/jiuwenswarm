---
id: D-20261204-1537-skills-list-page
title: 技能列表分页查询设计方案
slug: skills-list-page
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
- skill-management
- agent-server
- web-ui
- enterprise-skills
tags:
- skills
- list
- pagination
scope: 新增只读接口 skills.list_page，在与 skills.list 相同的候选集上分页、搜索、筛选和按名称排序。skills.list 与现有页面、TUI、IM
  不改。
related: []
type: D
files: []
legacy_module_refs:
- jiuwenswarm/server/runtime/skill
- jiuwenswarm/server
- jiuwenswarm/common
- jiuwenswarm/extensions/runtime_management_extension
- jiuwenswarm/channels/web/frontend
legacy_path: .agents/agent-docs/designs/active/D-20261204-1537-skills-list-page/design.md
module_note: 按原文职责关联既有登记模块；原声明的公共配置、测试、脚本及资源影响路径保留于 legacy_module_refs 和 files，不作为独立业务模块。各模块的具体边界以原文及实际文件清单为准。
legacy_module_decisions:
  jiuwenswarm/common:
    disposition: mapped
    targets:
    - skill-management
    reason: 技能列表分页的消息字段与入口服务，已有 skill-management 明确覆盖。
  jiuwenswarm/extensions/runtime_management_extension:
    disposition: mapped
    targets:
    - skill-management
    reason: 本批涉及的文档均明确是技能卸载、批量卸载或列表分页；SkillManager/skills handler 与 skill-management 定义一致。只为这些文档承接旧适配层引用，不把整个扩展目录全局归到技能管理。
---

# 技能列表分页查询设计方案

## 1. 设计定位与阅读说明

本文定义一条新的技能列表查询接口。调用方可以按页取得技能，并用名称、描述、类型和来源缩小结果，再按名称排序。现有 `skills.list` 继续返回全量列表。

先看第 2 章的当前行为和本次边界，再看第 4 章的决定。字段和错误以第 5.3 节为准，筛选与排序规则以第 5.11 节为准。本文是开发前方案；实现、偏差和验证结果以后写入 features，不回填本文。

## 2. 背景、目标与范围

### 2.1 背景与问题

`SkillManager.handle_skills_list` 每次都会做这些事：按参数决定是否同步市场仓库；若内置总目录存在，则重载状态并尝试补齐迁移；在后台线程补登记尚未入账的本地技能；然后扫描本地技能、内置技能和未安装的市场技能。企业版跳过包内未安装内置技能和市场扫描。响应是 `{"skills": [...]}`。`with_installed` 为真时再附上 `plugins`。

Web「我的技能」、聊天里的技能选择、TUI `/skills` 和 IM `/skills list` 都消费这份全量结果。类型、来源和关键字筛选发生在浏览器里。「我的技能」当前关键字只匹配展示名和 `name`，不匹配描述。页面上的来源页签是四类判定，不是原始 `source` 字符串：

- 内置：`source_type` 为 `builtin`，或 `source` 为 `builtin` 且不是 `user` / `prebuilt`。
- 预置：`source_type` 为 `prebuilt`。
- 本地：`source` 为 `local`，或 `origin` 为 `local`，或以 `local:` 开头。
- 用户自装：`source_type` 为 `user`，且不属于本地。

技能很多时，全量响应会变大。现有远程搜索接口 `skills.source.search` 和 `skills.online.search` 查询的是技能源或在线市场，不是这份本地列表。`GET /skills` 已经绑定 `skills.list`，不能把分页参数加到同一路径上而不改变旧接口。

### 2.2 目标与关键场景

新接口返回与 `skills.list` 相同的候选技能，但只返回筛选和排序后的一页。旧接口的参数、响应和调用方保持原样。

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 不带筛选，请求第一页 | 只能拿到全部技能 | 返回最多 20 条，`total` 等于全量条数 |
| 用名称或描述中的一段文字查询 | `skills.list` 不搜索 | 命中 `name`、`display_name` 或 `description` 的技能进入结果 |
| 指定一种来源和一种类型 | `skills.list` 不筛选 | 两项条件同时成立的技能才进入结果 |
| 请求按名称降序的第 2 页 | 不支持 | 按展示名排序后返回该页；页之间不重复、不漏项 |
| 页码超过末页 | 不支持 | `skills` 为空，`total` 仍是筛选后的总数 |
| 页码、类型或来源不合法 | 不支持 | 请求失败，不扫描技能目录 |
| 旧调用方继续调用 `skills.list` | 返回全量，并可附带 `plugins` | 行为不变；多传 `page` 或 `query` 也被忽略 |

### 2.3 本次范围与非目标

- 本次包含：方法 `skills.list_page`；开源 WebSocket 与企业 HTTP `GET /skills/query`；与 `skills.list` 相同的候选集；分页、关键字、类型、来源和名称排序；非法参数在扫描前失败；中英文用户文档各补一句新接口说明。
- 本次不包含：修改 `skills.list` 的参数、响应、市场刷新和 `plugins`；修改「我的技能」、聊天技能选择、TUI 和 IM；按启用或停用筛选；返回 `plugins`；分页时拉取市场仓库；把市场名 `clawhub` 之类当作来源枚举；拼音排序；减少磁盘扫描次数；广场远程搜索。

### 2.4 术语与上下文（按需）

- **候选集**：`skills.list` 扫描后放进 `skills` 的那些条目，包含未安装的市场技能。企业版的候选集仍然不含未安装市场技能和包内未安装内置技能。
- **展示名**：条目的 `display_name`。它为空时，排序和名称匹配回退到 `name`。
- **来源分类**：`builtin`、`prebuilt`、`local`、`user` 四种页签判定。它不等于账本里的原始 `source`。
- **类型**：列表条目上的 `skill_type`。普通技能包含空值和 `skill`。

## 3. 设计约束、假设与待决问题

- 已确认约束与依赖：新接口必须复用 `handle_skills_list` 里的补齐、补登记和三段扫描，避免两套扫描逐渐不一致。企业版分支留在这套扫描内部。`GET /skills` 继续只代表 `skills.list`。查询参数里的数字会以字符串到达 HTTP 层，因此页码同时接受整数和十进制整数字符串。非法参数使用现有 `SkillRpcError`，错误码 `invalid_params`，由技能请求包装成 `ok=false`。本接口不进入安装或卸载后的 agent 重建和技能轨刷新。
- 关键假设：一次查询只读当前用户工作区，权限与 `skills.list` 相同。目录遍历顺序不稳定，所以排序键必须包含 `name`、`origin` 和 `path`，调用方才能靠同一筛选条件下的顺序翻页。该假设若被以后的扫描改成稳定顺序，排序键仍可保留。
- 待决问题：无。第 4 章是本次确认的目标。若以后要让「我的技能」改走本接口，或要按启用状态筛选，先修订本文再实现。

## 4. 总体方案与设计取舍

### 4.1 方案概览

`skills.list_page` 先校验参数。校验失败就返回错误，不扫描目录。校验通过后，用与 `skills.list` 相同的过程生成候选集，但不刷新市场仓库，也不附带 `plugins`。然后依次按来源、类型和关键字过滤，按展示名排序，再切出请求的那一页。

`skills.list` 改为调用同一个候选集函数，然后仍按自己的参数决定是否刷新市场、是否附带 `plugins`，并继续返回全部技能。

```mermaid
flowchart TD
  request[skills.list_page] --> validate[校验参数]
  validate -->|不合法| reject[请求失败且不扫描]
  validate -->|合法| collect[复用 skills.list 候选集]
  collect --> filter[来源、类型、名称或描述]
  filter --> sortByName[按展示名排序]
  sortByName --> slicePage[按页切片]
  slicePage --> response["skills、total、page、page_size"]
```

### 4.2 关键决策

#### D-01 新方法，不扩展旧方法

- 选择与依据：方法名 `skills.list_page`。开源 WebSocket 与企业 HTTP 都使用 `GET /skills/query`。筛选放在查询参数中。`GET /skills` 仍是 `skills.list`。旧方法即使收到 `page`、`query` 等字段也忽略。
- 代价与成立条件：调用方要使用分页就必须改调新方法。旧路径因此保持兼容。
- 实现体现：第 5.3 节和第 6.1 节的路由登记。验证见 `skills-list-page-V-08`。
- 相关候选：R-01。
- 确认依据：2026-12-04 用户确认本方案。

#### D-02 候选集与 skills.list 相同

- 选择与依据：抽出候选集构建，两条接口共用。新接口固定不刷新市场仓库，也不返回 `plugins`。这样分页结果能覆盖旧列表能看见的技能，包括未安装市场技能。
- 代价与成立条件：每一页仍做全量扫描、内置补齐和本地补登记。分页减小的是响应，不是扫描成本。传入 `refresh_marketplaces` 或 `with_installed` 时忽略，不报错，也不因此拉取仓库或返回插件。
- 实现体现：第 5.2 节的两个处理函数。验证见 `skills-list-page-V-01`、`V-09`。
- 相关候选：R-02。
- 确认依据：2026-12-04 用户确认本方案。

#### D-03 来源使用页面页签判定

- 选择与依据：`source` 只接受 `builtin`、`prebuilt`、`local`、`user`。判定与「我的技能」页签相同，而不是比较原始 `source` 字符串。省略表示不按来源过滤。同一技能可以同时满足内置和本地，因为页面上这两个页签也是分别过滤的。
- 代价与成立条件：不能用 `clawhub` 这类市场名直接过滤；市场安装归入 `user`。页面判定若以后改变，本接口要一并修订。
- 实现体现：第 5.11 节。验证见 `skills-list-page-V-04`。
- 相关候选：R-03。
- 确认依据：2026-12-04 用户确认本方案。

#### D-04 类型使用 skill_type

- 选择与依据：`skill_type` 只接受 `skill`、`swarm_skill`、`multimodal_skill`、`skillpack`。`skill` 匹配空值和 `skill`，不匹配另外三类。省略表示全部。
- 代价与成立条件：其他 `skill_type` 只有在不传类型时才会出现。
- 实现体现：第 5.11 节。验证见 `skills-list-page-V-05`。
- 相关候选：无其他候选。
- 确认依据：2026-12-04 用户确认本方案。

#### D-05 搜索命中名称或描述

- 选择与依据：关键字对 `name`、`display_name`、`description` 做大小写不敏感的子串匹配，任一字段命中即可。不搜作者和标签。空白关键字视为没有关键字。去空白后最长 200 个字符。
- 代价与成立条件：与当前「我的技能」只搜名称不同，也与广场搜索包含标签不同。本接口不迁就这两处现有搜索。
- 实现体现：第 5.11 节。验证见 `skills-list-page-V-03`。
- 相关候选：无其他候选。
- 确认依据：2026-12-04 用户确认本方案。

#### D-06 只按展示名排序

- 选择与依据：`sort` 只能是 `name` 或省略，省略也按名称排。主键是非空 `display_name`，否则 `name`，使用 Unicode `casefold`。相同主键再按 `name`、`origin`、`path` 排。`order` 为 `asc` 或 `desc`，默认升序。不按拼音排。
- 代价与成立条件：中文名的顺序是码点顺序。降序反转整条排序键，保证同一筛选条件下顺序稳定。
- 实现体现：第 5.11 节。验证见 `skills-list-page-V-06`。
- 相关候选：无其他候选。
- 确认依据：2026-12-04 用户确认本方案。

#### D-07 页码分页

- 选择与依据：`page` 从 1 开始，默认 1。`page_size` 默认 20，允许 1 到 100。成功响应是 `skills`、`total`、`page`、`page_size`。`total` 是筛选之后、切片之前的数量。超出末页时 `skills` 为空，`total` 不变。参数不合法时整单失败，不返回部分列表。
- 代价与成立条件：调用方用页码而不是偏移量。筛选条件变化后，原先的页码不再指向同一批技能。
- 实现体现：第 5.3 节和第 5.7 节。验证见 `skills-list-page-V-01`、`V-02`、`V-07`。
- 相关候选：R-04。
- 确认依据：2026-12-04 用户确认本方案。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 给 `skills.list` 增加可选分页参数 | 旧调用方不用改方法名 | `GET /skills` 和现有全量消费者会开始解释新参数；不传参数时虽可保持全量，但响应一旦增加 `total` 就不再是原契约 | 所有现有消费者都明确接受新增字段 |
| R-02 / D-02 分页接口跳过补齐和补登记 | 翻页更快，也没有写副作用 | 新接口会漏掉旧接口刚刚补登记的本地技能，两条列表不再一致 | 另有独立的只读快照，且调用方接受与 `skills.list` 不一致 |
| R-03 / D-03 按原始 `source` 和 `source_type` 分别过滤 | 不把页面页签规则放进服务端 | 用户要求的来源分类就是内置、预置、本地和用户自装；原始市场名不能表达这个分类 | 产品改成按市场名筛选 |
| R-04 / D-07 使用 `offset` 与 `limit` | 与部分管理接口的偏移分页一致 | 技能源搜索已经使用 `page` 与 `page_size`，技能列表查询沿用这一对字段 | 调用方已经固定使用偏移量协议 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

- `SkillManager` 生成候选集、校验参数、过滤、排序和切片。
- `ReqMethod`、`dispatch` 和 `management_routes` 把 `skills.list_page` 送到 `handle_skills_list_page`。
- 企业路由表和 Web HTTP 客户端把该方法登记为 `GET /skills/query`。它们不改变 `GET /skills`。
- Web 技能页面、TUI 和 IM 继续调用 `skills.list`。

必须保持：

1. 参数不合法时不扫描、不补登记、不补齐内置目录。
2. 参数合法时，候选集与同一次状态下的 `skills.list` 相同；新接口不因本次请求拉取市场仓库。
3. 来源、类型和关键字同时生效，顺序不影响成员集合。
4. 同一筛选条件下，按页拼接等于排序后的完整结果，页之间没有重复或遗漏。
5. `skills.list` 的全量结果、`plugins` 和市场刷新行为不变。
6. 成功响应里的技能对象与 `skills.list` 的单项是同一结构，不另做精简字段。

### 5.2 关键类与函数设计（按需）

不新增类。`SkillManager` 增加一个查询入口，并把现有列表扫描收成内部函数。

#### 5.2.1 关键类定义与说明

| 类名 / 所属模块 | 变更类型与可见范围 | 职责与边界 | 继承 / 实现 / 组合关系 |
| --- | --- | --- | --- |
| `jiuwenswarm.server.runtime.skill.skill_manager.SkillManager` | 修改；公开处理函数，内部候选集函数 | 提供全量列表和分页查询。不负责页面展示 | 现有类，无新基类 |

##### SkillManager

- 类定义：沿用现有 `SkillManager`。
- 构造与生命周期：不变。查询不新建长期持有的页缓存。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async def handle_skills_list(self, params: dict) -> dict` | 修改内部实现；对外行为不变 | 仍读取 `refresh_marketplaces` 与 `with_installed`。返回全量 `skills`，需要时附带 `plugins` | 与现在相同，含市场刷新、内置补齐和本地补登记 |
| `async def handle_skills_list_page(self, params: dict) -> dict` | 新增公开入口 | 读取第 5.3 节的查询参数。成功时返回一页结果 | 校验失败抛 `SkillRpcError`。成功时副作用与不刷新市场的 `skills.list` 相同，但不附带 `plugins` |
| `async def _collect_listed_skills(self, *, refresh_marketplaces: bool) -> list[dict]` | 新增内部函数 | 执行现在 `handle_skills_list` 里的补齐、补登记和三段扫描 | 由上面两个入口调用。企业版分支留在函数内部 |

过滤、排序和页码解析做成无磁盘访问的内部纯函数，便于单测直接覆盖规则。名称由实现选定，行为以第 5.11 节为准。

### 5.3 接口定义与消息契约（按需）

方法名 `skills.list_page`。WebSocket 参数放在请求 `params`。企业与开源 HTTP 都是 `GET /skills/query`，参数放在查询串。这是目标契约，实现前还没有独立 spec；开发落地时再收进 spec，并引用本设计标识。

| 入口 / 消息 | 调用方 / 消费者 | 输入与成功结果 | 失败语义 |
| --- | --- | --- | --- |
| `skills.list_page` | 需要分页的新调用方。现有页面不调用 | 成功时 `ok=true`，载荷含 `skills`、`total`、`page`、`page_size` | 参数不合法时 `ok=false`，`code` 为 `invalid_params`。不返回 `skills` |
| `skills.list` | 现有全部调用方 | 契约不变 | 不变 |

| 字段 | 类型、必填与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- |
| `page` | 整数或十进制整数字符串；默认 1 | 大于或等于 1。布尔、小数、数组、对象，以及含符号、小数点或空白的字符串都拒绝 | 从 1 开始的页码。响应原样回传规范化后的整数 |
| `page_size` | 整数或十进制整数字符串；默认 20 | 1 到 100，类型规则与 `page` 相同 | 本页条数上限 |
| `query` | 字符串；省略或空白表示不搜索 | 去掉首尾空白后最长 200。非字符串拒绝 | 匹配 `name`、`display_name`、`description` |
| `skill_type` | 字符串；省略表示全部 | `skill`、`swarm_skill`、`multimodal_skill`、`skillpack` 之一 | 按第 5.11 节匹配 |
| `source` | 字符串；省略表示全部 | `builtin`、`prebuilt`、`local`、`user` 之一 | 按第 5.11 节匹配 |
| `sort` | 字符串；省略等于 `name` | 只能是 `name` | 本版只有名称排序 |
| `order` | 字符串；默认 `asc` | `asc` 或 `desc` | 升序或降序 |
| `skills` | 对象数组；仅成功响应 | 成员结构与 `skills.list` 单项相同 | 当前页 |
| `total` | 整数；仅成功响应 | 大于或等于 0 | 筛选后的总条数，不是本页条数 |
| `session_id`、`service_id`、`agent_id` 及下划线开头的注入字段 | 可出现 | 忽略 | 平台身份，不参与筛选 |
| 其他未知字段 | 可出现 | 忽略 | 避免多传字段导致失败 |
| `refresh_marketplaces`、`with_installed` | 可出现 | 忽略，不刷新仓库，不返回 `plugins` | 这两个能力仍只属于 `skills.list` |

整数字符串去掉首尾空白后，必须是一位或多位数字，可以有前导零。`int` 之后再检查范围。`01` 等于 1。`+1`、`1.0`、`true` 和空字符串都拒绝。省略字段使用默认值。

成功响应不包一层 `success`。错误消息只说明哪个字段不合法，作为诊断文本，不新增前端文案键。

### 5.7 正常执行流程

1. `handle_skills_list_page` 读取 `params`。平台注入字段和未知字段留在原处，不参与校验。
2. 按第 5.3 节校验已知查询字段。任一字段不合法，抛出 `SkillRpcError("invalid_params", ...)`，函数返回前不调用 `_collect_listed_skills`。
3. 调用 `_collect_listed_skills(refresh_marketplaces=False)`。
4. 依次用来源、类型、关键字过滤。三个条件都是保留条件，省略的条件保留全部。
5. 按第 5.11 节排序。
6. 取下标 `(page - 1) * page_size` 起的 `page_size` 条。起点不小于 `total` 时，`skills` 为空数组。
7. 返回四个字段。管理请求层不把本方法列入 agent 重建或技能轨刷新。

`handle_skills_list` 仍先解释自己的 `refresh_marketplaces`，调用同一个候选集函数，再按 `with_installed` 附加 `plugins`。它不读取分页字段。

### 5.8 异常、中断与重试处理

- 提交前失败：参数错误发生在扫描之前，没有补登记、补齐或市场刷新。扫描过程中的既有失败行为与 `skills.list` 相同，例如内置补齐失败时记录日志并继续保留已有技能。
- 部分步骤成功：过滤和切片没有写操作。候选集构建继承 `skills.list` 的补齐和补登记；这些副作用在校验通过后才可能发生。
- 超时或结果未知：本接口没有单独超时。调用方超时后不能用本响应判断目录是否已被补登记，需要再查一次列表。
- 重复请求与重试：相同参数可以重复调用。两次之间若有技能安装或删除，结果可以不同。
- 取消或中断：不新增取消点。请求中断时，已经开始的补登记仍按 `skills.list` 的现有方式结束。

### 5.9 并发与一致性（按需）

本接口不新增锁。并发查询与并发 `skills.list` 一样，可能交错执行补登记。一次响应内部先完成候选集，再过滤和切片，因此同一响应的 `total` 与 `skills` 来自同一次候选集。不同页的两次请求之间没有快照；技能在两次请求之间变化时，调用方可能看到翻页重复或遗漏。这是本版接受的窗口。

### 5.11 按需专项设计

- 算法与规则：
  - 来源 `builtin`：`source_type` 去掉空白后是 `builtin`，或者 `source` 是 `builtin` 且 `source_type` 不是 `user` 或 `prebuilt`。
  - 来源 `prebuilt`：`source_type` 是 `prebuilt`。
  - 来源 `local`：`source` 是 `local`，或者 `origin` 去掉空白后是 `local`，或以 `local:` 开头。
  - 来源 `user`：`source_type` 是 `user`，并且不满足 `local`。
  - 类型 `skill`：`skill_type` 去掉空白后为空或 `skill`。另外三个类型按去掉空白后的精确值匹配。
  - 关键字：对 `name`、`display_name`、`description` 分别 `casefold`，查询串也 `casefold`。任一字段包含查询串即命中。缺字段按空字符串。
  - 排序：主键是非空 `display_name`，否则 `name`，再 `casefold`。后继键是 `name`、`origin`、`path` 的 `casefold`。`desc` 反转整个键的比较方向。
- 外部适配：企业 HTTP 与开源 HTTP 使用同一路径和同一处理函数。南向路径不包含技能名称。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

旧调用、已有会话和已保存列表数据不需要迁移。`skills.list` 的消费者不改请求即可保持原行为。有影响的只是新增路由，旧路由不改。

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| I-01 | `jiuwenswarm/server/runtime/skill/skill_manager.py` | 抽出 `_collect_listed_skills`；`handle_skills_list` 改为调用它；新增 `handle_skills_list_page` 和纯函数规则 | `skills-list-page-V-01` 至 `V-09` |
| I-02 | `jiuwenswarm/common/schema/message.py`、`jiuwenswarm/server/dispatch.py`、`jiuwenswarm/server/runtime/agent_adapter/management_routes.py` | 登记 `skills.list_page`，指向 `handle_skills_list_page`。不加入 agent 重建列表 | 路由注册测试 |
| I-03 | `jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py`、`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts` | 登记 `GET /skills/query`。`GET /skills` 保持 `skills.list` | 路由映射测试 |
| I-04 | `docs/zh/技能.md`、`docs/en/Skills.md` | 各补一句：可用 `skills.list_page` 分页查询技能；页面仍使用全量列表 | 文档核对 |
| I-05 | 新增服务端单测 | 覆盖第 8 章场景。不改 `SkillPanel` | 单测通过 |

实现顺序是 I-01，然后 I-02 与 I-03，最后 I-04 与 I-05。I-05 可以和 I-01 一起写。

### 6.2 文档同步

- spec：当前没有技能列表查询 spec。实现时新增一份短契约，引用 `D-20261204-1537-skills-list-page`，不把本文整篇抄进 spec。
- 架构 / 模块约定：不改模块职责。
- 开发计划：无独立计划。进度和验收证据以后写在关联 feature。
- 其他入口：只补中英文技能用户文档各一句。不改页面文案，不改 TUI 和 IM 说明。

## 7. 兼容与迁移（按需）

- 影响对象：所有现有 `skills.list` 调用方，以及已经使用 `GET /skills` 的企业客户端。
- 处理策略：旧方法和旧路径保留。新能力只出现在新方法上。旧客户端不传新字段，也不读取新字段。
- 必要步骤与失败处置：先上线服务端新方法。未升级的调用方继续使用全量列表。新方法不存在时，调用方得到方法未实现，本地列表不受影响。
- 回退边界：去掉新路由和 `handle_skills_list_page` 即可回退。候选集函数可以留在 `handle_skills_list` 内部。没有数据迁移。

## 8. 验证设计与通过条件

### 8.1 验证设计与通过条件

服务端测试直接调用 `SkillManager`，使用临时技能目录。路由测试只检查登记结果。不要求在浏览器里点击「我的技能」。

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| `skills-list-page-V-01` | 候选技能超过 20 条，不传筛选 | 请求默认参数 | 第一页最多 20 条；`total` 等于同一管理器上 `skills.list` 的 `skills` 长度；条目结构相同 | 单测，临时目录 |
| `skills-list-page-V-02` | 筛选后有多页 | 用相同条件请求相邻两页，并请求超出末页的页码 | 拼接后与一次取出的全部筛选结果一致，无重复、无遗漏；超出末页时 `skills` 为空且 `total` 不变 | 单测 |
| `skills-list-page-V-03` | 技能的名称、展示名、描述、作者、标签各不相同 | 分别用这些字段中的子串查询，并改变大小写 | 名称、展示名、描述命中；作者和标签不命中；空白查询等于不查询 | 单测 |
| `skills-list-page-V-04` | 准备内置、预置、本地、用户自装，以及同时满足内置和本地的条目 | 分别传四种 `source`，再同时传 `source` 与 `skill_type` | 每类只保留对应判定；同时满足内置和本地的条目在两个来源下都出现；两个条件同时成立才保留 | 单测 |
| `skills-list-page-V-05` | 准备普通技能、空 `skill_type`、团队技能、多模态技能和技能包 | 分别传四种类型 | `skill` 含普通技能和空类型，不含另外三类；其余类型精确匹配 | 单测 |
| `skills-list-page-V-06` | 展示名只有大小写不同，并有相同展示名、不同 `name` 的条目 | 请求升序和降序 | 顺序按 `casefold` 后的展示名，其次 `name`、`origin`、`path`；降序是这条键的反转 | 单测 |
| `skills-list-page-V-07` | 任意已有技能 | 传入 `page=0`、`page_size=101`、布尔页码、`skill_type=pack`、超长 `query`、`sort=updated` | 每次都失败，`code` 为 `invalid_params`，候选集函数不被调用 | 单测，替换候选集函数 |
| `skills-list-page-V-08` | 已有 `skills.list` 行为 | 调用 `skills.list` 并额外传入 `page` 与 `query`；再检查路由表 | 仍返回全量；`GET /skills` 不变；`skills.list_page` 对应 `GET /skills/query` | 单测 |
| `skills-list-page-V-09` | 企业版开关打开 | 工作区外存在未安装市场技能和包内未安装内置技能 | 新接口与 `skills.list` 都不返回这些技能；新接口响应没有 `plugins` | 单测 |

## 9. 设计风险与已知限制

### 9.1 设计风险（按需）

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| HTTP 查询串把页码传成字符串，而 WebSocket 传成整数 | 只接受其中一种就会让一条通道不可用 | D-07 两种都接受，并拒绝布尔和小数 | `skills-list-page-V-07` 覆盖两种合法类型和非法类型 |

### 9.2 已知设计限制

- 每次翻页都重新扫描，并可能执行与 `skills.list` 相同的补齐和补登记。
- 连续两页不是同一个快照。
- 来源不能传 `clawhub` 这类市场名。市场安装属于 `user`。
- 中文名称不按拼音排序。
- 不按启用状态筛选，也不返回 `plugins`。
- 页面、TUI 和 IM 在本设计落地后仍使用全量 `skills.list`。用户文档里若仍写着页面可按标签搜索，那是页面文档的既有表述；本接口不搜索标签，也不改页面搜索。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-04 | 用户 | 确认 D-01 至 D-07 | 按确认内容写入草稿；本次不实现 | 用户要求把已确认的分页查询方案写入设计文档 |
| 2026-12-04 | 用户 | 确认开始实施 | 方案保持不变，进入开发 | 用户明确授权按本文实现 |

## 11. 参考与交接

- 关联设计、架构和 spec：无前置设计。邻近的批量卸载设计是 `D-20261204-1016-my-skills-batch-uninstall`，它不改变列表契约，本文也不改变卸载契约。内置目录补齐的现有行为见 `S_01_builtin-catalog`。
- 开发交接：实现范围是第 6.1 节。契约以第 5.3 节和第 5.11 节为准。不要把「我的技能」改成调用新接口。验收场景是 `skills-list-page-V-01` 至 `V-09`。无待决问题。
- 关联实施归档：[F_20261204_1551_skills-list-page](../../../features/F_20261204_1551_skills-list-page.md)。
