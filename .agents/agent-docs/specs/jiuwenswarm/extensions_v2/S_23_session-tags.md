---
id: S_23_session-tags
title: 当前会话标签 Ops 与事件规约
type: S
author: 刘瑜
modules:
  - jiuwenswarm/extensions_v2
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/extensions_v2/event_types/session_tags.py
  - jiuwenswarm/extensions_v2/session_tags/dispatch.py
  - jiuwenswarm/server/runtime/session/session_tags.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
---

# 当前会话标签规约

修订日期：2026-12-14。实施记录分别为 [查询](../../../features/F_20261208_1630_session-tags.md) 和 [写入与重命名](../../../features/F_20261208_1630_session-tag.md)。

## 1. 范围与公共接口

| 操作 | Ops | Event 输入 | Event 成功输出 / Ops 返回 |
| --- | --- | --- | --- |
| 读当前会话标签 | `await ops.session.tags()` | `session.tags`，`{}` | `{"value":list[str]}` / list[str] |
| 加一项 | `await ops.session.tag(tag, action="add")` | `session.tag`，`{"tag":str,"action":"add"}` | `{"value":{"tags":list[str],"changed":bool}}` / 内层对象 |
| 删一项 | `await ops.session.tag(tag, action="remove")` | `session.tag`，`{"tag":str,"action":"remove"}` | 同上 |
| 原子重命名 | `await ops.session.tag(tag, action="rename", new_tag="新名")` | `session.tag`，`{"tag":str,"action":"rename","new_tag":str}` | 同上；保留旧项位置 |

Event 输出也允许互斥 `{"deny":str}`；原因去首尾空白后 1～512 字符，Ops 抛 SessionTagDenied，code=DENIED。写 deny 只在 CORE 提交前阻止修改；提交后以真实回执为准。

没有列表查询、按标签筛选、前端改造、新客户端 RPC、任意目标会话参数或 Core 改动。

## 2. 数据和身份

- S-TAG-01：数据归会话所有，保存在当前租户内现有 metadata.json 的 tags 字段；不是插件内存或 SessionContext 标签快照。旧会话缺字段为 []，读取不写回。
- S-TAG-02：名称使用 NFC、去首尾空白、区分大小写；规范化后 1～64 个 Unicode 字符；拒绝 Unicode Cc/Cf/Cs 字符；集合最多 32 项、无重复，保留顺序，新项置末尾。
- S-TAG-03：目标来自有效 Ops 的 SessionContext；公开输入不能传 session_id、路径、用户或包身份。宿主租户根目录约束实际路径。
- S-TAG-04：上下文与 metadata 的 channel_id、user_id 必须分别相等；仅双方都未提供的维度可兼容，不能从目标数据补造调用者。会话不存在、metadata 缺失、归属错误和损坏不得伪装成空集合。
- S-TAG-05：标签是共享分类信息，不授予角色、权限或凭据能力。查询结果是独立副本；USER 可加工合法视图，不改变持久化。

## 3. 写入和生命周期不变量

- S-TAG-06：同一调用固定 action，add/remove 的 USER 可改合法 tag；rename 的旧 tag 固定，只能改 new_tag、显式拒绝或继续；所有 action 均不能偷换。无效 Handler 改写沿用 Core 故障隔离。
- S-TAG-07：写事件仅由有效 Ops 建立任务私有调用帧。CORE 核对任务、上下文、固定 action、合法输入及预检的 lifecycle generation，再提交。
- S-TAG-08：读改写按项目→会话→原元数据文件锁顺序进行，锁内重新读取身份、项目关联和最新集合。遵守现有 guard/write_guard，拒绝旧代次写入；不创建孤立会话。
- S-TAG-09：add 已存在 / remove 不存在幂等，changed=false；真正修改时 changed=true；rename 的缺源/冲突不是幂等成功，见 S-TAG-14。不更新消息计数、轮次和最后消息时间。
- S-TAG-10：专属写入选项 owns_tags 仅由标签服务使用，写入字段和 merge_fields 必须都仅含 tags。在原文件锁内，以最终重读的完整对象为准，只替换 tags；所有非标签字段的值及字段是否存在均保留，不触发项目目录、会话类型、NPC 标记等修复或推断。最终写入器重读失败、文件缺失或未读到非空对象时，拒绝以部分 tags 字典覆盖或创建元数据，Ops 报 TAG_WRITE_FAILED。复用原子替换及重试机制；原同步写、队列写、fallback 及 pending 视图不得把旧 tags 覆盖到磁盘；缓存失效保留其他待写字段和 rebind 代次。
- S-TAG-11：同一帧只接受一次真实 CORE 提交；成功结果来自私有回执。未经过 CORE 的成功为 UNCOMMITTED_RESULT；post-next 伪造结果、拒绝或普通异常不能撤销已提交事实。
- S-TAG-12：CORE 前取消不写；接受后线程写入必须收敛，包括多次取消，然后传播原 CancelledError。即使排空期间写入失败，也只在内部记录失败，不能把取消改成存储错误或成功结果。未取消的写入失败继续报告原错误；取消不是回滚保证。
- S-TAG-13：同会话递归查询/写入拒绝；逃逸、手工伪造或子任务借用 Ops 不能发起合法写。原生请求身份只来自匹配有效的 request envelope，不读取用户 params。

- S-TAG-14：rename 必须同时传旧 tag 和 new_tag；add/remove 不允许非 None 的 new_tag。锁内确认旧名存在、新名无冲突，原位置替换后一次发布；满 32 项可重命名。同一规范名 no-op；缺源报 TAG_NOT_FOUND，已占用新名报 TAG_ALREADY_EXISTS，不覆盖或合并。

## 4. 错误和观测

SessionTagError 携带稳定 code。错误码包括 INVALID_TAG、INVALID_TAG_ACTION、INVALID_TAG_INPUT、TAG_LIMIT_EXCEEDED、TAG_NOT_FOUND、TAG_ALREADY_EXISTS、UNBOUND_INVOCATION、TAG_SERVICE_UNAVAILABLE、TAG_SESSION_NOT_FOUND、TAG_ACCESS_DENIED、TAG_BINDING_MISMATCH、TAG_LIFECYCLE_BLOCKED、TAG_DATA_INVALID、TAG_READ_FAILED、TAG_WRITE_FAILED、TAG_REENTRANT、INVALID_TAG_RESULT、UNCOMMITTED_RESULT、DENIED。底层路径、metadata 原文和堆栈不作为公开错误内容。

字段级解释、填写者、示例 JSON、各层完整调用链和失败边界在两份实施记录维护。行为测试位于 [test_session_tags.py](../../../../../tests/unit_tests/extensions_v2/test_session_tags.py)；重命名专项位于 [test_session_tag_rename.py](../../../../../tests/unit_tests/extensions_v2/test_session_tag_rename.py)；写入故障、取消与遥测采集边界位于 [test_session_tag_review_regressions.py](../../../../../tests/unit_tests/extensions_v2/test_session_tag_review_regressions.py)；版本化安装示例位于 [session_tags](../../../../../examples/extensions_v2/session_tags/README.md)。测试结果不替代远端 CI 或产品浏览器验收。
