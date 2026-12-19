---
name: jiuwen-system-plugin-dev
description: >-
  创建或修改 JiuwenSwarm 系统插件，将 DeepSeek Harness（DSH）插件转换为系统插件，
  以及评估、验证、打包、安装、查询、重载或卸载系统插件。
  Create or update JiuwenSwarm system plugins, port DeepSeek Harness plugins, and manage plugin packages.
---

# 系统插件开发与转换

根据用户需求新建或修改 JiuwenSwarm 系统插件，也可以将 DeepSeek Harness（DSH）插件的功能移植到 JiuwenSwarm。开发成果为可安装的 ZIP 包，安装前需获得用户同意。

## 选择任务

| 任务 | 阅读内容 |
| --- | --- |
| 根据功能描述新建插件 | [新建系统插件](tasks/create.md) |
| 修改已有插件、修复问题或同步原版更新 | [修改系统插件](tasks/edit.md) |
| 分析 DSH 插件、评估可行性或首次转换 | [转换 DSH 插件](tasks/dsh-convert.md) |
| 验证或打包已有源码 | [验证与打包](guides/verification.md) |
| 查询生效状态、安装、重载或卸载 | [安装与管理](guides/installation.md) |

只分析、评估或执行单项操作时，完成用户指定的任务即可。

## 开发流程

1. **确定实现方式。** 根据触发条件、所需数据和预期效果选择运行域。已有实现不足以判断时，按目标版本[查阅宿主接口](guides/source-reading.md)。涉及页面交互时查看[界面开发](guides/frontend-development.md)，涉及接入请求或连接管理时查看 [Gateway 开发](guides/gateway-development.md)。功能、触发时机或界面效果需要调整时，说明差异和可行方案，等用户确认。
2. **开发插件。** 在工作区按[插件开发指南](guides/package-development.md)编写代码和清单。需要一起交付多个后端插件时，使用[组合包](guides/bundle-development.md)。只修改插件文件。另装依赖、启动外部服务或使用凭据前确认授权。
3. **验证与交付。** 按预期效果[验证并打包](guides/verification.md)，再按[安装与验收流程](guides/installation.md)确认安装意愿、核对效果并交付。已约定仅交付未验证 ZIP 的，按约定执行。
