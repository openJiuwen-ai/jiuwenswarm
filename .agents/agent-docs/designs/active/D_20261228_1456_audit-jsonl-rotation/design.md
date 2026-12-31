---
id: D-20261228-1456-audit-jsonl-rotation
title: 智能审批持久审计日志的安全轮转
type: D
slug: audit-jsonl-rotation
status: in-development
stage: active
approved-date: 2026-12-28
author: nypdmax
author_email: chengkunck@gmail.com
reviewers: [independent-reviewer]
created: 2026-12-28
updated: 2026-12-31
domain: security
modules: [agent-harness]
files:
  - jiuwenswarm/agents/harness/common/rails/permissions/persistent_audit.py
  - jiuwenswarm/common/utils.py
  - jiuwenswarm/common/_jsonl.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_audit_files.py
  - jiuwenswarm/agents/harness/common/rails/permissions/reviewer_redaction.py
  - jiuwenswarm/extensions/video_duplex/tests/backend/test_task_diagnostics.py
  - tests/system_tests/test_readonly_observation_live.py
  - tests/unit_tests/agentserver/permissions/test_audit_rotation.py
  - tests/unit_tests/agentserver/permissions/test_persistent_audit.py
  - tests/unit_tests/agentserver/permissions/test_reviewer_local_audit.py
tags: [smart-approval, audit, jsonl]
scope: 独立审计文件的容量、私有性、脱敏和写入失败处理
related: []
---

# 智能审批持久审计日志的安全轮转

本文保留 0.2.10 分支的设计依据。develop 迁移沿用该契约，共用函数位于无工作区初始化副作用的 `common/_jsonl.py`，配置模板由单独的配置修复维护。见[实施记录](../../../feature-impl/F_20261228_1512_audit-jsonl-rotation.md)。

## 1. 建议

保留 `permission_audit/auto_permission.jsonl`，从现有 `append_jsonl_log()` 提取可复用的加锁、容量判断和编号轮转逻辑。审计写入器继续决定哪些字段允许落盘，并负责安全打开文件。每个文件上限 20 MiB，保留最近 20 个备份。

## 2. 基线与范围

依据当前 PR !13497 的 `04c0bf03bc`。以下是已核对的现状。

| 位置 | 已有能力与缺口 |
| --- | --- |
| `permissions/audit.py::emit_permission_audit` | 标准字段走普通日志。只有原生持久化写入器收到本地详情。普通日志还会汇入其他日志文件。 |
| `permissions/persistent_audit.py::PersistentAuditWriter.write` | 按次打开、检查并追加一行，未限制文件大小。审计写入失败返回降级结果，不改变审批结论。 |
| `jiuwenswarm/common/utils.py::append_jsonl_log` | 已有 20 MiB、20 份备份、线程锁、跨进程锁、字节计数和编号轮转。默认文件打开、序列化和超大记录策略与审计要求有差异。 |
| `jiuwenswarm/common/utils.py::SafeRotatingFileHandler` | 用于常规应用日志，按时间戳复制后截断，不能直接提供审计所需的私有文件创建、描述符检查和跨进程写入顺序。 |

在隔离 Linux 目录使用合成数据对照，进程 `umask 022` 下通用 JSONL 方法轮转后，原有 `0600` 文件作为 `.1` 保留，新文件和锁文件均为 `0644`。直接替换写入方法会丢失私有性保证。现有审计写入器创建 `0600` 文件，合成的绝对路径、密钥标记及未准入字段均未落盘。该样本仅用于分析基线。

仅覆盖现有 `PersistentAuditWriter` 消费路径，包括审批器构造与配置刷新。沿用 `permissions.auto.persistent_audit_enabled`，默认关闭。保留现有数据根解析和 `auto_permission_audit_v1`。不新增配置开关，不改普通日志、审批判定、模型请求、无持久化写入器的入口或旧版目录配置解析。

## 3. 文件契约与前提

