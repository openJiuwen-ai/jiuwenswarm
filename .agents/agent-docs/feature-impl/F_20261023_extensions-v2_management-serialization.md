---
author_note: 原稿正文及署名信息完整保留；结构化作者待核实，不在迁移时推断。
designs: null
author: null
files: []
type: F
title: 管理操作并发控制
design_note: 历史原稿无已登记本仓 D 声明，保留未知状态；正文方案依据保持。
legacy_id: F_11_management-serialization
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；无可靠创建日期时不使用修订或迁移日期。
path_topic: extensions-v2_management-serialization
path_date: '2026-10-23'
modules: []
id: F_20261023_extensions-v2_management-serialization
migration_previous_sources:
- migration_source: jiuwenswarm/extensions_v2/docs/features/F_11_management-serialization.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: ef1a366761de4f9dc1178732491e9e494b68ff80
  migration_sha256: a5c620857903a95d8f8f04b94fe80b22c44fe77a0086e0bf4da0cd3933fd46b1
migration_source: jiuwenswarm/extensions_v2/docs/features/F_11_management-serialization.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: ef1a366761de4f9dc1178732491e9e494b68ff80
migration_sha256: a5c620857903a95d8f8f04b94fe80b22c44fe77a0086e0bf4da0cd3933fd46b1
---

# 管理操作并发控制

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 / 编号 | feature / F_11 |
| 建档日期 | 2026-10-23 |
| 最近修订 | 2026-11-06 |
| 关联计划 | [EXTV2-11](../../../jiuwenswarm/extensions_v2/docs/designs/extensions-v2-development-plan.md#extv2-11-管理写操作串行) |
| 契约 | [S_01](../../../jiuwenswarm/extensions_v2/docs/specs/S_01_extension-management-facade.md) |
| 关联能力 | [F_32 按域加载与安装报告](F_extensions-v2_domain-install-report.md) |

## 1. 当前规则

| 操作 | 并发处理 |
| --- | --- |
| 初始化、卸载、停机 | 由 `ExtensionManager` 的 `asyncio.Lock` 串行执行。 |
| 启动加载、安装、重载 | 直接调用 Core。等待依赖时不持有门面锁，因此不会阻塞其它管理请求和停机。 |
| 查询 | 不占门面锁，也不会触发安装、重载或回滚。 |

Core 在报告中记录正在执行的包操作和等待的依赖。相同包的重复操作返回忙碌；不同包可以并行准备。
报告读写和安装目录提交使用进程锁，依赖等待与扩展代码执行不持有该锁。

退出通知在门面锁外发送，可以继续执行查询或新的管理请求。已开始的操作被取消时，报告会保留结果未知状态，
调用方需要先查询当前状态，再决定是否清理。

## 2. 验证

`tests/unit_tests/extensions_v2/management/test_management_serialization.py` 覆盖依赖等待期间的其它请求、取消、失败后的后续操作、通知重入、重复初始化和初始化取消。跨进程互斥与依赖测试由 Core 覆盖，整体结果见 F_32。
