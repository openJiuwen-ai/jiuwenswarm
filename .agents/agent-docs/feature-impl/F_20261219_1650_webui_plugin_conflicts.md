---
id: F_20261219_1650_webui_plugin_conflicts
title: WebUI 系统插件冲突检测与处理
type: F
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules: [extension-runtime, extension-webui]
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/extension.ts
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginDetailPage.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/services/extensionsV2Api.ts
  - jiuwenswarm/channels/web/frontend/tests/extensionCommand.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/pluginMineActions.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/systemPluginConflict.test.mjs
  - jiuwenswarm/common/system_plugin_recovery.py
  - jiuwenswarm/extensions_v2/docs/designs/system-plugin-conflict-detection.md
  - jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md
  - jiuwenswarm/extensions_v2/docs/specs/S_21_system-plugin-list-api.md
  - jiuwenswarm/extensions_v2/installation.py
  - jiuwenswarm/extensions_v2/management/adapter.py
  - jiuwenswarm/extensions_v2/management/containers.py
  - jiuwenswarm/extensions_v2/management/registry.py
  - jiuwenswarm/extensions_v2/management/webui_conflicts.py
  - jiuwenswarm/extensions_v2/webui/README.md
  - jiuwenswarm/extensions_v2/webui/README_EN.md
  - jiuwenswarm/extensions_v2/webui_loading.py
  - jiuwenswarm/server/app_agentserver.py
  - tests/unit_tests/extensions_v2/management/test_containers.py
  - tests/unit_tests/extensions_v2/management/test_webui_conflicts.py
designs: []
design_note: 沿用系统插件冲突检测设计和 S_02 管理接口，补充 WebUI 独立插件的选版、处理及发布规则。
path_time: '16:50'
path_time_note: 保留原稳定 ID 和原文件名的分钟精度。
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；固定 Git 原稿见 migration_revision / migration_blob。
path_topic: webui_plugin_conflicts
path_date: '2026-12-19'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261219_1650_webui_plugin_conflicts.md
  migration_revision: 334c7e38a8123a24ea4d74da7678aec4b58f1491
  migration_blob: 3f466e3cbcb7c93858b8d5a80c8cf5c119bacb84
  migration_sha256: 72d5e30cc83f696ca6f136b2ca2ea6f021cc40297eff5c13efdfc7f0ee8826e1
- migration_source: .agents/agent-docs/features/F_20261219_1650_webui_plugin_conflicts.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 3f466e3cbcb7c93858b8d5a80c8cf5c119bacb84
  migration_sha256: 72d5e30cc83f696ca6f136b2ca2ea6f021cc40297eff5c13efdfc7f0ee8826e1
migration_source: .agents/agent-docs/features/F_20261219_1650_webui_plugin_conflicts.md
migration_revision: 19547a49f30c641c6a7b946b1df5d5bef4c59056
migration_blob: 3f466e3cbcb7c93858b8d5a80c8cf5c119bacb84
migration_sha256: 72d5e30cc83f696ca6f136b2ca2ea6f021cc40297eff5c13efdfc7f0ee8826e1
---

# WebUI 系统插件冲突检测与处理

普通 WebUI 插件在启动、上传、按路径或 ID 安装、切换到已安装版本和重新开启时，都要检查是否能启用。用户会在已有的冲突弹窗中看到原因，可以关闭或卸载指定版本。

例如，日历面板依赖日期组件。单独上传日历面板时，如果没有日期组件，立即弹窗。选择关闭后保留安装文件，再补装日期组件也不会自动开启日历面板。将两个插件一起上传时，系统先检查整批，再按依赖顺序发布。

## 谁负责检测和处理

- Swarm 从安装记录确定版本和开关，检查 WebUI 入口，单独把本域清单交给 Core。宿主版本不满足、缺少依赖、依赖未开启、依赖版本不符和循环依赖会进入弹窗。内置插件可以提供依赖，不能在这里关闭或卸载。
- 启动准备先保存问题，Web 服务只发布不受影响的插件。正常的后端加载可以继续。运行中只有已选中且版本兼容的依赖正在加载时，才允许后台等待。
- AgentServer 按版本复核用户选择，发布成功后通知页面。Gateway 汇总三个域的问题，把 WebUI 选择转给 AgentServer。页面重连仍能查到未处理的问题。
- 企业版不加载 WebUI 插件。个人版遗留的缺失依赖不会阻止后端插件安装。切回个人版后，系统会重新检查已安装的插件，并继续处理暂存和待开启的请求。

## 批量安装怎样对应每项结果

- 下载市场插件或复用已安装副本时，先核对外层清单的 ID 和版本。任一包不符，整批停止，并按用户语言提示具体插件。此前不会改变开关，也不会暂存或安装其他插件。
- 同一个请求 ID 只处理一次。不同 ID 指向同一路径，或多个版本共用一个插件 ID 时，仍按请求顺序返回各自的结果。若两个别名申请开启同一个副本，遇到冲突时只暂存一次，用户只需处理一次。

## 哪些状态需要保留

- 新工作区首次安装默认开启。已安装插件以安装记录为准，关闭、开启和恢复不改写清单。
- 暂存新版本时保留旧版。选择卸载会取消这次安装。若目标本来就已安装，卸载会删除指定的安装副本。
- 详情页只有确认替代版本已经生效，才会删除原版。另一个页面取消升级或关闭目标版本时，原版仍能使用。
- 关闭或卸载其他插件正在使用的版本时，提示用户先关闭哪个插件。按 ID 查询与全量查询只展示已接纳的副本。
- 处理冲突前不能用 Esc 或遮罩跳过弹窗。页面重开时会重新查询。发布完成后，其他就绪页面同步更新。
- 存档还原只重启后端。AgentServer 按本次还原后的开关与版本重新检查并发布，页面重连后加载新的清单。
- 旧版留下的待升级记录在启动后重新检查。发布或保存失败时恢复上一份页面索引，保留未完成的选择。
- 混合批次沿用 AgentServer 的暂存目录和操作 ID。后续新增域或安装入口时，沿用现有检测、保存、查询和处理协议。

具体场景见[系统插件冲突检测与处理](../../../jiuwenswarm/extensions_v2/docs/designs/system-plugin-conflict-detection.md)，接口见[系统插件包管理](../../../jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md)。