- 活动文件始终使用原名。`.1` 最新，`.20` 最旧。单个审计根的 21 份日志正常上限为 420 MiB，另有一个无业务内容的 `.lock` 文件。只管理精确的 20 个编号槽位。
- 用最终输出字节数计算，包含换行符。等于 20,971,520 字节可写，超过则先轮转。单条记录不跨文件。单行自身超限时拒绝本次持久化，不破坏历史记录。
- 采用应用控制的本地目录，要求只有受信任的进程可更改其目录项。现有数据根为信任边界。审计子目录必须是真实目录，POSIX 下新建使用 `0700`，已有目录须属当前有效用户且组和其他用户不可写。拒绝链接、可被替换的父目录及不满足前提的根。不能以路径预检代替文件描述符检查。
- 该方案面向共同遵守同一把锁的写入进程。混跑旧版无锁写入器、外部轮转器并行修改及不提供可靠锁的共享文件系统不在保证范围。上线前统一切换写入进程，停止对同一路径的外部轮转。

## 4. 复用边界和取舍

```mermaid
flowchart TD
    A[审批事件] --> B[现有字段筛选和脱敏]
    B --> C[普通日志仅接收标准字段]
    B --> D[持久化启用时进入审计写入器]
    D --> E[共用线程锁和跨进程文件锁]
    E --> F[安全打开并校验文件描述符]
    F --> G[按私有性组装记录并计算字节数]
    G --> H{追加后是否超限}
    H -->|否| I[写入完整行并关闭后释放锁]
    H -->|是| J[预检备份槽位并执行编号轮转]
    J --> K[用私有权限重开并重新生成最终行]
    K --> I
```

1. 沿用 `common/utils.py` 的 JSONL 路径。保留 `append_jsonl_log(path, record, ...)` 的现有签名及视频诊断调用行为。将锁作用域、超限判断和轮转动作提取为内部共用函数。审计模块传入安全打开锁文件的方式，复用现有容量常量。通用层不依赖审批模块，不接收原始工具参数或模型对象。
2. 共用编号轮转采用 `RotatingFileHandler(..., delay=True).doRollover()`，只在需要轮转时执行。调用前关闭本次活动文件句柄，处理器不承担审计文件的创建或重开，也不走 `logger.emit`。沿用 Python 的编号顺序，必须先满足第 5 节的路径前提。通用诊断继续沿用既有编码、换行、超大单条保留等约定。
3. 复用已有审计脱敏和原生写入器的私有性判断。普通日志过滤器处理的是日志消息与异常，无法替代按字段授权、完整文本脱敏和实际写入目标校验。无需引入新日志服务、异步队列、后台扫描或独立制定一套脱敏规则。

## 5. 写入与隐私设计

### 5.1 写入顺序

1. 沿用 `_build_record()` 构造脱敏后的基础记录，时间戳只生成一次。在锁外准备不依赖文件状态的内容。持久化关闭时不创建目录、锁或日志。
2. 复用加锁逻辑，审计模块提供独立的进程内锁，视频诊断继续使用原有的全局锁，避免互相阻塞。先获取审计线程锁，再用 `portalocker` 锁定同一目录下的 `auto_permission.jsonl.lock`。沿用现有 JSONL 跨进程互斥方式，审计使用有界等待，线程和进程锁共用 1 秒等待预算，超时降级。锁文件保持稳定，不能跟随日志改名或删除。用安全 opener 创建和校验锁文件，拒绝符号链接、硬链接和非普通文件。检查锁定的实际文件与目录项身份。
3. 锁内打开活动文件，沿用 `_open_audit_file` 的追加、`O_NOFOLLOW`、`O_NONBLOCK` 及 `0600` 创建方式。核对 `lstat` 与 `fstat` 的设备和文件号、类型、所有者、链接数和权限。读取大小取自打开的描述符。对非空文件通过同一文件身份的受控读取检查最后一个字节，应为 LF。不能确认完整行尾时停止追加。新建时使用排他创建，若发生身份冲突则放弃本次写入。
4. 对基础记录取独立副本。只有最终文件满足私有性条件时，才由 `_add_local_details()` 加入已脱敏的详情。保持当前紧凑 JSON、键排序和 ASCII 转义，明确以 UTF-8 加一条 LF 生成待写字节。禁止 `default=str` 意外展开新对象。先拒绝超大单行，再判断文件剩余容量。
5. 需要轮转时，在同一把锁内逐一核对活动文件及所有已占用的备份槽位。用不跟随链接的检查识别悬空链接。遇到异常立即中止，不能删除或覆盖可疑条目。关闭活动文件，复核目录和源文件身份，再执行编号轮转。归档沿用原文件权限，轮转后核对新 `.1` 与原活动文件身份一致。新活动文件必须通过安全 opener 建立。重新校验新描述符、从基础记录重新决定详情、重算大小，绝不沿用旧文件允许的私有字段。
6. 通过已校验的同一描述符追加完整行，检查实际写入字节、刷新并关闭，再释放文件锁及线程锁。仅成功完成时返回 `persisted=True`。失败不绕过锁、不改写已有日志、不回退至普通日志输出私有详情。

