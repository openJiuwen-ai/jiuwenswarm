---
id: F_20261228_1512_audit-jsonl-rotation
title: 智能审批持久审计日志轮转
type: F
author: nypdmax
author_email: chengkunck@gmail.com
modules: [jiuwenswarm/agents/harness/common/rails/permissions, jiuwenswarm/common]
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/persistent_audit.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_audit_files.py
  - jiuwenswarm/common/utils.py
  - tests/unit_tests/agentserver/permissions/test_audit_rotation.py
designs: [D-20261228-1456-audit-jsonl-rotation]
---

# 智能审批持久审计日志轮转

关联 [设计](../designs/active/D-20261228-1456-audit-jsonl-rotation/design.md) 和 [持久审计契约](../specs/jiuwenswarm/agents/harness/common/rails/permissions/S_02_persistent-audit-rotation.md)。本次新增轮转策略，沿用原有配置、脱敏和审批语义。

## 实施决策

共用 JSONL 互斥、容量判断和延迟打开的编号轮转，视频诊断仍可写入超大单条记录。审计有独立线程锁和安全打开逻辑，避免普通文件创建权限及诊断锁等待影响审计。轮转前预检全部槽位，新文件重新判定详情资格。跨文件取证在请求结束后按时间顺序读取。未改变设计的功能范围。

## 验证与限制

2026-12-28 在 cc-server 独立 Linux 环境使用 Python 3.11 和冻结依赖，基于 04c0bf03bc 的实现、配置、用户文档和测试候选树为 `f6189af76df317f7c231261458ceb0a0bbddb1bf`。通过 `uv run --no-sync pytest --no-cov` 执行持久审计、审批记录、配置与热更新、审批路由、interrupt helpers 和视频诊断相关用例，256 项通过。覆盖真实 20 MiB、连续轮转、权限与脱敏、跨进程和线程并发、故障与恢复，以及审批链路中的调用关联和授权结果。

目录链接和 `..` 并存时，日志处理器对路径的字面折叠可能与实际打开的目录不同。轮转前解析父目录并核对目录身份，保留末级文件的链接检查。回归覆盖审计和普通 JSONL 两条路径，另一目录的同名日志与备份未变。

另用模板配置构造权限 rail 和固定响应的模拟审批客户端，验证开关、文件交付限制、排除路径、不可写目录和写满后的实际轮转。归档为 20,971,520 字节。持锁时约 1.01 秒报告降级，释放后恢复写入。使用合成数据连续轮转 24 次，最后保留最新 21 份日志，共 420 MiB。所有日志与锁文件权限均为 0600，硬链接数均为 1。

独立交付以 releases/0.2.10 的 `c803cd67b5` 为基线，保留原有 60 秒默认值，模板仅新增持久审计开关，双语文档只更新审计说明。生产实现和测试与前一候选一致。独立环境重新验证实现、配置、用户文档和测试候选树 `39c998c301de1f2d18bcbde9602e3800e11105c4`，256 项通过，14 个模拟审批场景和 24 次满容量轮转通过。该树不含开发记录和索引。

未运行真实模型、界面全链路或 macOS、Windows 原生验证。多文件改名不保证崩溃时的事务性，缺失记录不会重放。
