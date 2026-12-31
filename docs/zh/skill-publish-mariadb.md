# 企业版普通 Skill 发布 · MariaDB 升级建表手册 V1.2

对应 [Issue #8816](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8816)。企业版 AgentServer 仅开放普通 Skill 发布，统一使用现有 Gateway 逻辑库中的 MariaDB 表。个人版继续使用 SQLite。升级前请单独归档旧发布数据，企业版不自动导入历史，也不创建、探测或读取旧的发布 SQLite 和 `scope.key`。

- 企业版须配置 `AGENTIC_HUB_AUTH_MODE=keycloak`（旧变量名 `TEAM_SKILLS_HUB_AUTH_MODE` 仍然可用）。未配置或使用其他模式时，发布不可用并返回 `AUTH_MODE_UNSUPPORTED`。
- AgentServer 直接拒绝模板、Agent 组等未开放的类型，返回 `INVALID_KIND`。旧草稿和任务 ID 返回 `not_found`，请重新执行发布检查。
- MariaDB 连接、表结构检查或数据库查询失败时，发布接口返回 `PUBLISH_UNAVAILABLE`，不会切换到 SQLite。请先恢复数据库，再查询已有任务的状态。

> **默认由 AgentServer 启动时通过 Python 按表定义自动建表。升级时如果应用账号无权创建表或索引，请 DBA 用有权限的账号连接 `GATEWAY_DB_NAME` 指向的现有业务库，先执行第 2 节检查，再手动执行第 3 节 SQL，按第 4 节复核，最后按第 6 节重启验证。** 已知无权限时可在升级镜像前完成手工建表。无需给应用账号永久增加 DDL 权限。

## 1. 判断是否需要手工执行

| 检查结果 | 应执行的操作 |
| --- | --- |
| 空库或部分表缺失，应用可以建表和建索引 | 由 Python 创建缺失表，复核全部结构。正常情况下跳过手工 SQL。 |
| 应用仅具备读写权限，三张表和索引已完整 | 仅核对结构，发布模块跳过 DDL。继续第 6 节。 |
| 缺表，应用无 CREATE 或 INDEX 权限 | DBA 按第 2 至 4 节在原库中建缺失表、复核结构。 |
| 表已创建，部分索引尚未创建 | 第 3 节无法补齐已有表的索引。对照第 4 节，在第 5 节只执行缺失项，再复核。 |
| 已有对象类型、列、主键、索引定义不符，或已有数据发生冲突 | 暂停发布并记录差异，交 DBA 与研发评估。禁止自动删表、覆盖数据、重建唯一索引或强改已有列。 |
| 业务库不存在、连接失败、表对应用不可见 | 先核实连接配置和元数据可见性。不要依据空查询结果直接在其他库建表。 |

**组件边界**　企业版启用本流程时，由 AgentServer 在接收流量前注册独立的发布启动步骤。复用 `get_settings()`、`MySQLHandler.connect()` 及 `init_table()`。只对缺失表调用初始化方法，不调用 `init_database()`。团队、配额等模块有各自的初始化流程，应单独核对权限。

**表定义来源**　`jiuwenswarm/server/runtime/marketplace/asset_publish_tables.py` 用 `SKILL_PUBLISH_TABLES` 统一维护 `TableDefinition`、`ColumnDefinition` 和 `IndexDefinition`。三张表均调用 `with_reserve_columns()`。上线变更须同步 agent-runtime 的 `docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业版数据库表结构.md` 中的版本、入口、表清单和字段说明。

### 共享 PVC 和运行身份

下表以当前租户的 `profile_<tenant_key>/agent/` 为起点。

| 对象 | 相对位置 | 生命周期 |
| --- | --- | --- |
| 用户上传的 ZIP | `sessions/web_xxx/uploads/xxx.zip` | 随会话管理。清理会话不影响已检查的发布包。 |
| 已安装 Skill | `workspace/skills/<skill_name>/` | `describe` 读取元数据，`prepare` 对当前安装内容重新校验、规范化、打包。 |
| 发布 ZIP | `workspace/uploads/publishing/<draft_id>/artifact.zip` | `commit` 只上传检查时生成的 ZIP。MariaDB 记录相对路径、字节数、SHA-256、归属和状态。 |

目录名使用数据库中的 32 位小写十六进制草稿 ID。接口中的草稿和任务 ID 必须带 `skill-db-` 前缀，磁盘目录名不带前缀。发布根目录下的相对路径必须恰好是 `<draft_id>/artifact.zip`。无需创建旧版 `keycloak` 目录或新对象存储。

1. 正式支持同 UID 和不同 UID、同受信 GID 两种部署。各副本须挂载同一租户工作区，可遍历上级目录、读取已安装 Skill。保留租户隔离与归属校验。私有模式的草稿目录为 `0700`，ZIP 为 `0600`。
2. 共享模式要求所有副本的主组或附加组包含受信 GID。已有发布根目录可为 `0770` 或 `2770`。若要自动创建，最近的已存在父目录（`uploads` 或工作区）须为该组所有且具有 `0770`、`2770` 或 `2775` 权限。普通 `0775` 不启用共享。已有私有 `0700` 根目录保留原权限，切换模式前请由属主核对并设置该目录的组和权限，禁止递归放宽权限。
3. 先用测试会话上传安装。A 检查后，清理会话附件并修改已安装内容。由 B 提交，C 查状态，核对提交摘要与 A 返回的值一致。工作区接口拒绝整目录删除 `uploads` 和删除 `publishing` 子树，其他附件仍可单独删除。
4. 仅回收过期未提交或已确定结束的发布 ZIP。上传中或结果未知时保留 ZIP。若状态为 `unknown`，由运维先按目标、版本和时间向 Agentic Hub 核实，保留证据并核对原状态及租约代次，禁止自动重发。

### 跨 UID 权限与验收

| 对象 | 共享模式 | 验收要求 |
| --- | --- | --- |
| `uploads/publishing/` | `2770` | 目录属主为已有 `0770` 补设 SGID。非属主保留原模式，在新对象上显式落实 GID。 |
| `<draft_id>/` | `2770` | 仅在 ZIP 完成后开放组访问，允许其他副本删除制品。 |
| `artifact.zip` | `0640` | 属主读写、组只读。清理依赖目录的写入与执行权限。 |
| 打包临时目录 | `0700` | 打包期间仅属主可访问。 |

新建对象会回读 GID 和模式，发现不匹配时中止发布。不得使用 `0777`、`0666` 或为共享组授予 ZIP 写权限。上线前检查 PVC 是否将多个进程映射成同一文件属主。若映射为同一 UID，跨 Pod 能读包仍不足以证明组只读隔离。

使用独立可清理目录和同一组内三个真实 UID，依次运行 [权限探针](../../tests/integration/agentserver/skill_publish_gid_probe.py)。`BASE` 为可写共享目录，`GID` 为数字组号。B、C 使用 A 输出的草稿 ID、摘要和进程 UID。

```bash
python -m tests.integration.agentserver.skill_publish_gid_probe prepare "$BASE" "$GID"
python -m tests.integration.agentserver.skill_publish_gid_probe verify "$BASE" "$GID" "$DRAFT" "$SHA256" "$UID_A"
python -m tests.integration.agentserver.skill_publish_gid_probe clean "$BASE" "$GID" "$DRAFT" "$SHA256" "$UID_A"
```

验收要求为 A 的文件属主与进程 UID 相同，B 返回 `digest_ok=true`、`writable=false`，C 返回 `removed=true`。探针覆盖提交前读包校验和文件清理。真实 Hub 提交、审核和过期任务选择需另行验证。

## 2. 执行前核对

1. 暂停普通 Skill 的新提交，排空在途任务，保留原数据及配置备份。指定一个 DBA 会话执行，避免同一时间由其他实例发起建表。
2. 在数据库客户端选中目标环境的 **gateway 逻辑库**。库名以该环境 `GATEWAY_DB_NAME` 的实际值为准。以下 SQL 使用当前库，不含写死的 `USE`、建库、删表、授权或数据迁移操作。
3. 先执行下列只读检查。若库名为空、与配置不符、目标为只读副本、默认引擎不是 InnoDB 或库字符集不是 utf8mb4，请先停止，由 DBA 核实。请勿为执行本手册临时关闭客户的 SQL 模式。

```sql
SELECT DATABASE() AS current_db, VERSION() AS db_version,
       CURRENT_USER() AS effective_account,
       @@SESSION.sql_mode AS session_sql_mode,
       @@SESSION.default_storage_engine AS default_engine,
       @@GLOBAL.read_only AS server_read_only;

SELECT SCHEMA_NAME, DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME
FROM information_schema.SCHEMATA
WHERE SCHEMA_NAME = DATABASE();

SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_COLLATION
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('skill_publish_drafts', 'skill_publish_operations', 'skill_publish_requests')
ORDER BY TABLE_NAME;

SHOW GRANTS FOR CURRENT_USER;
```

- 将查询结果与部署配置逐项核对。应用账号和 DBA 账号分别检查，授权输出仅供本地核查。对同名表先执行第 4 节检查，排除视图、列类型不一致和已有同名异构索引。
- 实际版本以查询结果为准。兼容性验证使用的模式为 `PIPES_AS_CONCAT,ANSI_QUOTES,IGNORE_SPACE,ORACLE,NO_KEY_OPTIONS,NO_TABLE_OPTIONS,NO_FIELD_OPTIONS,STRICT_TRANS_TABLES,NO_AUTO_CREATE_USER,SIMULTANEOUS_ASSIGNMENT`。保留部署环境原值，不将这一串模式用于 MySQL。
- 现有框架分步执行建表和建索引。自动路径需要相应的 `CREATE` 及 `INDEX` 权限。运行时应能读取表结构，且对新增表有 `SELECT`、`INSERT`、`UPDATE`、`DELETE` 权限。授权范围由 DBA 按环境管理。

## 3. 权限不足时由 DBA 手动建表

在已确认的目标库执行下列完整代码块。三表由所有租户共享，只需按业务库执行一次。表继承业务库的 utf8mb4 字符集和排序规则，显式指定 InnoDB。每条语句内同时创建主键及二级索引。

**遇到错误立即停止。** DDL 可能已部分生效。记录报错和已完成的对象，再执行第 4 节检查。不要假设回滚事务能撤销已完成的建表动作。`IF NOT EXISTS` 仅跳过同名表，不能校验或修复旧结构。

```sql
CREATE TABLE IF NOT EXISTS `skill_publish_drafts` (
  `draft_id` VARCHAR(32) NOT NULL,
  `tenant_key` VARCHAR(32) NOT NULL,
  `workspace_id` VARCHAR(128) NOT NULL,
  `iam_user_id` VARCHAR(64) NOT NULL,
  `hub_url` TEXT NOT NULL,
  `auth_mode` VARCHAR(16) NOT NULL,
  `owner_hash` VARCHAR(64) NOT NULL,
  `local_id` VARCHAR(256) NOT NULL,
  `local_id_hash` VARCHAR(64) NOT NULL,
  `package_name` TEXT NOT NULL,
  `version` VARCHAR(32) NOT NULL,
  `target_asset_id` TEXT NULL,
  `artifact_path` TEXT NOT NULL,
  `size_bytes` BIGINT NOT NULL,
  `artifact_sha256` VARCHAR(64) NOT NULL,
  `request_json` LONGTEXT NOT NULL,
  `expires_at` DOUBLE NOT NULL,
  `created_at` DOUBLE NOT NULL,
  `reserve1` VARCHAR(256) NULL,
  `reserve2` BIGINT NULL,
  `reserve3` BIGINT NULL,
  `reserve4` TEXT NULL,
  `reserve5` JSON NULL,
  PRIMARY KEY (`draft_id`),
  INDEX `ix_spd_resource` (`owner_hash`, `local_id_hash`, `created_at`),
  INDEX `ix_spd_expiry` (`expires_at`, `draft_id`)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS `skill_publish_operations` (
  `seq` BIGINT NOT NULL AUTO_INCREMENT,
  `operation_id` VARCHAR(32) NOT NULL,
  `draft_id` VARCHAR(32) NOT NULL,
  `tenant_key` VARCHAR(32) NOT NULL,
  `workspace_id` VARCHAR(128) NOT NULL,
  `iam_user_id` VARCHAR(64) NOT NULL,
  `hub_url` TEXT NOT NULL,
  `auth_mode` VARCHAR(16) NOT NULL,
  `owner_hash` VARCHAR(64) NOT NULL,
  `local_id` VARCHAR(256) NOT NULL,
  `local_id_hash` VARCHAR(64) NOT NULL,
  `package_name` TEXT NOT NULL,
  `version` VARCHAR(32) NOT NULL,
  `target_asset_id` TEXT NULL,
  `execution_status` VARCHAR(16) NOT NULL,
  `active_key` VARCHAR(64) NULL,
  `slot_no` INTEGER NULL,
  `owner_id` VARCHAR(128) NOT NULL,
  `lease_epoch` BIGINT NOT NULL,
  `lease_until` DOUBLE NULL,
  `result_json` LONGTEXT NULL,
  `error_json` LONGTEXT NULL,
  `created_at` DOUBLE NOT NULL,
  `updated_at` DOUBLE NOT NULL,
  `reserve1` VARCHAR(256) NULL,
  `reserve2` BIGINT NULL,
  `reserve3` BIGINT NULL,
  `reserve4` TEXT NULL,
  `reserve5` JSON NULL,
  PRIMARY KEY (`seq`),
  UNIQUE INDEX `uq_spo_op` (`operation_id`),
  UNIQUE INDEX `uq_spo_draft` (`draft_id`),
  UNIQUE INDEX `uq_spo_active` (`active_key`),
  UNIQUE INDEX `uq_spo_slot` (`owner_hash`, `slot_no`),
  INDEX `ix_spo_history` (`owner_hash`, `local_id_hash`, `created_at`, `seq`),
  INDEX `ix_spo_lease` (`execution_status`, `lease_until`, `seq`)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS `skill_publish_requests` (
  `seq` BIGINT NOT NULL AUTO_INCREMENT,
  `tenant_key` VARCHAR(32) NOT NULL,
  `workspace_id` VARCHAR(128) NOT NULL,
  `iam_user_id` VARCHAR(64) NOT NULL,
  `hub_url` TEXT NOT NULL,
  `auth_mode` VARCHAR(16) NOT NULL,
  `owner_hash` VARCHAR(64) NOT NULL,
  `request_id` TEXT NOT NULL,
  `request_id_hash` VARCHAR(64) NOT NULL,
  `operation_id` VARCHAR(32) NOT NULL,
  `created_at` DOUBLE NOT NULL,
  `reserve1` VARCHAR(256) NULL,
  `reserve2` BIGINT NULL,
  `reserve3` BIGINT NULL,
  `reserve4` TEXT NULL,
  `reserve5` JSON NULL,
  PRIMARY KEY (`seq`),
  UNIQUE INDEX `uq_spr_request` (`owner_hash`, `request_id_hash`),
  INDEX `ix_spr_op` (`operation_id`)
) ENGINE=InnoDB;
```

## 4. 建表后复核结构

使用 DBA 账号核对全部对象，再切换到应用账号确认相同对象可见。以下 SQL 只读取元数据。客户的 SQL 模式可能使 `SHOW CREATE TABLE` 省略部分选项，验收以元数据和程序结构校验为准。

```sql
SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_COLLATION
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('skill_publish_drafts', 'skill_publish_operations', 'skill_publish_requests')
ORDER BY TABLE_NAME;

SELECT TABLE_NAME, COUNT(*) AS column_count
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('skill_publish_drafts', 'skill_publish_operations', 'skill_publish_requests')
GROUP BY TABLE_NAME ORDER BY TABLE_NAME;

SELECT TABLE_NAME, ORDINAL_POSITION, COLUMN_NAME, COLUMN_TYPE,
       IS_NULLABLE, COLUMN_DEFAULT, EXTRA, COLLATION_NAME
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('skill_publish_drafts', 'skill_publish_operations', 'skill_publish_requests')
ORDER BY TABLE_NAME, ORDINAL_POSITION;

SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, INDEX_TYPE,
       GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX SEPARATOR ',') AS index_columns,
       COUNT(SUB_PART) AS prefix_column_count
FROM information_schema.STATISTICS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('skill_publish_drafts', 'skill_publish_operations', 'skill_publish_requests')
GROUP BY TABLE_NAME, INDEX_NAME, NON_UNIQUE, INDEX_TYPE
ORDER BY TABLE_NAME, INDEX_NAME;
```

### 4.1 数量与类型

| 表名 | 字段数（含预留列） | 主键 | 唯一二级索引 | 普通二级索引 |
| --- | ---: | --- | ---: | ---: |
| `skill_publish_drafts` | 23 | `draft_id` | 0 | 2 |
| `skill_publish_operations` | 29 | `seq` 自增 | 4 | 2 |
| `skill_publish_requests` | 16 | `seq` 自增 | 1 | 1 |

应返回 3 张 InnoDB 基表，共 68 列、3 个主键、5 个唯一二级索引、5 个普通二级索引。最后一个查询共 13 行。还需对照第 3 节逐项检查列类型、长度、可空性、自增和索引列顺序。所有索引均为整列 BTREE，`prefix_column_count` 为 0。

各表末尾的 `reserve1` 至 `reserve5` 均可空且未使用。分别为 VARCHAR(256)、BIGINT、BIGINT、TEXT、JSON。MariaDB 的 [JSON 类型](https://mariadb.com/docs/server/reference/data-types/string-data-types/json) 是 LONGTEXT 的别名，`reserve5` 可能显示为带 utf8mb4_bin 排序规则的 longtext。核查时同时检查 JSON 有效性约束。INTEGER 和 INT 为等价类型，数值显示宽度不代表不同存储类型。

### 4.2 二级索引逐项核对

| 表名后缀 | 索引名 | NON_UNIQUE | 列顺序 |
| --- | --- | ---: | --- |
| drafts | `ix_spd_resource` | 1 | `owner_hash,local_id_hash,created_at` |
| drafts | `ix_spd_expiry` | 1 | `expires_at,draft_id` |
| operations | `uq_spo_op` | 0 | `operation_id` |
| operations | `uq_spo_draft` | 0 | `draft_id` |
| operations | `uq_spo_active` | 0 | `active_key` |
| operations | `uq_spo_slot` | 0 | `owner_hash,slot_no` |
| operations | `ix_spo_history` | 1 | `owner_hash,local_id_hash,created_at,seq` |
| operations | `ix_spo_lease` | 1 | `execution_status,lease_until,seq` |
| requests | `uq_spr_request` | 0 | `owner_hash,request_id_hash` |
| requests | `ix_spr_op` | 1 | `operation_id` |

对同列、相同顺序及相同唯一性的异名等价索引，记录差异并由 DBA 确认，不重复创建。同名但定义不同的索引不得直接跳过。

## 5. 仅在首次建表部分成功时补索引

本节用于表和字段已齐全，但应用在单独创建索引时因权限不足中断的情况。已有索引完整则跳过整节。已上线表结构变更须另行评审。

### 5.1 检查重复键

暂停相关写入后，对缺失的唯一索引执行相应查询。每条应返回 **零行**。若存在冲突，停止操作并保留原数据，交业务负责人核对。空闲任务的 `active_key` 和 `slot_no` 可为 NULL，检查时已排除。

```sql
SELECT `operation_id`, COUNT(*) AS duplicate_count
FROM `skill_publish_operations`
GROUP BY `operation_id` HAVING COUNT(*) > 1;

SELECT `draft_id`, COUNT(*) AS duplicate_count
FROM `skill_publish_operations`
GROUP BY `draft_id` HAVING COUNT(*) > 1;

SELECT `active_key`, COUNT(*) AS duplicate_count
FROM `skill_publish_operations`
WHERE `active_key` IS NOT NULL
GROUP BY `active_key` HAVING COUNT(*) > 1;

SELECT `owner_hash`, `slot_no`, COUNT(*) AS duplicate_count
FROM `skill_publish_operations`
WHERE `slot_no` IS NOT NULL
GROUP BY `owner_hash`, `slot_no` HAVING COUNT(*) > 1;

SELECT `owner_hash`, `request_id_hash`, COUNT(*) AS duplicate_count
FROM `skill_publish_requests`
GROUP BY `owner_hash`, `request_id_hash` HAVING COUNT(*) > 1;
```

### 5.2 逐条补建

**只复制第 4 节确认缺失且不存在等价索引的那一条语句。请勿整节批量执行。** 如遇重复索引、重复键、锁等待或权限错误，停止并复查。完成后重新运行第 4 节。

```sql
CREATE INDEX `ix_spd_resource` ON `skill_publish_drafts` (`owner_hash`, `local_id_hash`, `created_at`);
```

```sql
CREATE INDEX `ix_spd_expiry` ON `skill_publish_drafts` (`expires_at`, `draft_id`);
```

```sql
CREATE UNIQUE INDEX `uq_spo_op` ON `skill_publish_operations` (`operation_id`);
```

```sql
CREATE UNIQUE INDEX `uq_spo_draft` ON `skill_publish_operations` (`draft_id`);
```

```sql
CREATE UNIQUE INDEX `uq_spo_active` ON `skill_publish_operations` (`active_key`);
```

```sql
CREATE UNIQUE INDEX `uq_spo_slot` ON `skill_publish_operations` (`owner_hash`, `slot_no`);
```

```sql
CREATE INDEX `ix_spo_history` ON `skill_publish_operations` (`owner_hash`, `local_id_hash`, `created_at`, `seq`);
```

```sql
CREATE INDEX `ix_spo_lease` ON `skill_publish_operations` (`execution_status`, `lease_until`, `seq`);
```

```sql
CREATE UNIQUE INDEX `uq_spr_request` ON `skill_publish_requests` (`owner_hash`, `request_id_hash`);
```

```sql
CREATE INDEX `ix_spr_op` ON `skill_publish_requests` (`operation_id`);
```

## 6. 重启、验证与回退

1. 确认应用账号能看见新表及完整字段、索引。以下查询用于验证读取权限。写入、更新和删除能力应结合授权结果及隔离测试环境的完整发布流程确认。

```sql
SELECT draft_id, owner_hash FROM skill_publish_drafts LIMIT 0;
SELECT operation_id, execution_status FROM skill_publish_operations LIMIT 0;
SELECT operation_id, request_id_hash FROM skill_publish_requests LIMIT 0;
```

2. 先启动一个新版 AgentServer 实例，核对目标库名、三表检查结果及发布模块就绪状态。结构已齐时，发布初始化不应再发出 CREATE、ALTER 或其他 DDL。若失败，按数据库错误码区分建表权限、索引权限、读写权限及连接问题，保留脱敏日志。不得自动改用 SQLite。
3. 用测试租户打开普通 Skill 发布面板，检查包名和显示名能正常填入。实例 A 检查、实例 B 提交、实例 C 查状态，同一请求重试应取得同一操作 ID。使用另一租户验证记录不可见。受控测试仅使用允许上传的测试资产。
4. 确认在途任务不受新实例启动影响。验证完成后扩容并恢复普通 Skill 发布流量。业务已返回待审核时，需向 Agentic Hub 核对审核结果。
5. 若升级失败，暂停新提交，保留新表、日志与 ZIP。先核对已提交和结果未知的任务，再按变更计划回退镜像与原配置。旧版无法读取新表历史。不得删除新表或将同一任务再次上传。

## 7. 开发与交付核对

- 按表定义长度校验输入，不截断超长值。三张表以 `draft_id` 和 `operation_id` 逻辑关联，写入任务和请求映射必须位于同一数据库事务内。保留已有发布结果需要的草稿元数据。
- 数据库中的草稿和操作 ID 是 32 位小写十六进制值，API 使用的 `skill-db-` 前缀由服务端解析。`owner_hash` 依次编码租户键、逻辑工作区 `agent`、IAM 用户、规范化 Hub 地址及 `keycloak`。各字段为四字节大端长度加 UTF-8 内容，拼接后取 SHA-256 小写十六进制摘要。`request_id_hash`、`local_id_hash` 为原始字符串 UTF-8 字节的 SHA-256 小写十六进制摘要。请求 ID 保留原值，上限 4096 个字符。摘要命中后逐项比较原值，禁止仅凭摘要放行。
- `active_key` 用相同的长度前缀编码方式对归属、资源类型、目标类型、目标值及版本取摘要。queued、uploading 和 unknown 占用目标，completed、failed 置为 NULL。`slot_no` 仅在 queued、uploading 时取 1 至 32，其他状态置为 NULL。
- `owner_id` 是执行实例标识，`iam_user_id` 是可信用户身份。`lease_epoch` 用于拒绝旧代次写入。时间字段统一为数据库时钟的 Unix 秒，使用 DOUBLE。结果或错误只记录允许的字段，禁止入库访问令牌、授权头和密钥。
- 在相同配置的两个空测试库分别运行 Python 初始化和第 3 节 SQL。按第 4 节逐项比对逻辑结构，再用只有读写权限的账号重启验证。覆盖多副本并发首启和建表成功但索引失败的中断恢复场景。程序或字段变化时同步更新手册。

### 本地回归

在 jiuwenswarm 仓库根目录执行以下命令。集成测试仅使用本机独立的临时 MariaDB，设置 `SKILL_TEST_MARIADB_PORT` 和 `SKILL_TEST_MARIADB_PASSWORD` 后才运行。测试使用回环地址和专用实例的 root 账号，临时创建并回收随机命名的数据库与受限用户。禁止指向业务实例。测试替代了外部 Agentic Hub，现场仍需完成真实认证、跨节点挂载及审核验证。

```text
python -m pytest tests/unit_tests/server/marketplace/test_asset_publish_enterprise.py tests/unit_tests/enterprise/workspace/test_workspace_path_delete.py
python -m pytest tests/integration/agentserver/test_skill_publish_mariadb.py
```

### 参考依据

团队及配额参考 `TeamStoreActor._init()` 和 `team_control_models.py`。数据库框架参考 `table_def.py` 及 `SQLAlchemyHandler.init_table()`。建表、索引与模式分别见 MariaDB [CREATE TABLE](https://mariadb.com/docs/server/reference/sql-statements/data-definition/create/create-table)、[CREATE INDEX](https://mariadb.com/docs/server/reference/sql-statements/data-definition/create/create-index) 和 [SQL_MODE](https://mariadb.com/docs/server/server-management/variables-and-modes/sql_mode)。
