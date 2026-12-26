---
id: F_20261207_1220_webui-package-local-storage
title: 页内插件本地存储与设置项挂载
type: F
author: xiaoyao42
author_email: xiaoyao42@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/extensions_v2
files:
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/webuiOps.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/host/browserStorage.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/registry/usePluginSettings.tsx
  - jiuwenswarm/extensions_v2/docs/specs/S_18_settings-location.md
designs: []
design_note: 延续 0.2.10 拆分方案 A9 和已有设置槽位规约，按 07 分块评审确认的职责实施。
path_time: '12:20'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261207_1220_webui-package-local-storage.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: webui-package-local-storage
path_date: '2026-12-07'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261207_1220_webui-package-local-storage.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: a26a3ac8a3957feabe6451df8a0939fb6aa2d87b
  migration_sha256: ff1a29a85a2a8ca379b57f1a7a1d1ddd3fd551516396ce5d6291cadd0b0f6d62
- migration_source: .agents/agent-docs/features/F_20261207_1220_webui-package-local-storage.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: a26a3ac8a3957feabe6451df8a0939fb6aa2d87b
  migration_sha256: ff1a29a85a2a8ca379b57f1a7a1d1ddd3fd551516396ce5d6291cadd0b0f6d62
migration_source: .agents/agent-docs/features/F_20261207_1220_webui-package-local-storage.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: a26a3ac8a3957feabe6451df8a0939fb6aa2d87b
migration_sha256: ff1a29a85a2a8ca379b57f1a7a1d1ddd3fd551516396ce5d6291cadd0b0f6d62
---

# 页内插件本地存储与设置项挂载

插件在多个视图之间保存自己的数据时，宿主从 Handler 的活动包确定数据归属。公开接口为 `ops.localStorage.get/set/delete`，按最后一次成功写入取值；失活后已有 Ops 失效。页内键使用 `jiuwenswarm.webui.local_storage.v1:` 加包 ID 和业务键，直接保存 JSON 值。Gateway 的键继续按网关实例和包隔离；浏览器执行两种来源的写删时复用同一操作。请求上下文更新由 Gateway 的接入层负责。

设置页从当前发布清单读取页内声明，按已有设置位置规则编排，分别挂载页内或远端的设置项。用户侧契约见[存储接口说明](../../../jiuwenswarm/extensions_v2/webui/README.md)和[设置位置规约](../../../jiuwenswarm/extensions_v2/docs/specs/S_18_settings-location.md)。

在 macOS Chrome 通过两个已安装的检查包验证了同名键隔离。Gateway 报告写删已投递，后续 WebSocket 请求携带绑定值；页内设置和侧栏在刷新后读取同一份值，且页内操作未派发远端调用。无 Gateway 场景、新命名空间隔离及包失活由前端行为测试覆盖。
