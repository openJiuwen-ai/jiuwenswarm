---
id: B_20261130_1519_app-publish-version-authority
title: 应用发布版本与入口声明的归属
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/extensions/app_market
  - jiuwenswarm/server/runtime/marketplace
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/extensions/app_market/hub_install.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_api.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py
  - jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/style.css
  - jiuwenswarm/channels/web/frontend/src/features/assetPublishErrors.ts
  - jiuwenswarm/channels/web/frontend/tests/assetPublishDrawer.test.mjs
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md
  - tests/unit_tests/server/marketplace/test_asset_publish_api.py
  - tests/unit_tests/test_app_market_hub_install.py
designs: []
design_note: "沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。"
---

# 应用发布版本与入口声明的归属

## 现象与根因

从 Hub 下载应用、转为本地并修改后，再通过「发布到 Hub」上传失败，前端显示「发布版本必须与入口 HTML 中声明的 application-version 一致」（`APP_VERSION_MISMATCH`）。

- 发布页的版本默认值来自本地登记清单，而打包校验的是入口 HTML 的 `application-version`。
- 应用在本地被编辑时，app-builder 规则要求页面版本随功能变化更新，但本地登记只在本机登记时更新，两者因此漂移。
- 发布页同时允许手改版本；只要提交值与页面声明不同就必然失败，而页面声明在界面上不可见，用户无法判断该填什么。
- Hub 在上传时会再次比对 `plugin.yaml.version` 与入口声明，因此单靠放宽 Swarm 校验不能解决问题。

## 修复决策

- **应用版本以本地登记为准。** 发布页的应用版本字段只读；服务端 `prepare` 忽略 Web 端提交的版本，统一使用注册清单版本。
- **发布打包时只对齐生效的入口声明。** 改写首个 `<head>` 内（安装和更新）及首个 `<body>` 之前（Hub 发布）各自最后一条生效声明。值为空或版本一致时不改写，前面的同名标签保留原值。确认页通过 `normalizations` 展示改写，本地源文件保持原样。
- **预检对齐后的字节边界。** 若更长的版本将 head 结束或 body 开始标签推到 64 KiB 之外，返回 `APP_ENTRY_HEAD_TOO_LARGE`，页面提示缩短 head 后重试。
- **安装和更新校验只认可首个 head。** `<body>` 内重新出现的 `<head>` 不再覆盖入口声明。
- **本机登记继续校验版本一致性。** `app_market.publish` 同时收到显式版本和页面版本时，两者必须一致。省略显式版本时使用页面版本，两者均缺省时保留已有登记版本，首次登记默认 `1.0.0`。
- **登记版本非法时引导重新登记。** 发布页版本只读且登记版本不合法时，提示先在应用市场重新登记，不再要求用户输入只读字段。
- app-builder 在二次编辑时核对应用代码、入口声明和「我的应用」登记版本，获授权重新登记后再次核验。发布页遇到已提交的版本时提示用户重新登记新版本，或按需开启覆盖。Hub 发布契约见 [S_03 应用分发与安装](../../../../specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md)。

## 验证

在 0.2.10 修复分支上使用 Windows 项目 `.venv` 定向运行 `test_asset_publish_api.py`、`test_app_market_publish.py`、`test_app_market_hub_install.py`、`test_asset_package_builder.py`、`test_app_market_skill.py`：118 项通过。6 项失败为修改前同样存在的环境性失败（Windows symlink 权限、执行位保留、设备包解析），已在基线提交上复现。前端 `npm run test:asset-publish-ui` 37 项通过。

检视修订后在 0.2.10 分支补充并重跑入口声明读取与发布改写用例，覆盖脚本和注释中的标签文本、多字节扫描边界、`<body>` 内重新出现的 `<head>` 以及非法登记版本提示；前端用例包含中英文版本冲突与重新登记提示。

本轮 amend 在 0.2.10 工作树使用 Windows 项目 `.venv` 重跑 14 项后端用例，覆盖生效声明、模板保留、登记版本一致性，以及对齐后恰好符合和超出 64 KiB 的发布预检。使用发布抽屉现有 esbuild 与 Node 测试入口运行 38 项前端用例，覆盖中英文超限提示。全部通过。

未执行全量测试，也未在真实 Hub 上联调上传与下载。`fix-dev` 分支仅静态核对。
