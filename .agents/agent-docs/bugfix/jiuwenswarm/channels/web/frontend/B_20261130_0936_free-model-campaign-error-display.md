---
id: B_20261130_0936_free-model-campaign-error-display
title: 免费模型配置获取失败被误报为“活动已结束”——四态横幅与错误分类修复
type: B
author: weixin_44262710
author_email: waiti518@163.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/src/components/ModelPicker/index.tsx
  - jiuwenswarm/channels/web/frontend/src/features/free-models/campaign.ts
  - jiuwenswarm/channels/web/frontend/src/features/free-models/campaignError.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/FreeModelsSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/services/authClient.ts
  - jiuwenswarm/channels/web/frontend/src/stores/authStore.ts
  - jiuwenswarm/channels/web/frontend/tests/freeModelCampaignError.test.mjs
designs: []
design_note: 前端展示层缺陷修复，复用现有免费模型横幅、authStore 与模型选择器；无独立设计文档。社区 issue #7238 与 PR !11156 为事实源。
---

# 免费模型配置获取失败被误报为“活动已结束”——四态横幅与错误分类修复

## 现象与影响

限时免费模型配置接口拉取失败（断网、证书异常、上游 5xx 等）时，设置页顶部横幅显示
「活动已结束 / 本期限时免费模型活动已结束，感谢参与」，与实际原因无关：

- 用户被误导为活动真的结束，不会尝试重试，也不会排查网络或证书。
- 横幅没有重试入口，只能刷新整页等待标签页重新可见后的自动重查。
- 模型选择器在活动结束、状态未知时仍显示「获取限时免费模型」入口，点进去没有后续动作。

受影响范围为所有使用 Web 端免费模型入口的部署；问题与活动本身是否结束无关。

## 关联设计与当前契约

Gateway `/api/v1/auth/status` 返回的活动状态只有四态：

- `active`：配置拉取成功且 `is_effective=true`；
- `ended`：配置拉取成功但 `is_effective=false`，这是唯一能渲染“活动已结束”的语义；
- `unavailable`：配置接口拉取失败（网络/证书/HTTP）；
- `off`：`JIUWENSWARM_CONFIG_URL` 关闭，前端不渲染任何入口。

本次把“四态 → 横幅”的映射显式化，并约定 `unavailable` 只能渲染错误横幅。`AuthStatus`
新增的 `errorStatus`/`errorCode`/`errorMessage` 为可选的前瞻字段：后端当前尚未透传，
前端按可选处理，缺失时落到通用文案。无独立设计文档。

## 根因与修复决策

根因是前端把“非 active”一律当作“活动结束”：旧 `FreeModelsSettings` 在
`!campaignActive` 时直接渲染 ended 横幅，`unavailable` 与 `ended` 没有分开。

修复决策：

1. `campaignBannerVariant` 把 `unavailable` 映射为 `error`，仅 `ended` 渲染活动结束横幅。
2. 新增 `campaignError.ts` 纯函数分类矩阵：传输失败 → certificate（495/496/497/526）→
   network（0/502/503/504）→ http（其它非零状态码，保留 `status`）→ config 兜底。
3. `/auth/status` 明确返回 404 时判定为未启用登录/免费模型，置 `off` 并隐藏入口。
4. 错误横幅增加重试按钮，点击重新执行 `refresh()`。
5. ModelPicker 的「获取限时免费模型」入口由 `state !== 'off'` 收窄为 `state === 'active'`，
   并删除已不可达的 `else requestSettingsModule('models')` 分支与导入。
6. 评审 CR-11156-01 跟进：`gatewayFetch` 在客户端上下文切换/取消时主动抛
   `DOMException('...', 'AbortError')`，与网络无关。`classifyTransportError` 不再把
   AbortError 归为 network，而是走 config 兜底；`TypeError` 与其它 `DOMException`
   仍按网络失败处理。

## 回归证据与适用范围

候选版本：PR !11156（初始提交 d610aa7c2，评审修复见同一 PR 的后续提交）。

- 单测：`npm run test:free-model-campaign-error`，9 项全部通过，新增
  AbortError / TypeError / TimeoutError 三条传输错误分类用例。
- 类型检查：`npx tsc --noEmit`，EXIT=0。
- 模型选择器回归：`npm run test:model-picker`，79 项全部通过。
- 手工验证（隔离实例 pr11156，前端 7173，真实 Gateway）：
  - `active`（默认配置）：设置页显示「免费模型 / 去授权」，模型选择器显示「获取限时免费模型」；
  - `ended`（本地 mock 配置返回 `is_effective=false`）：显示「活动已结束」，CTA 消失；
  - `unavailable`（`JIUWENSWARM_CONFIG_URL` 指向不可达端口）：显示「免费模型状态暂不可用 /
    暂时无法获取免费模型配置，请稍后重试。」与「重试」按钮，CTA 消失；
  - certificate/network/http 细分文案通过替换 `/api/v1/auth/status` 响应验证渲染正确。
- 未验证：后端透传 `errorStatus`/`errorCode` 的真实联调（依赖后端后续实现）；企业版上下文
  切换触发 AbortError 的真实场景未复现，仅有单测覆盖。

## 防错模式与资料同步

- 状态枚举必须显式映射到用户可见语义，禁止用“非 X”兜底成某一终态；本 PR 的
  `campaignBannerVariant` 即该模式的落点。
- 错误分类保持纯函数，便于在无浏览器环境下用 Node 测试钉住分类矩阵。
- 中英文 i18n 同步新增 6 个键；PR 描述需声明 `errorStatus` 等前瞻字段依赖后端透传。

## 遗留与后续

- 后端 `/api/v1/auth/status` 尚未透传 `errorStatus`/`errorCode`/`errorMessage`；在透传前，
  证书/网络/HTTP 细分文案只在前端直连失败路径生效。
- 可补充 `refresh()` 的 404→off、失败→unavailable 状态迁移单测，以及 FreeModelsSettings
  四态渲染的组件级测试。
