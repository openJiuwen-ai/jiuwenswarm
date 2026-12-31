---
id: B_20261231_1635_skill-picker-marketplace-recommend
title: 手动创建专家或专家团时技能广场缺少未安装的普通技能
type: B
author: dingchi
author_email: dingchi5@huawei.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/adapter.ts
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/client.ts
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/port.ts
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/raw.ts
  - jiuwenswarm/channels/web/frontend/tests/agentManagementClient.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/agentManagementLayout.test.mjs
designs: []
design_note: 修复既有技能选择器对普通市场推荐的查询与合并逻辑，沿用现有技能 RPC 和页签规则，无独立设计。
---

# 手动创建专家或专家团时技能广场缺少未安装的普通技能

## 故障现象

在 `releases/0.2.12` 手动创建专家或专家团，打开“选择技能 → 技能广场”。
独立技能广场中有可安装的普通技能，选择器却只显示内置能力或已安装的市场技能。
测试人员已确认“我的技能”正常。该页签继续展示符合原筛选条件的本地及已安装技能。

关联 [Issue #9222](https://atomgit.com/openJiuwen/jiuwenswarm/issues/9222) 和
[PR !13816](https://atomgit.com/openJiuwen/jiuwenswarm/merge_requests/13816)。

## 根因

专家入口只调用 `skills.list(with_installed=true)`。专家团入口还调用了
`skills.swarmskillshub.recommend`，但指定了团队技能类型 `swarmskill`。
两个入口共用的 `SkillPickerDrawer` 会过滤团队技能，因而即使推荐请求成功，也没有普通技能可供补充。

附件 `logs/channel/web/ws-dev.log` 中，8 次基础查询的 `skills` 数组均只有
`workswarm-builtin`。7 次推荐请求均为团队技能，前两次缓存未命中，后五次各返回 500 条。
例如第 20869–20875 行记录了一组基础列表和推荐请求及响应。全程没有普通技能推荐请求。
定位时需同时核对请求类型、响应内容和页签过滤规则，仅凭响应成功或条目数无法判断可见结果。

## 修复决策

- 两个入口都请求 `marketplaceType: 'skill'`，与独立技能广场“更多”一致，最多取 50 条。
  选择器不接受团队技能，故移除这两个入口的团队推荐请求，保留原有团队技能过滤规则。
- `SkillListOptions` 将 `includeTeamMarketplace` 改为 `marketplaceType`，未指定时只取基础列表。
  `onMarketplaceLoaded(options, cache, refreshMarketplace)` 取代 `onTeamMarketplaceLoaded`。
  先交付基础列表，再异步补充推荐。后台刷新只调用第三个参数，不重查基础列表。
  通过请求序号和工作区范围丢弃迟到的结果。
- 优先读缓存。仅当推荐请求成功、条目为空且缓存为 `miss` 并正在刷新时，再发一次不带
  `cache_mode` 的请求。普通空结果不触发补查，推荐失败时保留基础列表。
- 原合并逻辑会用市场来源及资产信息覆盖同名本地条目，可能改变页签归属。现在按技能 ID
  保留基础条目，只追加新推荐，避免改写来源和安装状态。推荐项明确声明的 `plugin_type`
  与请求类型冲突时跳过，缺失时按请求类型补齐。未安装推荐只在广场展示。

## 验证证据

在发布分支基线 `4149784a75` 上验证修复提交 `b8fd017f0e`。手动验证通过。
在 `jiuwenswarm/channels/web/frontend` 执行以下测试，合计 145 项通过、2 项失败。

| 命令 | 结果 | 覆盖范围 |
| --- | --- | --- |
| `node --test tests/agentManagementClient.test.mjs` | 13/13 | 冷缓存补查、同名去重、安装参数、推荐失败和独立刷新 |
| `npm run test:agent-management` | 119/120 | 两个创建入口打开选择器并切换页签，未安装的普通推荐只在广场出现 |
| `npm run test:agent-group-management` | 13/14 | 专家团管理回归 |

模拟仅有内置能力的工作区时，首次推荐及后台刷新共请求两次推荐，基础列表只请求一次。
两轮结果均保留原有内置项。两个入口的 React 点击用例均通过。

## 遗留

聊天选择器模式锁和卸载、删除确认弹窗两项断言在未修改的基线上也失败，本次未改动这些行为。
若推荐类型、缓存协议或页签筛选规则变化，应重测两个入口，并核对同名本地技能的来源和安装状态。
