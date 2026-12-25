---
id: B_20261221_1938_extension-cli-install
title: 终端无法安装独立 WebUI 插件和组合包
type: B
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules:
  - extension-runtime
files:
  - jiuwenswarm/channels/cli/extension.py
  - tests/unit_tests/extensions_v2/management/test_local_cli.py
  - tests/unit_tests/extensions_v2/management/support.py
  - tests/unit_tests/extensions_v2/management/test_webui_conflicts.py
designs: []
design_note: 修复现有终端入口与宿主安装协议的差异，沿用包管理器和本机连接，无独立设计。
---

# 终端无法安装独立 WebUI 插件和组合包

## 现象与根因

在 `ad7d6919d` 上，`jiuwenswarm extension install` 检查 ZIP 时只接受声明后端运行域的根清单。独立 WebUI 包声明 `webui`，组合包把运行域写在各成员的清单里，两者都在连接宿主前返回 `INVALID_ZIP`。

放宽清单检查仍会误报失败。WebUI 插件成功发布后没有后端激活序号。组合包根也没有运行记录，宿主返回各成员的安装或启用报告。含 Gateway 成员的组合包如果直接交给 AgentServer，Gateway 无法在转发期间加载自己的成员。

## 修复与回归

按 [本机 CLI 协议](../../../../jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md#5-本机-cli) 选择安装入口并核对生效状态。独立 WebUI 包核对发布版本和安装副本。组合包只提交一次根 ZIP，逐个核对成员所属宿主、版本和实际目录，防止把同名独立副本计为已生效。

在 Windows 和 Python 3.12 的隔离目录中，用实际 CLI 子进程安装独立 WebUI 包和跨域组合包。两次首次安装均通过，重复安装同版本均在写入前返回 `PACKAGE_ALREADY_PRESENT`。Gateway 与 AgentServer 使用真实包管理器，测试进程内传递请求。回归覆盖纯 AgentServer 组合包、版本不符、缺失报告、部分生效和冲突待处理。验证范围止于宿主状态，不含浏览器展示。
