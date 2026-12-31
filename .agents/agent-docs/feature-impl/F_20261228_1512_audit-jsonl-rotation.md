---
id: F_20261228_1512_audit-jsonl-rotation
title: 智能审批持久审计日志轮转
type: F
author: nypdmax
author_email: chengkunck@gmail.com
modules: [agent-harness]
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/persistent_audit.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_audit_files.py
  - jiuwenswarm/common/utils.py
  - jiuwenswarm/common/_jsonl.py
  - tests/unit_tests/agentserver/permissions/test_audit_rotation.py
  - jiuwenswarm/agents/harness/common/rails/permissions/reviewer_redaction.py
  - jiuwenswarm/extensions/video_duplex/tests/backend/test_task_diagnostics.py
  - tests/system_tests/test_readonly_observation_live.py
  - tests/unit_tests/agentserver/permissions/test_persistent_audit.py
  - tests/unit_tests/agentserver/permissions/test_reviewer_local_audit.py
designs: [D-20261228-1456-audit-jsonl-rotation]
---

# 智能审批持久审计日志轮转

关联 [设计](../designs/active/D_20261228_1456_audit-jsonl-rotation/design.md) 和 [持久审计契约](../specs/jiuwenswarm/agents/harness/common/rails/permissions/S_02_persistent-audit-rotation.md)。本次新增轮转策略，沿用原有配置、脱敏和审批语义。

## 实施决策

共用 JSONL 互斥、容量判断和延迟打开的编号轮转，视频诊断仍可写入超大单条记录。审计有独立线程锁和安全打开逻辑，避免普通文件创建权限及诊断锁等待影响审计。轮转前预检全部槽位，新文件重新判定详情资格。跨文件取证在请求结束后按时间顺序读取。未改变设计的功能范围。

## 验证与限制

2026-12-28 在 cc-server 独立 Linux 环境使用 Python 3.11 和冻结依赖，基于 04c0bf03bc 的实现、配置、用户文档和测试候选树为 `f6189af76df317f7c231261458ceb0a0bbddb1bf`。通过 `uv run --no-sync pytest --no-cov` 执行持久审计、审批记录、配置与热更新、审批路由、interrupt helpers 和视频诊断相关用例，256 项通过。覆盖真实 20 MiB、连续轮转、权限与脱敏、跨进程和线程并发、故障与恢复，以及审批链路中的调用关联和授权结果。

目录链接和 `..` 并存时，日志处理器对路径的字面折叠可能与实际打开的目录不同。轮转前解析父目录并核对目录身份，保留末级文件的链接检查。回归覆盖审计和普通 JSONL 两条路径，另一目录的同名日志与备份未变。

另用模板配置构造权限 rail 和固定响应的模拟审批客户端，验证开关、文件交付限制、排除路径、不可写目录和写满后的实际轮转。归档为 20,971,520 字节。持锁时约 1.01 秒报告降级，释放后恢复写入。使用合成数据连续轮转 24 次，最后保留最新 21 份日志，共 420 MiB。所有日志与锁文件权限均为 0600，硬链接数均为 1。

独立交付以 releases/0.2.10 的 `c803cd67b5` 为基线，保留原有 60 秒默认值，模板仅新增持久审计开关，双语文档只更新审计说明。生产实现和测试与前一候选一致。独立环境重新验证实现、配置、用户文档和测试候选树 `39c998c301de1f2d18bcbde9602e3800e11105c4`，256 项通过，14 个模拟审批场景和 24 次满容量轮转通过。该树不含开发记录和索引。

未运行真实模型、界面全链路或 macOS、Windows 原生验证。多文件改名不保证崩溃时的事务性，缺失记录不会重放。

## develop 迁移

2026-12-28 基于 `cb453b0a1a` 迁入。保留 `common.paths` 的 Pod 本地数据根和 `logs/process_cli` 读取回退。为避免提前触发工作区迁移或日志初始化，将 JSONL 共用函数和容量常量移到轻量模块 `common/_jsonl.py`，进入写入锁时才导入 portalocker。普通调用仍通过 `common.utils.append_jsonl_log`。审计关闭时的独立进程导入与迁移前一致，没有加载 `common.utils` 或创建审计目录。

cc-server 上使用独立的 Python 3.11 冻结环境。轮转候选树 `8e829f39d6efcbf19fb303f208c48e77a1d9a6d1` 通过 287 项测试，覆盖审批、日志目录、视频任务、直播和 Web 语音诊断。另用合成记录验证 24 次真实轮转后保留最新 21 份日志，共 420 MiB，文件及锁均为 0600。与智能审批配置修复叠加后，候选树 `a1acc8f3c5664833a736b12579cd10ac3d3a5310` 通过 321 项测试和 14 个模拟审批场景。以上候选树均不含开发文档和索引。默认超时保留 60 秒。未执行真实模型、界面全链路或非 Linux 原生验证。

## 检视修订

`39a29d7251` 修复了 Python 3.11.4 下 Reviewer 脱敏时可能吞掉嵌套命令前缀的问题。`reviewer_redaction.py` 用原子分组替换占有式重复，继续遮蔽敏感字面值，同时保留需要审批的命令证据。持久审计的字段白名单未变。

Windows 首次创建私有目录时，DACL 可以通过 `OWNER RIGHTS` 授权属主。提权进程还可能以本机管理员组作为新对象的默认属主。旧检查会在这两种情况下误拒写入。现在同时读取 `TokenUser` 和 `TokenOwner`，按持久审计契约核实属主后再检查 DACL。

在 Windows 上用 Python 3.13.15 分别复现了用户属主的 `audit_shared_dacl` 和管理员组默认属主的 `audit_owner_or_dacl`。修复后两种属主的 ACL 校验均通过，提权进程的首次写入、追加、20 MiB 轮转及备份权限校验也通过。Linux 模拟用例另覆盖非默认管理员组、任意其他组、额外共享授权和 NULL DACL。
