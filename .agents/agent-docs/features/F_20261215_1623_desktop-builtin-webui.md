---
id: F_20261215_1623_desktop-builtin-webui
title: 桌面产品内置 WebUI 包与发布隔离
type: F
author: xiaoyao42
author_email: xiaoyao42@huawei.com
modules:
  - jiuwenswarm/channels/desktop
  - jiuwenswarm/channels/web
  - jiuwenswarm/extensions_v2
files:
  - scripts/desktop_release.py
  - scripts/copy-desktop-brand.cjs
  - jiuwenswarm/channels/web/webui_startup.py
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/extensions_v2/management/webui_package_manager.py
  - tests/unit_tests/test_desktop_brand_packaging.py
designs: []
design_note: 沿用既有桌面品牌清单和 WebUI 发布事务，按产品首次启动无需手工导入的明确需求扩展。
---

# 桌面产品内置 WebUI 包与发布隔离

原来的桌面品牌构建只提取图标和启动资源，首次使用仍需导入 ZIP。现在产品可以显式选择将同一品牌包随应用发布。打包清单决定是否内置，WebUI 插件清单独自声明入口、窗口、服务与视图。

产品安装目录由安装器维护。发布器每次合并活动的用户包和产品包，沿用原有依赖解析、发布事务、代次与资源校验。Web 服务和原生连接读取同一产品发布目录。这样普通客户端在同一账号下重启时不会取得该应用的登录入口。产品清单变更不改写用户安装记录。详见[包管理规约](../../../jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md)。

测试覆盖空清单、仅静态品牌、内置产品、同工作区切换、用户包变更、摘要失效和入口优先级。Windows 安装升级需在对应平台验证。
