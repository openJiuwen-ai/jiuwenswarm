---
author_note: 原稿正文及署名信息完整保留；结构化作者待核实，不在迁移时推断。
designs: null
author: null
files: []
type: F
title: 系统插件启用状态
design_note: 历史原稿无已登记本仓 D 声明，保留未知状态；正文方案依据保持。
legacy_id: F_34_system-plugin-enable
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；无可靠创建日期时不使用修订或迁移日期。
path_topic: extensions-v2_system-plugin-enable
path_date: null
modules: []
id: F_extensions-v2_system-plugin-enable
migration_previous_sources:
- migration_source: jiuwenswarm/extensions_v2/docs/features/F_34_system-plugin-enable.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 5eecfa09ddf15809da8affdff0064ff44cf59ede
  migration_sha256: 1fe371aed4f4336e47da65ffca52df1d2307f32b0485b27f204d53504e3b9e9c
migration_source: jiuwenswarm/extensions_v2/docs/features/F_34_system-plugin-enable.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: 5eecfa09ddf15809da8affdff0064ff44cf59ede
migration_sha256: 1fe371aed4f4336e47da65ffca52df1d2307f32b0485b27f204d53504e3b9e9c
---

# 系统插件启用状态

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 / 编号 | feature / F_34 |
| 最近修订 | 2026-11-08 |
| 关联计划 | [EXTV2-34](../../../jiuwenswarm/extensions_v2/docs/designs/extensions-v2-development-plan.md#extv2-34-系统插件启用状态) |
| 状态 | 已实现 |

## 1. 目标

系统插件安装后可以单独启用或禁用。禁用只改变运行状态，不删除安装副本；重新启用使用原来的安装副本。

## 2. 后端行为

`manifest.json.enable` 是可选布尔字段。未填写时按 `true` 处理，Core 在写入受管安装副本时补写该字段。
安装 `enable: false` 的包会通过 manifest 校验并保留到安装目录，但不会加载模块或登记 Handler。

`ExtensionManager.set_enabled(package_id, enabled)` 复用 Core 的公开管理接口。禁用会撤销 Handler 并保留
目录；启用会在写入 `true` 后登记 Handler。Gateway 使用相同语义，只处理声明为 `package.domain: gateway` 的包。

对声明 WebUI 槽位的 AgentServer 包，成功启用后会通知此前已上报 `ui.ready` 的网页连接重新发送
`ui.ready`，使插件无需刷新页面即可重新渲染。禁用和卸载仍沿用视图释放流程，不发送重新就绪通知。

启动发现只加载 `enable: true` 的受管副本。目录和详情投影读取受管 manifest，因此已安装但禁用的包可继续被查询、展示和再次启用。
`/extension reload <package_id>` 不改变安装副本的 `enable`。已启用包按正常流程热重载；已安装但禁用的包会成功返回，
但不加载模块或登记 Handler，`enable` 仍为 `false`。需要重新生效时，应先执行启用操作。

## 3. 页面行为

扩展页仅对系统插件提供蓝色开关：插件广场中已安装卡片、我的扩展中的系统插件卡片及详情页右上角均使用同一状态。
未安装时保留“安装”按钮；安装后不再显示“已启用”文字按钮。点击卡片其他区域仍进入详情页。
前端调用 `extensions.v2.set_enabled` 后重新获取目录和详情，不在本地推断操作结果。中文和英文文案分别使用
“启用 / 禁用”和 “Enable / Disable”。

## 4. 验证

后端定向测试覆盖 `enable: false` 安装后不加载、禁用后保留安装副本、重新启用后的 Handler 登记，以及请求参数校验。
前端生产构建检查系统插件目录、我的扩展和详情页中的开关类型与翻译资源。未启动业务服务或占用端口。
