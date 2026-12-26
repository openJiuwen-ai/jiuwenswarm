---
id: B_20261211_1800_webui-versions-and-disabled-reload
title: WebUI 插件版本读取与禁用后的重载
type: B
author: xiaoyao42
author_email: xiaoyao42@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/extensions_v2
files:
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/packagePaths.ts
  - jiuwenswarm/channels/web/frontend/tests/fixtures/webuiEvents.ts
  - jiuwenswarm/channels/web/frontend/tests/webuiExtensionLifecycle.test.mjs
  - jiuwenswarm/extensions_v2/management/containers.py
  - tests/unit_tests/extensions_v2/management/test_containers.py
designs: []
design_note: 修复既有 V2 插件发布与重载行为，沿用 S_02 包管理协议，无独立设计。
---

# WebUI 插件版本读取与禁用后的重载

## 问题与修复

- Core 接受 `1.0.0.beta1`，浏览器另用一套版本语法检查包、依赖和资源地址，导致整个索引解析失败，正常插件也无法加载。浏览器现在沿用发布的版本原文，只检查资源路径段，继续拒绝隐藏段、路径分隔符和编码绕行。
- 已禁用的 WebUI 包没有运行实例。此前重载将所有非活动状态视为失败。现在仅对仍有安装副本、明确禁用且未激活的记录返回成功，不改动安装记录或发布资源。等待依赖和失败状态仍走原处理。契约见 [S_02 包管理协议](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md)。

## 回归验证

在 `a0747e7c76` 上先复现混合版本清单解析失败和禁用后重载报错。修复后运行 `npm run test:webui-events` 与 `test_containers.py`，覆盖版本原文、依赖、资源 URL、非法路径、禁用后不发布、等待依赖及重新启用后的正常重载。Chrome 158 配合隔离的 V2 安装目录及模拟业务连接，验证正式版、Beta、RC、Post、带构建标识的五个插件在同一页面依次注册。

## 宿主版本校验补充验证

在 `8ed4d47d5d` 上，WebUI 发布器只向 Core 传递宿主版本的前三段，导致 `0.2.10rc1` 误通过 `>=0.2.10`，`0.2.10.post1` 误拒绝 `>0.2.10`。发布器改为和 AgentServer 一样直接传入 `get_runtime_version()` 的完整结果，由 Core 判断 `requires.host`。

本地修复后，管理模块定向测试 254 项通过。使用隔离安装目录和模拟宿主版本，通过 V2 导入接口分别验证 AgentServer 与 WebUI 插件，6 组条件下两域的生效结果一致，覆盖 Beta、RC、正式版、Post 和构建标识。

## 禁用后浏览器回调的撤销时机

在 `0982711d5c` 上，浏览器读到完整新清单后，仍要等所有新模块导入完成才注销已禁用包的回调。若另一个模块在初始化时等待，用户仍能点击旧按钮。现在 `WebUIRegistry` 在导入前先撤销已移除的空闲包，先释放使用方，再释放它依赖的包。正在执行的回调及其依赖沿用原有的忙碌保护。开场只加载部分插件，不能用这份子集判定禁用。

回归用例在旧实现上能通过旧视图触发点击，修复后旧回调已注销，保留的插件仍能响应。Chrome 受控验证使用隔离安装目录和模拟业务连接，暂停另一个模块的导入，确认旧按钮已移除，触发旧节点也没有执行回调。恢复导入后，新插件正常出现。
