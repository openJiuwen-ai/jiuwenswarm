---
id: S_02_persistent-audit-rotation
title: 智能审批持久审计的轮转与隐私
type: S
author: nypdmax
author_email: chengkunck@gmail.com
modules: [jiuwenswarm/agents/harness/common/rails/permissions, jiuwenswarm/common]
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/persistent_audit.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_audit_files.py
  - jiuwenswarm/common/utils.py
  - jiuwenswarm/agents/harness/common/rails/permissions/reviewer_redaction.py
  - jiuwenswarm/extensions/video_duplex/tests/backend/test_task_diagnostics.py
  - tests/system_tests/test_readonly_observation_live.py
  - tests/unit_tests/agentserver/permissions/test_audit_rotation.py
  - tests/unit_tests/agentserver/permissions/test_persistent_audit.py
  - tests/unit_tests/agentserver/permissions/test_reviewer_local_audit.py
---

# 智能审批持久审计的轮转与隐私

`permissions.auto.persistent_audit_enabled` 默认关闭。启动和配置刷新都由原生写入器负责持久化。关闭时不创建审计目录、日志或锁。普通权限日志不接收本地详情。

启用后写入数据根的 `permission_audit/auto_permission.jsonl`。沿用 `auto_permission_audit_v1` 和字段白名单，按最终 UTF-8 字节（含 LF）计量。追加后恰好 20 MiB 可写，超过先轮转，保留 `.1`（最新）到 `.20`。审计线程锁和固定的同目录 `.lock` 串行保护检查、轮转和追加，共用 1 秒等待预算。读取期间需确保无并发轮转。

使用可信本地数据根。POSIX 目录要求归当前用户所有且组和其他用户不可写。新建审计目录使用 `0700`，新日志和锁使用 `0600`。轮转前检查源文件和所有已占用的备份槽位。拒绝链接、非普通文件和不安全的归档。只有 Linux 私有文件可写调用标识和脱敏后的模型建议，轮转后根据新描述符重新判断。已有共享普通文件只允许标准字段，禁止归档。

Windows 目录、日志和锁的属主必须是当前进程用户。仅当进程令牌的默认属主为本机管理员组时，也接受该组作为属主。DACL 不能为 NULL。核实属主后，只接受授予当前用户、LocalSystem、本机管理员组或 `OWNER RIGHTS`（`S-1-3-4`）的权限。其他主体的授权会使写入降级。Windows 仅写入标准字段。

单条记录或旧文件超限、残行、权限异常和存储故障均使本次持久化降级，不改变审批结论。告警只带类别，按写入器和类别每分钟最多一次，恢复时提示一次。停止所有写入者后离线处理异常文件，再恢复服务。禁止混用旧版无锁写入器及外部轮转工具。

回归入口为 `test_audit_rotation.py`、`test_reviewer_local_audit.py`、`test_persistent_audit.py` 和视频诊断的 `test_task_diagnostics.py`。
