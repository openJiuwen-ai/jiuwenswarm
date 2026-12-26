---
id: B_20261215_1612_connector-edit-success-toast
title: 自定义连接器编辑保存成功 Toast 恒提示"已创建成功"，文案不分编辑/创建场景
type: B
author: joker320
author_email: 1289657568@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/RegisterMcpPage.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/tests/connectorStoreEditToast.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 对齐 successKey 常量表既有分场景 i18n 文案键惯例的局部修复，无独立设计。
---

# 连接器编辑保存成功文案分场景修复记录

## 现象与影响

issue #8214（Windows 桌面客户端 0.2.10）：编辑已有自定义连接器并保存成功后，绿色 Toast 恒提示"连接器已创建成功。"/"连接器已创建并连接成功。"——编辑场景播报"已创建"，语义错误，用户易误以为发生了重复创建。用户可见的行为级缺陷，创建流程文案正确不受影响。

## 关联设计与当前契约

无独立 D。registerCustom 成功文案契约：场景文案键集中在 successKey 常量表（connectorMarket.toast.* i18n 键），成功路径以 store.successMessage 写键名、顶层绿色 Toast 按键渲染；创建场景 mcpCreated/mcpCreatedAndConnected 两变体（连接成败）。编辑场景判定沿用 RegisterMcpPage 既有 editName 非空约定。

## 根因与修复决策

编辑与创建共用 registerCustom action 且无场景参数，成功路径硬编码创建文案键。修复：registerCustom 增加 options.isEdit 场景参数（缺省 false，创建路径零变化），successKey 新增 mcpUpdated/mcpUpdatedAndConnected（"连接器已保存成功。"/"连接器已保存并连接成功。"），RegisterMcpPage 编辑模式传入 isEdit。拒绝备选：前端按 isEdit 改写 mcpCreated 键的文案——破坏 i18n 键与场景一一对应，测试也无法按键名断言。影响面：与 !12422（已合并，detailCache 失效）在同一 set 块并存——函数式 set 同时写 detailCache 与 successMessage，两修复互不遮蔽。

English: registerCustom gained an options.isEdit flag; edit-save success now toasts "saved successfully" (mcpUpdated/mcpUpdatedAndConnected keys) instead of the create-flow wording (#8214).

## 回归证据与适用范围

基线 develop fa3f9cf36（!12422 合入后 rebase，registerCustom 成功块保留 invalidateDetail 与 isEdit 选键两者）。`npm run test:connector-store-edit-toast`（tests/connectorStoreEditToast.test.mjs）断言 isEdit × 连接成功/失败共 4 种组合的 successMessage 选键，以 i18n 键名断言不依赖 locale，2/2 绿；交叉运行 `npm run test:connector-store-detail-cache` 确认 !12422 缓存失效行为不受影响。registerCustom 成功路径或 successKey 表变更时重跑上述两脚本。

## 防错模式与资料同步

用户可见文案分场景必须落在独立 i18n 键上，禁止按键改写文案；测试断言键名而非渲染文案。本文档为 registerCustom 场景参数（options.isEdit）与文案键矩阵的留档锚点。评审 SF-12416-001 指出行为级修复未归档，本文档与顶层 INDEX、bugfix/INDEX 登记行按 !12291 先例手工单行插入补齐。

## 遗留与后续

- 桌面端实测未做（4 种选键已由自动化用例锁定，此前 !12416 首推版本用户实测过编辑保存文案）。
- 若 registerCustom 后续再细分场景（如复制创建），isEdit 布尔需扩展为场景枚举，文案键矩阵同步扩展。
