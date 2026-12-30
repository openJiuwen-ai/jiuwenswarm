---
id: F_20261225_1156_skill-publish-mariadb
title: 企业版普通 Skill 发布迁移至 MariaDB
type: F
author: waunlee
author_email: wangli143@huawei.com
modules: [agent-server, enterprise]
files:
  - jiuwenswarm/server/app_agentserver.py
  - jiuwenswarm/server/management/assets.py
  - jiuwenswarm/enterprise/capabilities/workspace/zones.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_api.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_context.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_service.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_store.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_artifacts.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_mariadb_store.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_tables.py
  - tests/unit_tests/server/marketplace/test_asset_publish_enterprise.py
  - tests/unit_tests/enterprise/workspace/test_workspace_path_delete.py
  - tests/integration/agentserver/test_skill_publish_mariadb.py
  - docs/zh/skill-publish-mariadb.md
  - docs/en/skill-publish-mariadb.md
designs: []
design_note: 依据仓外《企业版 Skill 发布存储改造设计（MariaDB）》V1.1 实施，无仓内 D 编号。
migration_source: .agents/agent-docs/features/F_20261225_1156_skill-publish-mariadb.md
migration_revision: 1a2326b318b9870d48563ef305eaba28d41b2965
migration_blob: 924d7b0d0dc9b5771efaddc0cedc9aecce671633
migration_sha256: e586563b78272028568eb254101bd929886a4cb64fd03c51e63c5c9e0f48d0fb
---

# 企业版普通 Skill 发布迁移至 MariaDB

## 关联依据与决策

2026-12-25，围绕 [Issue #8816](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8816) 落地[普通 Skill 发布存储契约](../specs/jiuwenswarm/server/runtime/S_07_skill-publish-mariadb.md)。开发基线为 jiuwenswarm 7f27a01a、agent-runtime efea5b05、agent-gateway 29ab331e。既有 Gateway IAM 校验、SkillHub 上传和审核规则保持有效。

## 实施与边界

租户目录隔离无法约束同一租户始终由同一节点处理。AgentServer 使用现有 Gateway 数据库参数，启动时按定义创建草稿、操作和请求映射三表。升级权限不足时由 DBA 使用[配套手册](../../../docs/zh/skill-publish-mariadb.md)。不增加共享密钥，不自动迁移旧记录。

用户确认的发布包与上传附件生命周期不同。V1.1 将发布包改为工作区 uploads/publishing 下的草稿目录，替代 V1.0 的临时路径。复用打包器和校验逻辑，完成后只保留 ZIP。工作区禁止从上级目录递归删除发布包。数据库锁和唯一索引限定并发，过期租约不会导致自动重发。

V1.2 正式支持不同 UID、相同受信 GID 的副本。允许从 0770 目录推导共享组，仅调整本次新对象和属主可管理的发布根目录。真实身份探针复用生成、提交前摘要校验和清理路径，分别验证读、拒写和删除权限。

### 企业版存储边界调整

由版本决定存储。取消原先为企业版 GitCode 模式、模板、Agent 组和旧 ID 保留的本地兼容分支。AgentServer 在访问存储前校验鉴权模式、资源类型和 ID。个人版行为保持不变。网关仍沿用既有鉴权和转发规则，后端负责最终拒绝。数据库表和连接配置不变。

本轮回归在 Windows、Python 3.12 和临时 MariaDB 11.8.8 上执行。运行 `python -m pytest tests/unit_tests/server/marketplace/test_*publish*.py tests/unit_tests/enterprise/workspace/test_workspace_path_delete.py`（文件名通配符由 PowerShell 展开），507 项通过。1 项 MCP 路径检查在 Windows 上失败，在 7f27a01a 原始基线上单独复现。运行 `python -m pytest tests/integration/agentserver/test_skill_publish_mariadb.py`，13 项全部通过，覆盖首次建表、查询中断和恢复、非开放类型拒绝、隔离和并发提交。旧发布文件存在时的拒绝路径以及不创建本地目录也有单元测试覆盖。

在企业版发布分支对应的 OCP 开发环境中，新版 AgentServer 使用同一业务 Pod 完成普通 Skill 1.0.3 的检查、提交、审核后查询和下载核验。实际 SkillHub 只收到一次提交。MariaDB 保留一条发布请求，完成后清理了草稿目录和 ZIP。检查与提交后均未发现发布 SQLite 或 scope.key。跨节点接续验证来自上一版 1.0.2，本轮未重测。

企业版「我的专家」中两个空列表均无上传入口。只读发布历史接口对专家和专家团均返回 INVALID_KIND，HTTP 状态码为 500，错误映射仍需核对。未发起这两类资产的发布。

## 验证与已知遗留

- 使用临时 MariaDB 11.8.8 和部署兼容 SQL 模式验证独立进程并发建表、手工 SQL、受限账号、跨实例请求、会话附件清理、归属隔离、超时、篡改和迟到回执。
- Windows 发布及打包回归中，MCP 的 POSIX 绝对路径识别和 ZIP 脚本执行位测试在原始基线也失败。本次未改变其行为。
- 本地使用模拟 Hub。OCP 开发环境完成真实 Keycloak、首次发布、跨 Pod 查历史、更新版本、审核和下载验证。三个不同 UID 的同节点 Pod 在共享 EFS 上完成打包、读包与清理，但存储端统一文件属主，另一进程可写打开 ZIP。保留独立 UID 的 Linux 对照卷通过拒写测试。客户上线前需在保留实际属主的目标 PVC 上补做跨节点验收。回退前暂停提交、核对 unknown 任务并保留新表和文件。
