---
id: B_20261130_0958_app-reinstall-isolation
title: 应用重新下载时的任务互斥和目录归属
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/extensions/app_market
files:
  - jiuwenswarm/extensions/app_market/manager.py
  - jiuwenswarm/extensions/app_market/hub_install.py
  - jiuwenswarm/extensions/app_market/README.md
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs
  - tests/unit_tests/test_app_market_hub_install.py
designs: []
design_note: "沿用 S_03 的本地转换和安装事务契约，补充 #7346 的重新下载规则。"
---

# 应用重新下载时的任务互斥和目录归属

## 现象与根因

原 Hub 副本转为本地后，重新下载的任务按基础 ID 排重，新副本按派生 ID 登记。登记落盘后，安装任务等待项目绑定时，按派生 ID 提交的转换请求绕过了忙碌检查。转换删除安装凭据，随后安装任务持有的旧清单又覆盖了转换状态，导致应用无法启动或更新。

原目录移走后，文件系统的存在性检查会通过。本地登记仍指向原路径，允许重新下载到该位置会使两个登记共用同一工作目录。

## 修复决策

- 保留基础 ID 用于重复安装请求合并。确定派生 ID 后立即将它关联到同一活跃任务，使应用操作在项目绑定写回结束前也能识别安装忙碌状态。只改用派生 ID 会丢失按资产排重的入口。
- 安装预检和发布目录前都检查目标目录是否与登记中的工作目录重叠。仅检查文件系统无法识别目录缺失时保留的登记。
- 任务快照保留基础 `app_id`，新增 `resolved_app_id` 暴露实际副本；`app_market.list` 对安装中的副本返回 `installing: true`，前端隐藏该卡片，避免交换机安装完成前展示所有操作都会冲突的应用。
- 更新 [S_03 应用分发与安装](../../../../specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) 和应用市场说明。

## 初版验证

Windows 项目 `.venv` 在 `fix0.2.10/7346-app-reinstall` 执行定向用例，全部通过。重新下载用例覆盖目录缺失但登记仍占用、不同目录成功、多轮转换和重复请求合并。项目绑定用例确认转换在安装完成前返回冲突，完成后可正常转换，安装凭据随转换清除；同时断言任务快照保留基础 `app_id`、`resolved_app_id` 指向新副本，安装中列表标记 `installing`。另验证已有目标目录拒绝、项目绑定失败和取消、更新期间的卸载互斥。

`fix0.2.10/7346-app-reinstall` 另在真实前后端（WebChannel + Gateway + AgentServer + 测试 Hub）上验证：移走目录后重装返回 `install_path_conflict`；安装中转换派生副本返回 `app_operation_conflict`；换目录重装得到稳定派生 ID；转换后安装凭据清除。`fix-dev/7346-app-reinstall` 执行同一组定向用例。未执行全量测试或浏览器点击联调。

## 检视后修订

- 基础 ID 仅用于合并安装请求。应用操作锁和忙碌检查使用实际副本 ID，原本地应用在新副本安装期间仍可编辑，安装中的新副本拒绝并发删除和转换。
- 安装入口按实际 Hub 副本 ID 查找进行中的更新，返回已有任务。
- 应用列表发现安装中的登记后定时刷新，页面重开或在其他标签页打开时也能在绑定完成后显示卡片。

两分支同步补充了原本地应用编辑、新副本删除互斥、更新任务合并和列表自动刷新用例。本次修订仅核对源码和差异，未运行应用或测试。
