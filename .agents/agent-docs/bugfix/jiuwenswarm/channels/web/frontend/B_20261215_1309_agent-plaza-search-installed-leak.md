---
id: B_20261215_1309_agent-plaza-search-installed-leak
title: 专家广场关键字搜索不再混入无关的已安装专家
type: B
author: zhuxiangju
author_email: zhuxiangjv@gmail.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/viewModel.ts
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/agentManagement.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/agentManagementLayout.test.mjs
designs: []
design_note: 恢复专家广场搜索结果与后端查询契约的一致性，不引入新接口或新交互流程。
---

## 复现与影响

在「专家广场」输入关键字搜索时，列表仍会把所有已安装的内置/Hub 专家一并展示出来，即便其名称、描述与分类均与关键字无关；而「专家团广场」搜索结果正常。[GitCode openJiuwen/jiuwenswarm Bug #8230](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8230)（GitHub #15309）。

## 根因与处理

1. `AgentManagementPanel` 的 `loadCatalog({ query })` 并行拉取 `marketplaceCatalog`（携带 `query`，由后端 `_list_equipment_with_hub` / `_matches_market_search` 按关键词过滤）与 `mineCatalog`（`filter: 'mine'`，不携带 `query`，返回全部已安装专家），随后无条件将 `[...mineCatalog, ...marketplaceCatalog]` 合并写入 `state.catalog`。广场视图 `catalogView` 假定列表已由后端过滤（传 `query: ''`），导致 `mineCatalog` 中不匹配的已安装内置/Hub 专家绕过搜索词直接漏入广场列表与分类页签。
2. 新增纯函数 `combineLoadedAgentCatalogs(marketplaceCatalog, mineCatalog, query)`，拆分用于广场展示的 `catalog`（有搜索词时仅保留后端过滤后的 `marketplaceCatalog`）与用于详情/卡片操作/专家团选人的合并查找集合 `lookupCatalog`（保留完整合并，不影响「我的专家」及详情查找）。
3. 新增 `resolveVisibleCategory(selectedCategory, availableCategories)`，在目录加载完成且当前选中分类已不在收敛后的分类页签中时重置为全部，避免「先选分类再搜索」出现错位空列表。
4. 在 `refreshAfterAction` 中保留当前广场搜索词，并在 `CatalogPage` 处于有词搜索态时跳过 `catalogAwaitingItems` 缓存填充加载态。

## 回归验证

- `node --test tests/agentManagement.test.mjs`：43/43 通过（含 `#8230` 广场搜索过滤、命中已安装保留、空结果不泄漏、分类页签收敛与旧分类重置、清空搜索词恢复全量目录断言）。
- `node --test --test-name-pattern="#8230" tests/agentManagementLayout.test.mjs`：1/1 通过。
- `npm run build`（`tsc && vite build`）：0 错误通过。
- 限制：未启动真实后端/Hub 做端到端手工点测；已核对后端 `extension_package_manager.py` 的 `_list_equipment_with_hub` / `_matches_market_search` 过滤契约。
