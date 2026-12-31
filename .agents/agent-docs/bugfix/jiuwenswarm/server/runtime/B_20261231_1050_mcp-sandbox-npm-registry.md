---
id: B_20261231_1050_mcp-sandbox-npm-registry
title: 修复沙箱 CLI 切换 npm 安装目录后丢失镜像源
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/server/runtime/mcp
files:
  - jiuwenswarm/server/runtime/mcp/cli_sandbox.py
  - tests/unit_tests/agentserver/mcp/test_mcp_cli_sandbox.py
designs: []
design_note: 维持 npm 原有配置优先级的局部修复，无独立设计。
---

# 沙箱 CLI 切换 npm 安装目录后丢失镜像源

## 现象与根因

一体机安装 CLI 连接器时，工作区可写前缀改变了 npm 默认读取的全局配置路径。
镜像源失效后，请求回退到公网，在受限网络中出现 ECONNRESET。Agent Shell 复用该前缀时也受影响。

## 修复决策

两条入口在切换前缀前按需读取沙箱 registry。保留工作区 HOME 隔离，查询时忽略项目与用户配置，
仅初始化缺失的 `<prefix>/etc/npmrc`。临时文件写完后用硬链接发布，已有文件优先。
直接导出 registry 会覆盖项目源和工作区自定义源。保留全局配置层级后，npm 自行处理这些优先级。
环境已指定源时跳过初始化。查询、写入或链接失败时静默继续原命令，下次可重试。

## 回归证据与限制

基于 releases/0.2.10 的 c963de040d。指定测试文件 38 项通过，包括两个入口的缺失 npm、
无效返回、写入失败、已有配置和退出码验证。本地 npm 11.12.1 离线验证普通查询取项目源、
全局查询取模拟镜像源。8 个并发 Shell 初始化后仅保留一份完整配置。未在现场安装连接器。

首次读取可能得到 npm 默认源。已有文件不会随镜像换源刷新。跳过带用户信息或查询参数的 URL，
不迁移原 HOME 的配置、认证或 TLS 设置。其他发行分支未变更。
