---
id: B_20261216_1613_rea-parallel-progress
title: REA 并行安装时其他组件的进度提前结束下载步骤
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules:
  - web-gateway
files:
  - jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py
  - tests/unit_tests/gateway/test_rea_setup_handlers.py
designs: []
design_note: 修正现有安装步骤的状态转换，沿用 rea.setup.progress 的字段和状态枚举。
---

# REA 并行安装进度修复记录

## 现象与影响

[Issue #7773](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7773) 涉及增强安装的进度展示。
在 develop 的 `131e20800` 上，Java 下载过程中收到 ADB 连接事件，Java 下载步骤立即变成成功。
随后 Java 下载中断，步骤列表显示下载成功、验证失败，与组件结果中的下载错误矛盾。

## 根因与修复决策

`_JOB_LOCK` 保护单次更新，无法保证相邻回调属于同一组件。Gateway 现在按步骤 ID 最后一个下划线前的完整组件标识匹配，
只推进该组件的前序步骤。任务级扫描仍可结束残留的运行步骤，基础安装继续串行推进。

仅隔离并行进度仍会漏掉下载失败。原逻辑将失败记到验证步骤，留下的下载步骤在扫描时会被判为成功。
现在优先将本组件运行中的步骤记为失败，跳过未执行的步骤。安装线程和结果汇总重复报告失败时保留首次记录。
安装完成后探针失败时，沿用验证步骤记录失败。保持安装调度、结果汇总和取消机制不变。

## 回归证据

- Windows、Python 3.11，使用隔离目录和 legacy 数据布局。新增交错回调用例在修复前首次检查下载状态时失败，修复后通过。
- Gateway 安装进度和任务去重、公共安装器及扩展测试共 163 项通过，3 项因 macOS 或 POSIX 平台要求跳过。Web 进度测试 33 项通过。
- 通过 `_run_enhanced_job` 和真实线程池交错执行 Java 与 ADB，模拟下载中断及外部探测。
  两次失败通知、最终扫描和 MCP 复核后，Java 下载保持失败，验证步骤跳过，ADB 安装成功，任务结果为 `partial`。
  未执行真实组件下载和安装。
