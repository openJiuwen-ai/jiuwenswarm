---
id: B_20261130_1533_team-migration-links
title: 团队 Skill 视图迁移兼容根内成员工作区链接
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/utils.py
  - tests/unit_tests/agentserver/test_skill_view_migration.py
designs: []
design_note: 修正迁移校验与既有 Core 成员工作区链接布局的兼容性，无独立设计。
---

# 团队 Skill 视图迁移兼容根内成员工作区链接

## 现象与影响

[Issue #7435](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7435) 报告企业版专家团和集群模式启动团队时报
`linked Team migration path is not supported`。附件日志中的会话诊断记录包含成员工作区上的同一错误，
但没有完整的原始异常堆栈；本记录的根因验证以当前代码和修复前后实际执行为依据。

在 develop 基线 `4df7f865fb6ab0d7aa51a7680215d84a64e5865d`，Core 创建的正常成员链接也会触发该错误。
即使成员没有旧 `skills/` 视图，扫描工作区入口时仍会失败。

## 关联设计与当前契约

本次恢复既有成员布局的可用性，没有新增公共 API、配置或存储格式。
核对的 Core 版本为锁定修订 `4f6a92b48f07da9b483f6eb3d6429c50aa1d3ca1`：

- `MemberWorkspaceBinder.setup()` 为预置和动态成员创建队内稳定入口，目标位于同一 Team home 的
  `jiuwen_team_members/`，使用 symlink 或 Windows junction。
- Core `S_24_evolvable-workspace` 规定消费者统一使用 `team_member_workspace_dir()`，对链接透明。
- Core `S_13_team-workspace` 规定 Skill 实体归共享库，工作区持有可见性声明；迁移必须保留已有授权。
- Swarm `TeamStoragePreparation.activate()` 仍以 `strict=True` 迁移，仅成功后记录准备缓存。

## 根因与修复决策

迁移的 `_safe_team_migration_path()` 原先拒绝路径上的所有链接，与 Core 正常成员布局冲突。
校验发生在视图读取前，异常经严格准备入口传播，阻止团队消费者继续执行。

修复保持配置中的逻辑路径作为 SDK 路径匹配依据，将其解析后的真实目录作为迁移边界。
逐级检查链接目标：只有仍处于真实 Team home 内的链接可以继续，越界链接仍在读取视图、写入授权或清理之前拒绝。
最终解析路径也须位于该边界内。配置的 Team home 本身可为兼容链接，内部越界检查同样有效。

旧 `skills/` 视图本身是合法根内链接时，清理应移除链接；POSIX symlink 使用 `unlink()`，
Windows junction 和普通目录使用 `rmdir()`。保留链接目标目录及不属于可移除副本的用户内容。

拒绝以下方案：

- 关闭严格模式或跳过所有链接：会绕过迁移失败，可能将未迁移的可见性错误缓存为准备成功。
- 只检查最终目标：无法拒绝先越出边界、再经后续链接回到根内的路径。
- 扫描前直接替换配置根的逻辑路径：SDK 仍可能返回兼容链接下的 metadata 路径，造成路径比较失败。
  本次仅解析安全边界，保持扫描和 SDK 返回路径的拼写一致。

## 回归证据与适用范围

候选关联回归和独立进程对照环境为 Windows、Python 3.12.10，使用上述 Core 修订和 Gateway
`463c4dcf7ace88e18c34cc24dc58248bd5d958a8` 的源码。环境中已安装的旧 Core/Gateway 未作为测试源码使用。

| 验证 | 结果 |
|---|---|
| 原版既有迁移与准备测试 | 44 通过、1 跳过 |
| 原版运行新增正常布局场景 | 10 个场景均因预期的迁移路径异常失败 |
| 候选关联回归 | 243 通过、1 跳过 |
| 独立进程调用原版 `configure_agent_teams_home()` | SDK 创建的成员链接触发同一错误，旧视图及用户文件完整 |
| 独立进程调用修复版同一入口 | 预置和动态成员迁移成功，allow-list 正确、成员链接及用户文件保留，重复准备成功 |

关联回归包括 `test_skill_view_migration.py`、`test_team_storage_preparation.py`、
`test_team_startup_boundary.py`、`test_team_shared_skills.py`、`test_skill_visibility_rpc.py`、
`test_skill_sync.py`、`test_expert_team_batch.py`、`test_team_trusted_dirs.py`、
`test_team_member_skill_toolkit_rail.py` 和 `test_expert_team_recovery.py`。

新增覆盖配置根兼容链接、根内各级链接、Core 实际成员链接、有/无旧视图、空视图清理及幂等；
反向覆盖普通根和兼容根下各级越界链接，以及越界后回根路径。
既有用例继续覆盖损坏授权、写入失败、显式授权、用户修改和嵌套链接的保留。

唯一跳过项是 Windows 未授权创建 symlink 时的既有 Skill 条目测试；本次目录链接测试均使用真实 junction 执行。
证据留存在本地 `artifacts/issue7435-fix-20261130/`，日志及运行数据不提交。

## 防错模式与资料同步

本缺陷的适用边界是 Skill 视图迁移；校验须同时满足 Core 的链接透明布局和迁移根的包含关系。
相关入口的 docstring 和回归测试维护该约束，Core 布局契约保持有效。
没有新增用户操作、配置或排障绕过步骤，无需修改用户使用说明。

## 遗留与后续

未在企业版 Linux Pod 部署，也未执行真实模型的家庭烹饪专家团或集群任务；本次执行证明存储准备入口与数据迁移行为。
Linux symlink 路径、企业部署及远端 CI 的验收结果需按各自环境确认。
附件报告提及的另一会话二次无回复不属于本修复范围。