### 5.2 权限与兼容

| 情况 | 处理 |
| --- | --- |
| Linux 新活动文件、锁和备份 | 文件从创建起最多 `0600`，不依赖先创建再改权限。须为当前有效用户所有的普通文件且硬链接数为 1。使用已有 `_is_private_audit_file(fd)` 判定详情资格。 |
| 已存在的共享普通文件 | 保留当前对本用户、单链接共享文件仅写标准字段的兼容行为，不私自修改原权限。到达轮转边界时拒绝将共享文件自动纳入私有备份，返回降级并提示管理员离线移存旧文件。下次写入再创建私有文件。 |
| 非本人文件、链接、设备、管道、异常归档或锁 | 拒绝写入或轮转，不跟随、不修改权限、不删除。不能验证时禁止写入任何私有详情。 |
| macOS、Windows | 延续非 Linux 只写标准字段的约定。macOS 对创建和归档校验 POSIX 权限及扩展 ACL，特别是继承的读取授权。Windows 校验受控目录、重解析点、所有者和 DACL。不能仅凭模式位推断 ACL。无法确认受控访问范围时停止新建或轮转并报告降级。 |

不将本地详情扩展到其他平台。macOS 扩展 ACL 及 Windows 访问控制和文件占用时的重命名行为需要原生验证。部署中若审计根允许不受信任的主体替换目录项，应拒绝在该根上使用基于路径的轮转，不能仅靠事前检查承诺消除竞态。

### 5.3 脱敏和失败语义

- 标准记录继续走 `build_sanitized_audit_fields()`、`EXTRA_ALLOWLIST` 和 `sanitize_audit_field()`。仅保留必要的决策和统计信息。不得添加原始工具参数、参数摘要或随意透传的扩展字段。
- 本地详情沿用 `audit.py` 的原生写入器限制。仅满足私有性时可包含调用 ID，只有模型评估记录可包含 `model_recommendation`。沿用 `_sanitize_model_rationale()` 和 `redact_reviewable_payload_text()`，完整脱敏和残留检查后再按 1,024 字符上限截断。正则规则不能保证识别一切敏感文本，仍必须保持文件隔离。
- 归档只移动已生成的文件，避免二次解析或将正文复制进普通日志。写入失败沿用 `PersistentAuditWriteResult`，不得改变工具审批。调用方可能忽略写入结果，因此由写入器在锁外发出限频告警，首次失败立即告警，持续失败按类别每分钟至多一次，恢复后报告一次。仅输出类别，不带路径、异常正文、调用 ID 和模型内容。普通日志仍按原规则记录标准事件。
- 多个编号移动并非一次事务。中途失败可能导致编号空洞或损失最旧备份。保留现存文件，不自动清空或重排修复，下次在锁内重新检查。进程崩溃、磁盘写满可能留下残行。本次不承诺断电无损或审计必达。发现残行时停止追加并告警，不能把下一行拼到残行后面。

## 6. 实施顺序

1. 先为现有 `append_jsonl_log` 补充边界回归，再抽取最小共用逻辑，验证两个视频诊断调用方。
2. 在 `persistent_audit.py` 接入文件安全检查及轮转，保持 `audit.py` 的普通日志输出和审批返回值不变。
3. 同步 `resources/config.yaml` 中文注释和中英文智能审批说明，删除“不自动轮转”的现状描述，列出命名、保留策略及异常处理。仅在实现验证通过后更新这些说明。
4. `tests/system_tests/test_readonly_observation_live.py::audit` 目前仅读活动文件。跨轮转取证应等待本次写入结束，保证读取期间无并发轮转，或短时持有同一把锁获取一致视图。按 `.20` 到 `.1` 再到活动文件的顺序读取，忽略锁和其他文件。核对读取范围并补充跨文件关联测试。

