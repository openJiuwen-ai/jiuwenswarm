---
id: B_20261215_0852_connector-detail-cache-after-save
title: 自定义连接器保存后 detail 缓存不失效，详情页与编辑表单回填旧值
type: B
author: joker320
author_email: 1289657568@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts
  - jiuwenswarm/channels/web/frontend/tests/connectorStoreDetailCache.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 补齐 invalidateDetail 注释既有操作清单在 registerCustom 的漏调，无独立设计。
---

# 自定义连接器保存后 detail 缓存不失效修复记录

## 现象与影响

社区 issue #8215：编辑自定义连接器保存成功后，详情页仍显示修改前的 url/headers 等旧值；再次打开编辑表单也回填旧数据，用户以为保存没生效而重复提交。只有当保存后的自动连接真正达到 connected 时旧值才会消失——连接停在等授权（credentials_required）或失败时，旧缓存一直存活。

## 关联设计与当前契约

无独立 D。connectorStore 的 detailCache 契约（invalidateDetail 注释与文档 §5.2.1）：connect/disconnect/enable/disable/registerCustom 成功后，name 对应的 detail 缓存（含 tools）必须失效，且要同时删除裸键 `name` 与全部 source 限定键 `*:name`（企业目录同名连接器按 source_id 分槽）。此前 registerCustom 是唯一漏调 invalidateDetail 的操作。

## 根因与修复决策

registerCustom 保存后复用 connect() 完成自动连接，而 connect() 只在 response.type==='connected' 分支失效缓存；保存成功但连接未达成（等授权/失败）时没有任何路径删缓存，detailCache 里的旧条目继续被详情页（loadDetail 命中缓存直接 return）与编辑表单消费。修复：registerCustom 在 connect 返回后的函数式 set 里无条件调 invalidateDetail(state.detailCache, params.name)，成功路径全覆盖，不依赖连接结果。拒绝备选：在 connect() 的非 connected 分支也失效缓存——会把"探活失败但配置未变"的场景也清缓存，扩大无关刷新面。

English: registerCustom now always drops the name's detail-cache entries (bare and source-scoped) after save, regardless of the follow-up connect result; previously only a connected outcome invalidated them.

## 回归证据与适用范围

基线 upstream/develop fbc12d5a0（rebase 后含分页改造 loadList('mine',{reuseParams:true})）。自动化回归（评审 CR-12422-002 后补）：`npm run test:connector-store-detail-cache` 2/2 通过——预置裸键+source 限定旧条目，stub connect 返回 credentials_required，断言两键被删、其他连接器缓存不受牵连、successMessage 选 mcpCreated；另含 connected 路径对照（mcpCreatedAndConnected）。
桌面端实测在 MR 合入前补充；未验证范围：企业目录多 source 同名连接器的真机编辑流。registerCustom/connect 缓存路径或 detailCacheKey 规则变更时重跑上述回归。

## 防错模式与资料同步

"操作成功后必须失效缓存"这类清单式契约，新增操作入口时容易漏项；本修复把清单最后一项补齐，并由回归测试锁定 credentials_required 这一最易漏的中间态。invalidateDetail 注释中的操作清单为事实源，本文档是其留档锚点。

## 遗留与后续

- #8215 桌面端实测未完成（验证环境被三连修复分支占用），合入前需补一轮编辑保存→详情页/表单回显核对。
- rebase 提示：顶层 INDEX 与 bugfix/INDEX 的登记行与 MR 12410 的文档行插入同一区段，后合入者需 rebase 时保留两行。
