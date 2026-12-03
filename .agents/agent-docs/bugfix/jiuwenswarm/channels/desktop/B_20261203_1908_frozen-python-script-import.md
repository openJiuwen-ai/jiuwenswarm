---
id: B_20261203_1908_frozen-python-script-import
title: 桌面 EXE 启动 Python 脚本时恢复同目录导入
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [scripts]
files: [scripts/jiuwenswarm_exe_entry.py]
designs: []
design_note: 局部修复使现有冻结脚本执行入口沿用 Python 的脚本目录搜索行为。
---

# 桌面 EXE 启动 Python 脚本时恢复同目录导入

## 现象与根因

Issue #7710 中，MathBot 启动进程提前退出，Hub 显示「启动超时或状态未确认」。安装包用 `workswarm.exe` 执行应用入口，EXE 的错误日志记录 `ModuleNotFoundError: No module named 'sa_server'`。入口用 `runpy.run_path()` 执行文件，调用时的模块搜索路径缺少入口文件所在目录。

## 修复决策

冻结入口执行 `.py` 或 `.pyw` 文件时，将入口目录临时放在 `sys.path` 首位，并在脚本退出或抛出异常后恢复原搜索路径。这让各应用使用自己的本地模块。逐个修改应用脚本会让同一兼容性要求由每个应用维护。改用外置解释器则会增加用户机器上的运行时和依赖安装要求。

## 回归证据

在 Windows 安装包上复现了 MathBot 的同目录导入失败。临时加入入口目录后，同一安装包启动 MathBot 的状态接口返回 HTTP 200 和 `running`，应用与实例标识一致。

使用项目虚拟环境在 `releases/0.2.10` 候选中执行冻结脚本分发分支，覆盖绝对路径 `.py`、相对路径 `.pyw`、同名模块搜索优先级、脚本参数、调用时工作目录及异常后的路径恢复。该验证未重新打包 Windows 安装包。对 `develop` 基线仅核对补丁。