## 7. 升级和回退

- 启动或关闭时不批量改写历史文件。现有安全、合规大小的活动文件在下次写入时继续使用。上线前检查已有超大文件、共享文件及同名编号冲突。超过 20 MiB 的旧文件由管理员离线归档到轮转集合外，避免丢失记录或产生超标备份。未处理时拒绝继续扩写并给出告警。
- 持续降级期间，新审计记录可能缺失，无法通过恢复操作补写。恢复步骤为暂停该目录的所有写入进程，核对目录及文件归属、权限、链接与可用空间，将异常文件离线保存在权限受限的独立目录，排除不可信目录或名称冲突后恢复写入。核实下一条事件落盘、文件权限及恢复信号。不自动改权或删除旧文件。
- 回退前停止所有新写入者。旧版本仍可读取活动文件，备份保留为只读历史资料，旧版不会继续轮转。回退不自动恢复已过期的备份。

## 8. 验收条件

| 场景 | 验收证据 |
| --- | --- |
| 字节边界 | 用小阈值覆盖刚好等于、超 1 字节、中文转义、换行及单行超限。再用真实 20 MiB 阈值验证一次。正常文件均未超标。 |
| 编号和清理 | 连续超过 20 次轮转，只有活动文件和 20 个编号备份，最新记录顺序正确，无关文件、前缀相似文件及锁文件不受影响。 |
| 私有性 | 使用宽松 umask，首次创建和连续轮转后逐个核对所有者、权限、链接数和文件身份。覆盖共享文件、父目录和锁文件链接、悬空备份链接、硬链接及异常槽位。校验外部目标未改变。 |
| 脱敏 | 合成路径、密钥、跨截断边界文本、嵌套键和未准入字段。逐行解析活动文件和备份，再查普通日志及失败告警，确认敏感标记不泄露。合规私有文件的模型建议与最终结论能跨文件关联。 |
| 并发 | 多线程、多进程、多个写入器共用同一根并触发轮转。在保留窗口内逐条核对成功写入的唯一标记，不能丢失、重复或混行。锁竞争期间验证超时与恢复，并确认视频诊断持锁不会使审计写入等待。 |
| 故障与兼容 | 注入加锁、重命名、重开、写入、刷新失败和残行。对照审批结果、降级信号和目标文件，确认不自动放行、不连带阻断审批。覆盖告警限频、恢复提示和告警自身失败时的审批隔离。关闭开关不产生文件。普通日志和视频 JSONL 行为不变。 |
| 平台 | 在 cc-server 独立环境验证 Linux。非 Linux 需在相应平台验证标准字段、权限与文件占用行为。未验证的平台单列。 |

## 9. 需评审的取舍

建议将 20 MiB 作为严格上限，异常时允许放弃当次持久化并告警，保持审批链路原有可用性。旧共享文件或超大文件的离线处置会带来运维工作。若要求所有记录必达，需要另行定义故障和容量策略。对同步审批调用的锁等待时间要做实测，1 秒是等待预算上限，不能据此保证总写入延迟。

## 10. 评审记录

2026-12-28 独立技术复核结论为有保留通过，未发现阻塞项。已补充审计独立线程锁、跨文件一致读取、异常文件告警与恢复，以及非 Linux 平台 ACL 验证边界。需求方确认按此方案实施并在 cc-server 验证。

## 11. 依据与交接

- 仓库证据见第 2 节。现有测试包括 `tests/unit_tests/agentserver/permissions/test_persistent_audit.py`、`test_permission_audit.py`、`test_reviewer_local_audit.py` 和 `jiuwenswarm/extensions/video_duplex/tests/backend/test_task_diagnostics.py`。
- 编号策略及进程间同步边界参见 [Python 3.11 RotatingFileHandler](https://docs.python.org/3.11/library/logging.handlers.html#logging.handlers.RotatingFileHandler) 和 [多进程日志说明](https://docs.python.org/3.11/howto/logging-cookbook.html#logging-to-a-single-file-from-multiple-processes)。
- 设计阶段未改动原 PR，实施与验证结论以实施记录为准。
