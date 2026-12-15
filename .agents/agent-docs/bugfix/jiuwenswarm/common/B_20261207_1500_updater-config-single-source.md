---
id: B_20261207_1500_updater-config-single-source
title: 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂）
type: B
author: zhuxiangju
author_email: zhuxiangjv@gmail.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/resources
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/common/utils.py
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/channels/web/frontend/src/components/UpdatePanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - docs/zh/windows自动更新设计.md
  - docs/en/WindowsAutoUpdateDesign.md
designs: []
design_note: 常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。
---

# 桌面自动更新源配置迁移

个人版 Gateway 读取 `config/config-gateway.yaml`。旧的 AgentServer 模板也提供 `updater` 段，修改该段不会影响桌面更新。参见 [GitCode #7824](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7824)。

启动时迁移旧 `updater` 的自定义值，保留 Gateway 已配置的更新源。确认迁移写回后清理旧段。清理失败时，持久化的迁移标记防止旧值在恢复默认并重启后再次导入。更新面板显示实际配置路径，并在手动检查后刷新来源。

分布式 leader 与 teammate 样例分别使用 `jiuwenswarm` 和 `jiuwenclaw`。分布式部署验证角色默认值已迁往 Gateway 后，再移除模板覆盖测试中的豁免。

回归覆盖迁移、已有 Gateway 设置优先、清理失败后的恢复默认以及运行中刷新配置。
