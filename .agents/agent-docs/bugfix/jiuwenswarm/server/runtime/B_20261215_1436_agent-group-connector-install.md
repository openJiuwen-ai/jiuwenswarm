---
id: B_20261215_1436_agent-group-connector-install
title: 专家团成员缺少连接器时导入仍显示已安装
type: B
author: weichenhao
author_email: weichenhao3@huawei.com
designs: []
design_note: 依据 GitCode 8164 号工单修复既有导入与安装流程。
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/assets/adapters/agent.py
  - jiuwenswarm/server/runtime/extension_package_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/management_requests.py
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/server/assets/test_adapters.py
  - tests/unit_tests/server/extensions/test_chat_send_extension_mount.py
  - jiuwenswarm/channels/web/frontend/tests/agentGroupReinstall.test.mjs
---

# 专家团成员缺少连接器时导入仍显示已安装

## 现象与根因

[工单 8164](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8164) 的成员依赖
`connector-not-exist-demo`。在 `releases/0.2.11` 的 `02f04181a7` 上用等价 ZIP 复现。
导入返回待连接名单时，旧导入函数已将专家团标为已安装。Web 忽略名单再次安装，
两次安装都只校验包结构，没有检查连接状态。原适配器测试还要求此时安装成功。

## 修复决策

分离保存定义和安装操作，让统一导入可保留未安装的包。旧接口和注册脚本仍会自动尝试安装。
在包管理器写入安装状态前统一检查依赖，避免单独调用安装接口绕过检查。
Web 引导用户到扩展页连接，再从详情页安装。详见
[专家团安装规约](../../../../specs/jiuwenswarm/server/runtime/S_05_agent-group-connector-install.md)。

## 回归证据

macOS、Python 3.11、本地可编辑 core 依赖。隔离副本覆盖实际 ZIP 导入、根和成员依赖去重、
未连接拒绝、连接后重试、旧接口与 RPC 错误字段。Windows 专用长路径用例未运行。
Chrome 使用测试桥接调用真实 AgentServer 请求入口，模拟上传暂存和连接器就绪状态。
确认窗口保留、详情未安装、重试失败及补连后安装成功。未联调生产网关和实际授权服务。
前端专家管理套件的聊天模式锁与删除确认两项断言在未修改基线上同样失败。

## 检视回归与修复

手动建团先保存定义再请求安装。原界面在连接器未就绪时停留在创建表单，再次提交会遇到重名。
现在复用单专家的连接器名单解析，兼容结构化错误和网关只保留消息的情况。已保存的团回到本地列表，
清除会隐藏它的筛选条件，提示补连后从详情页安装。普通安装错误仍走原错误路径。

内置团因连接器未就绪而推迟安装时，原先只有启动流程可以写入首次安装标记。
用户在下次启动前手动安装再卸载，启动流程会重新安装该团。现在内置团成功安装后即记录标记，
未就绪则留待下次启动重试。

`test_extension_package_manager.py` 覆盖建团后补连重试、其他内置团正常安装、下次启动重试和手动安装后卸载。
`agentGroupReinstall.test.mjs` 覆盖提示、列表与可用事件。Chrome 通过测试桥接调用真实服务端，
验证成员断连时只建团一次，补连后可从详情安装。连接器状态由测试模拟。

## develop 上传筛选回归

上传前选中「已安装」时，导入后保留的未安装专家团虽然已加载，却被原筛选条件隐藏。
导入返回待连接名单或后续安装请求失败时，Web 将安装状态筛选切回「全部」，安装成功时保留用户选择。
在 develop 上，`agentGroupReinstall.test.mjs` 的两条失败路径断言修复前均失败，修复后连同成功路径一起通过。
Chrome 经测试桥接调用服务端，验证从「已安装」开始上传，关闭提示后可见新团，模拟补连后可从详情安装。
