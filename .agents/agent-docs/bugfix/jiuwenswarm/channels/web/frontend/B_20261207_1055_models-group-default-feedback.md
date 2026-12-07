---
id: B_20261207_1055_models-group-default-feedback
title: 模型组设为默认保存失败静默吞与保存后目录刷新竞态
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models
files:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelsSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelGroupsSettings.tsx
  - jiuwenswarm/channels/web/frontend/tests/modelGroupsSettings.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/modelSettings.test.mjs
designs: []
design_note: 对既有模型设置保存链路的局部缺陷修复（失败反馈就近可见 + 刷新守卫对齐 loadModels 既有模式），无跨模块契约变化，无独立设计。
---

# 模型组设为默认保存失败静默吞与保存后目录刷新竞态

## 现象与影响

设置页「模型组」页签的两类行为缺陷（第二批盲区检视候选 B-M10 与 B-L12 半条，
最新上游 b301be0de 复核仍在）：

- **设为默认失败无任何反馈**：路由行的「设为组内默认」按钮 onClick 以
  `void onSetDefault(...).catch(() => undefined)` 收尾，保存失败被完全吞掉。
  页面级 `saveError` 横幅只渲染在「模型」页签（`activeTab === 'models'` 分支），
  即使把错误塞进 saveError，模型组页签用户也看不见。实际表现：点击后按钮回到
  可用态、界面毫无变化，用户不知道默认路由没切成功。
- **保存后刷新可被旧数据覆盖**：`saveModel`/`saveModelGroup`/`confirmModelOperation`
  两分支共 4 处保存成功后裸调 `request('models.list')` + `applyCatalog`，
  绕开 `loadModels` 的 `modelsRequestId` latest-wins 守卫。保存后的刷新若因
  网络慢晚于一次 `models.updated` 推送触发的 `loadModels` 返回（推送携带的
  才是服务端最新状态），裸刷新晚到的旧快照会把新加载覆盖回去——用户看到
  默认路由被"打回"，与刚才的成功提示矛盾。

## 根因

1. `ModelGroupsSettings` 对 `onSetDefault` 的拒绝路径只写了空 catch（吞错误），
   且父组件的失败反馈面（saveError 横幅）在模型组页签没有渲染点，错误无处可去。
2. 保存流程内的目录刷新没有走与 `loadModels` 相同的请求序号守卫，晚到响应
   无条件 `applyCatalog`，破坏了页面其余位置已确立的 latest-wins 语义。

## 修复决策

- **失败就近可见（B-M10）**：`ModelGroupsSettings` 新增本地
  `defaultRouteError` state；onClick 开始时清除旧错误，`onSetDefault` 拒绝时
  在该分组卡片下方渲染 `role="alert"` 错误条（复用既有 `settings-page__error`
  样式，`data-testid="settings-models-group-route-default-error"`，单实例以
  `data-variant={groupId}` 区分归属分组）。消息取 `error.message`（保存链路
  已把非 Error 统一转译为 `t('settingsPanel.feedback.saveFailed')`，无新增
  i18n 键）。不改 saveError 通道——错误属于分组卡片，不属于「模型」页签。
- **守卫化保存后刷新（B-L12）**：新增 `refreshCatalogAfterSave` 助手，
  与 `loadModels` 共用 `modelsRequestId` 序号：进入时 bump 序号，apply 前
  比对，被更新的 `loadModels` 取代则跳过 apply；finally 里仅当仍持有最新
  序号时清理 `modelsLoading`（不置 true，避免模型卡片在保存刷新期间闪卸），
  错误仍向上传播到原 save catch，失败语义不变。4 处裸调统一替换。

拒绝的方案：把分组错误塞进页面级 saveError——渲染点在模型页签，模型组页签
看不见（!10835 渠道失败反馈的同款教训：错误条必须就近可见）。

## 回归证据与适用范围

环境为 Windows、Node 24、前端目录执行（未运行格式化或静态检查）：

```text
npm run test:models-group-default  # 2 passed
npm run test:model-refresh         # 31 passed
npm run test:settings-panel        # 73 passed（2 例上游既有红，stash 基线复核与本改动无关）
npm run test:multimodal-settings   # 22 passed
npx tsc                            # 0 错误
```

新增测试入口 `test:models-group-default`（jsdom 挂真实 ModelsSettings +
mock request，复用 modelRefreshUi 测试基建；经 stdin 额外导出 webClient
单例以触发 `models.updated` 推送）：

- `modelGroupsSettings.test.mjs` 2 用例：
  ①设为默认失败在分组卡片下方出现 `role="alert"` 错误条、无成功 toast、
  重试成功后清除（红=基线无任何反馈）；
  ②保存后刷新挂起期间 `models.updated` 触发的新加载先落地、旧快照最后
  落回不得覆盖（红=基线默认路由被打回）。
  红绿双向验证：上游 b301be0de 上两例均红，修复后绿。
- `modelSettings.test.mjs` 源码守护同步更新：裸刷新写法断言改为守护
  `refreshCatalogAfterSave` 助手（含序号守卫）且 4 处调用点齐全。

客户端复现截图（mock-server 注入失败/延迟，基线 dist 与修复 dist 同脚本
对照，红框标注差异点）随 PR 提供：设为默认失败基线无任何提示/修复后卡片
下方就近告警；竞态基线默认路由被旧快照打回/修复后保持。

适用范围：模型设置页保存链路的失败反馈与刷新守卫；不改变
`models.list`/`model_groups.upsert` RPC 契约与 `saveQueue` 行为。
