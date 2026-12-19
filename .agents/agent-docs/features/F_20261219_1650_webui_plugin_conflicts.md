---
id: F_20261219_1650_webui_plugin_conflicts
title: WebUI 系统插件冲突检测与处理
type: F
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules: [extension-runtime, extension-webui]
files:
  - jiuwenswarm/extensions_v2/docs/designs/system-plugin-conflict-detection.md
  - jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md
  - jiuwenswarm/extensions_v2/installation.py
  - jiuwenswarm/extensions_v2/management/adapter.py
  - jiuwenswarm/extensions_v2/management/containers.py
  - jiuwenswarm/extensions_v2/management/registry.py
  - jiuwenswarm/extensions_v2/management/webui_conflicts.py
  - jiuwenswarm/extensions_v2/webui/README.md
  - jiuwenswarm/extensions_v2/webui_loading.py
  - tests/unit_tests/extensions_v2/management/test_containers.py
  - tests/unit_tests/extensions_v2/management/test_webui_conflicts.py
designs: []
design_note: 沿用系统插件冲突检测设计和 S_02 管理接口，补充 WebUI 独立插件的选版、处理及发布规则。
---

# WebUI 系统插件冲突检测与处理

普通 WebUI 插件在启动、上传、按路径或 ID 安装、切换到已安装版本和重新开启时，都要检查是否能启用。用户会在已有的冲突弹窗中看到原因，可以关闭或卸载指定版本。

例如，日历面板依赖日期组件。单独上传日历面板时，如果没有日期组件，立即弹窗。选择关闭后保留安装文件，再补装日期组件也不会自动开启日历面板。将两个插件一起上传时，系统先检查整批，再按依赖顺序发布。

## 谁负责检测和处理

- Swarm 从安装记录确定版本和开关，检查 WebUI 入口，单独把本域清单交给 Core。宿主版本不满足、缺少依赖、依赖未开启、依赖版本不符和循环依赖会进入弹窗。内置插件可以提供依赖，不能在这里关闭或卸载。
- 启动准备先保存问题，Web 服务只发布不受影响的插件。正常的后端加载可以继续。运行中只有已选中且版本兼容的依赖正在加载时，才允许后台等待。
- AgentServer 按版本复核用户选择，发布成功后通知页面。Gateway 汇总三个域的问题，把 WebUI 选择转给 AgentServer。页面重连仍能查到未处理的问题。

## 哪些状态需要保留

- 新工作区首次安装默认开启。已安装插件以安装记录为准，关闭、开启和恢复不改写清单。
- 暂存新版本时保留旧版。选择卸载会取消这次安装。若目标本来就已安装，卸载会删除指定的安装副本。
- 旧版留下的待升级记录在启动后重新检查。发布或保存失败时恢复上一份页面索引，保留未完成的选择。
- 混合批次沿用 AgentServer 的暂存目录和操作 ID。后续新增域或安装入口时，沿用现有检测、保存、查询和处理协议。

具体场景见[系统插件冲突检测与处理](../../../jiuwenswarm/extensions_v2/docs/designs/system-plugin-conflict-detection.md)，接口见[系统插件包管理](../../../jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md)。
