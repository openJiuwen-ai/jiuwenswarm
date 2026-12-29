---
id: F_20261224_1642_app-market-env-check
title: 应用安装与运行前环境检测解耦
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [app-market]
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketEditorAction.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPage.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPanel.css
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs
  - jiuwenswarm/extensions/app_market/README.md
  - jiuwenswarm/extensions/app_market/app_market/storage.py
  - jiuwenswarm/extensions/app_market/extension.py
  - jiuwenswarm/extensions/app_market/hub_install.py
  - jiuwenswarm/extensions/app_market/instructions.py
  - jiuwenswarm/extensions/app_market/manager.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md
  - tests/unit_tests/test_app_market_gateway_config.py
  - tests/unit_tests/test_app_market_hub_install.py
designs: []
design_note: 根据本次会话中用户指定的整合方案实施，无独立设计文档。
---

# 应用安装与运行前环境检测解耦

## 关联依据与决策

2026-12-24，基于 `31b43014ed` 的 `feat/app-market-env-check` 工作区。契约见 [Hub 应用分发与本地安装](../specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md)。替代安装时确认并执行 INSTALL.md 的流程，保留原打包流程。App Builder 要求三方应用交付两份说明。市场按内层 INSTALL.md 判定，兼容已有制品。

## 实施与边界

- 环境标记与 manifest 分开保存，避免项目绑定、置顶等整份清单写入覆盖结果。安装和更新在安装凭据提交前初始化标记，更新操作记录保留旧状态以便异常恢复。无文件沿用存量行为。
- 市场复用项目解析，创建普通会话（`persist_session=false`，不启用永续记忆）。Web 激活目标会话后通过普通发送入口提交首条消息，保留普通授权和多轮交互。检测会话与编辑会话一样要展开应用项目并定位会话：侧栏只拉已展开项目的会话，不展开则新会话不出现在侧栏。直接打开编辑会话会初始化 Git 并绑定编辑记录，故跳过这两步。检测会话在首条消息发出前恢复的是空历史，恢复时不显示「没有可恢复的消息」提示：抑制按会话登记，不依赖 runtime 是否已建立——全局提示标记只在 runtime 首次建立时改写，runtime 已存在时它可能仍是上一次恢复留下的 true。
- 未引入检测任务、超时或版本绑定。Agent 负责验证并回写，启动时仍执行现有运行授权。旧会话可能覆盖更新后的结果，用户删除标记会绕过检测，代装产生的文件变化不回滚。
- 打包会话改用 `full_access` 权限档，不启用权限边界、不请求审批，PACK.md 因此按受信任输入处理；宿主未授予该档时仍以 `instruction_approval_required` 失败。企业版会话不接受按会话的权限档，沿用实例策略。打包提示词同步去掉「只在目标目录内写入、遇提权或人工输入即停止」的限制，只保留不改源目录、不上传和失败说明。
- Hub 应用删除并清理文件后，若项目绑定指向被移除的安装目录，则通过 `project.remove` 隐藏该项目（记录保留、可恢复），避免悬空项目被继续探测；本地应用仍不改项目记录。

## 验证与遗留

Windows，项目 .venv。应用安装、网关和临时打包项目定向 pytest 共 97 项通过，覆盖登记、启动拒绝与原授权恢复、更新重置和失败恢复、REST 分派。打包权限档调整为 `full_access` 后复跑相关定向 pytest 137 项通过（会话创建、发布打包与市场用例）。前端 test:app-market 109 项（补充检测会话的项目展开用例后复跑）和 test:i18n-locales 10 项通过，覆盖卡片、会话切换、首条消息发送，以及检测会话展开应用项目、已展开时重拉会话列表。临时目录使用本地 SysOperation 写入工作目录外的标记后市场读到 available。空历史提示的抑制按 20:08 环境检测会话的服务端请求序列核对（`history.get` 早于首条消息落盘约 0.4s，拿到空批次），该路径无自动化覆盖，仍需实机复验。未连接真实模型执行多轮代装及授权交互，实际权限配置仍需实机验证。
