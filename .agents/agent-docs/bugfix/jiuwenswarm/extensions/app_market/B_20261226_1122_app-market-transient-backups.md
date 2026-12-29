---
id: B_20261226_1122_app-market-transient-backups
title: 应用市场取消长期归档并保留更新回滚
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [app-market]
files:
  - jiuwenswarm/extensions/app_market/hub_install.py
  - jiuwenswarm/extensions/app_market/manager.py
  - jiuwenswarm/extensions/app_market/README.md
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs
  - tests/unit_tests/test_app_market_hub_install.py
designs: []
design_note: 用户在会话中确认取消长期备份、保留临时回滚及历史归档，无独立设计文档。
---

# 应用市场取消长期归档并保留更新回滚

## 磁盘增长原因与修复范围

基于 upstream/develop 的 `6f93893e45`，变更[应用分发契约](../../../../specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md)中的更新和删除行为。原先成功更新会留下完整工作树，显式删除还会复制数据和 Git 仓库，重复操作持续占用磁盘。首次安装、下架保留文件和既有归档不变。

更新失败需要原工作树，因此保留临时重命名，提交后按事务路径和目录身份删除。使用新事务标记区分既有归档，避免按目录名批量清理。清理失败时，已写入的 `cleanup_only` 记录使重试无需依据后续安装状态决定回滚。显式删除直接清理目录，兼容响应中的 `preserved_dir` 为空。Web 确认框提示更新可能覆盖本地修改，删除会清除整个目录。

## 验证与遗留

Windows 开发分支工作区，项目 .venv 执行 `tests/unit_tests/test_app_market_hub_install.py` 79 项通过，覆盖更新失败回滚、提交后中断、历史归档、清理占用重试和两种移除模式。前端 `npm run test:app-market` 109 项、`npm run test:i18n-locales` 10 项通过。中断通过构造事务记录模拟，未实测断电或跨平台文件占用。历史归档仍占用原有空间。
