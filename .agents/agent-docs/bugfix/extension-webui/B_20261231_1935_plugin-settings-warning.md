---
id: B_20261231_1935_plugin-settings-warning
title: 设置页误将无关插件异常提示为位置错误
type: B
author: kusanagima
author_email: kusanagima@foxmail.com
modules: [extension-webui, web-ui]
files:
  - jiuwenswarm/extensions_v2/manifest_io.py
  - jiuwenswarm/extensions_v2/webui/contributions.py
  - jiuwenswarm/channels/web/frontend/src/features/settings/SettingsPageLayout.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/registry/usePluginSettings.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/registry/pluginSettingsCatalog.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/pluginSettingsPage.test.mjs
  - tests/unit_tests/extensions_v2/webui/test_settings_location.py
designs: []
design_note: 修正现有 S_18 的错误范围和提示方式，无独立设计。
---

# 设置页误将无关插件异常提示为位置错误

公共布局在每个子页显示同一段裸文本。它把设置位置错误和所有包的 UI 错误相加，连从未提供设置的插件也能触发提示。模拟清单临时不可读后，旧缓存即使文件恢复也不再读取，直到激活代次改变。没有现场响应可以认定某个具体插件是本次用户报告的起因。

[设置位置规约 §4.1–4.2](../../../../jiuwenswarm/extensions_v2/docs/specs/S_18_settings-location.md#41-设置页会提示哪些问题)列出提示与过滤规则。宿主按异常类型区分清单缺失、权限、编码、JSON、校验和其他读取失败。首次无法读取和已知无设置项的包也报告清单错误，不推断设置受损。仅空组异常不打扰用户，其他界面失效与实际设置项丢失分别说明。前端按会话及实际受影响的控件过滤，延迟 800 ms 合并到全局警告 Toast，不在子页插入文本。提示不发额外请求，也不改变后端缓存策略或新增日志。

Windows、Python 3.12、Node 24，在 `9177da0be4` 工作区验证：设置位置、WebUI 适配器、运行时和清单 BOM 定向复测 81 项通过；设置页及目录缓存 22 项、国际化 10 项通过。生产构建通过。Chrome 使用模拟目录和实际设置布局、Toast 及构建样式核对 1080 和 600 像素宽度，权限和 JSON 错误均显示 ID 及原因，关闭后聚焦未重复提示。未复现真实插件故障。

扩大测试时，`test:plugin-settings` 的 `Box rejects custom classes` 在未修改的基线上同样失败；`test_package_json_bom.py` 的两项技能文档换行断言要求 LF，Windows 实际为 CRLF。并发渲染用例一次安装失败，定向复测通过。未改动这些无关行为。

## 检视后修复：告警恢复与去重

预热失败后打开设置，旧失败快照曾触发误报。目录缓存现在区分上次失败和本轮复查，复查成功时关闭仍在展示的加载失败提示，即使目录版本未变。无会话时隐藏设置项不等于故障恢复。已确认恢复的告警立即从去重记录移除，只有实际弹出后才记为已提示，避免其他告警的等待计时器被取消时漏掉复发。

在 `9177da0be4` 的修复工作区，Windows、Node 24.20.0、React + JSDOM：在原有用例中补充预热失败、刷新恢复和会话切换断言，修复前两项均失败，修复后设置页、目录缓存、国际化共 32 项通过。另用模拟目录临时复测预热与本轮请求连续失败、两个插件在 800 ms 内交替异常，均按预期提示。未连接真实 Gateway 或重跑浏览器验证。
