---
id: S_07_skill-publish-mariadb
title: 企业版普通 Skill 发布存储契约
type: S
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
---

# 企业版普通 Skill 发布存储契约

## 适用范围与身份

企业版发布仅支持普通 Skill，要求 `AGENTIC_HUB_AUTH_MODE=keycloak`（旧变量名 `TEAM_SKILLS_HUB_AUTH_MODE` 仍被读取），其余鉴权模式返回 `AUTH_MODE_UNSUPPORTED`。describe、prepare、commit、status、records、local_status 只使用现有 Gateway 逻辑库的 MariaDB 发布表。未开放类型（包括模板和 Agent 组）在连接发布存储前返回 `INVALID_KIND`。任何企业版发布路径均不得初始化或读写发布 SQLite、SkillPack SQLite 和 `scope.key`，也不探测旧文件是否存在。个人版保留原存储与鉴权行为。

Gateway 在可信链路传入 IAM 身份，Worker 从 TenantContext 取得租户。未绑定租户、默认租户以及客户端指定归属字段的请求均被拒绝。

以租户、逻辑工作区 `agent`、IAM 用户、目标 Hub 和鉴权方式共同确定可见范围。摘要仅用于定位，记录命中后逐字段精确比较。commit、status 可以省略 kind，仅接受 `skill-db-` 加 32 位小写十六进制 ID。旧草稿和旧任务 ID 直接返回 `not_found`，需重新检查生成草稿。数据库不可用时返回 `PUBLISH_UNAVAILABLE`，禁止转用 SQLite。

## 建表与文件

AgentServer 启动时仅为缺失表执行 Python 初始化，核对所有表结构。Worker 按需连接，只校验结构。异常时普通 Skill 返回 `PUBLISH_UNAVAILABLE`。权限、手工 SQL 和升级检查见[升级手册](../../../../../../docs/zh/skill-publish-mariadb.md)。

安装目录是描述和检查的来源。重新校验并生成的 ZIP 位于租户工作区 `uploads/publishing/<draft_id>/artifact.zip`，与会话上传附件隔离。数据库仅保存受控相对路径、大小、摘要和业务字段。禁止存储提交令牌。工作区删除接口保护发布目录和上层 uploads 目录，其他附件仍可删除。

同 UID 私有模式使用 0700 草稿目录与 0600 ZIP。不同 UID 的副本使用受信主组或附加组，支持从 0770 父目录显式继承 GID。发布根目录属主可补设 SGID，非属主只处理自己的新对象。新共享目录 2770，临时目录 0700，ZIP 0640。先核对新对象的实际 GID 与权限再开放草稿。跨 UID 验收须验证 B 能读不能写、C 能删除，并排除存储端统一属主造成的误判。

## 任务与回收

提交按草稿锁定，在同一事务登记任务和请求。重试返回原任务，同一请求指向不同草稿时拒绝，同一归属和目标版本只允许一个活跃任务。仅创建者可以上传一次，上传前复核包和有效租约。上传结果与审核状态分别展示。

租约按数据库时钟计算，初始 60 秒，每 15 秒续租。过期排队任务转 failed，过期上传任务转 unknown 并保留目标占用。终结时释放并发槽位并递增代次以拒绝迟到写入。清理只回收过期未提交或明确结束的包，保留历史。待核对任务保留原包，禁止自动重发。
