---
id: B_20261225_1727_system-plugin-dependency-cycles
title: 系统插件循环依赖重复提示与单独开启时遗漏关联插件
type: B
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules:
  - extension-runtime
  - web-ui
files:
  - jiuwenswarm/extensions_v2/management/adapter.py
  - jiuwenswarm/extensions_v2/management/containers.py
  - jiuwenswarm/extensions_v2/management/registry.py
  - jiuwenswarm/extensions_v2/management/webui_conflicts.py
  - jiuwenswarm/extensions_v2/management/dependency_cycles.py
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.css
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/CycleResolution.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/services/extensionsV2Api.ts
  - jiuwenswarm/channels/web/frontend/tests/systemPluginConflict.test.mjs
  - tests/unit_tests/extensions_v2/management/test_containers.py
  - tests/unit_tests/extensions_v2/management/test_webui_conflicts.py
designs: []
design_note: 修复现有系统插件冲突弹窗，处理范围和兼容协议见包管理规约 S_02 及模块冲突检测设计。
---

# 系统插件循环依赖的处理范围

## 现象和原因

[问题单 #8957](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8957) 涉及两个互相依赖的插件。两个开关都打开时，原弹窗要求二选一。关闭一个以后，另一个缺少依赖，用户又要处理一次。两个都关闭时，单独开启一个只提示依赖未开启，容易让人误以为换个开启顺序就能解决。

Core 检测启用条件时会忽略已关闭插件的出边。这个规则保护了关闭状态，弹窗却还需要知道依赖是否会回到原插件。逐个调用旧接口会在每次操作后立即复检，无法保证整组按同一次选择处理。

## 修复

AgentServer 只为已有冲突补充依赖关系。用同一轮选中的清单复用 Core 的循环检测，分开列出环内成员和受影响的依赖方。执行前按组 ID 复核目标版本、开关和组合包范围。关闭不删除文件，卸载只作用于明确选中的副本或所属组合包版本。整组处理完成再复检。组合包安装按实际开关计算成员依赖，避免关闭后又按原始清单报环。

[系统插件冲突检测设计](../../../../../jiuwenswarm/extensions_v2/docs/designs/system-plugin-conflict-detection.md) 说明界面效果和宿主分工。[包管理规约 S_02](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md) 记录分组请求与原单项请求的兼容方式。

## 回归证据

在隔离工作区放入相互依赖的统计图表和统计组件。启动后关闭页面再打开，整组仍在。一次关闭后列表中两个开关均已关闭。分别尝试开启两个插件时，弹窗都列出两者，只允许处理当前请求。卸载其中一个后，再开启另一个会提示缺少依赖。

插件管理用例覆盖跨宿主、组合包、间接依赖、独立循环、旧版仍在运行和过期选择。页面用例覆盖真实依赖顺序、断线与轮询、单独开启时的操作范围和多选卸载。修改插件选版或切换开关时，需同时核对页面列出的范围和实际改变的安装记录。
