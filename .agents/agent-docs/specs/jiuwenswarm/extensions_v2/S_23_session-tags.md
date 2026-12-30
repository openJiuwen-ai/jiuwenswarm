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

修订日期为 2026-12-29。实施记录见[查询](../../../feature-impl/F_20261208_1630_session-tags.md)、[写入与重命名](../../../feature-impl/F_20261208_1630_session-tag.md)和[创建暂存](../../../feature-impl/F_20261224_1026_session-create.md)。

## 1. 范围与公共接口

| 操作 | Ops | Event 输入 | Event 成功输出 / Ops 返回 |
| --- | --- | --- | --- |
| 读当前会话标签 | `await ops.session.tags()` | `session.tags`，`{}` | `{"value":list[str]}` / list[str] |
| 加一项 | `await ops.session.tag(tag, action="add")` | `session.tag`，`{"tag":str,"action":"add"}` | `{"value":{"tags":list[str],"changed":bool}}` / 内层对象 |
| 删一项 | `await ops.session.tag(tag, action="remove")` | `session.tag`，`{"tag":str,"action":"remove"}` | 同上 |
| 原子重命名 | `await ops.session.tag(tag, action="rename", new_tag="新名")` | `session.tag`，`{"tag":str,"action":"rename","new_tag":str}` | 同上；保留旧项位置 |

Event 输出也允许互斥 `{"deny":str}`；原因去首尾空白后 1～512 字符，Ops 抛 SessionTagDenied，code=DENIED。Ops 消费事件链最终返回值；USER 在 next 前拒绝可阻止默认写入，提交后的拒绝不撤销已经发生的写入。

标签 Ops 仅面向当前会话。`session.list`、`project.get_sessions`、`project.pinned_sessions`、`project.get_cron_sessions` 和 `session.archived.list` 在每条会话上返回持久化的 `tags` 副本。字段缺失或标签数组不符合 S-TAG-02 时，列表仅对该会话返回 `tags: []`，不修改存储。此兜底不改变标签 Ops 对损坏数据的报错行为。列表读取不触发 `session.tags` 事件，也不支持按标签筛选。

## 2. 数据和身份

- S-TAG-01：标签归会话所有，保存在当前租户的 `metadata.json` 顶层 `tags`。旧会话缺字段时读取返回 `[]`，不写回。首次保存前的行为见 S-TAG-15。
- S-TAG-02：名称使用 NFC、去首尾空白、区分大小写；规范化后 1～64 个 Unicode 字符；拒绝 Unicode Cc/Cf/Cs 字符；集合最多 32 项、无重复，保留顺序，新项置末尾。
- S-TAG-03：目标来自有效 Ops 的 SessionContext；公开输入不能传 session_id、路径、用户或包身份。宿主租户根目录约束实际路径。
- S-TAG-04：默认 CORE 调用存储服务时，上下文与 metadata 的 channel_id、user_id 必须分别相等；仅双方都未提供的维度可兼容，不能从目标数据补造调用者。会话不存在、metadata 缺失、归属错误和损坏不得伪装成空集合。USER 短路时由其自行提供结果，不额外提前查询存储。
- S-TAG-05：标签是共享分类信息，不授予角色、权限或凭据能力。查询结果是独立副本；USER 可加工合法视图，不改变持久化。

## 3. 写入和生命周期不变量

- S-TAG-06：USER 可改写合法 tag/action/new_tag、显式拒绝、直接返回结果或继续。action 改变时须满足对应字段组合。链内不重新匹配 Handler。Core 校验转发输入并隔离失败的 Handler，校验本身不替换原文。默认 CORE 在修改创建期暂存或已有会话标签前，均按 S-TAG-02 规范化改写后的名称和改名目标。
- S-TAG-07：Ops 继承原 SessionContext 并触发事件。默认 CORE 根据当前创建上下文选择暂存集合或已有存档。受信宿主也可直接 trigger 带合法输入及绑定上下文的事件。
- S-TAG-08：已有会话读改写按项目→会话→原元数据文件锁顺序进行，锁内重新读取身份、项目关联和最新集合。遵守存储服务现有 guard/write_guard，不创建孤立会话；Ops 不额外捕获事件执行前的 lifecycle generation。
- S-TAG-09：add 已存在 / remove 不存在幂等，changed=false；真正修改时 changed=true；rename 的缺源/冲突不是幂等成功，见 S-TAG-14。不更新消息计数、轮次和最后消息时间。
- S-TAG-10：专属写入选项 owns_tags 仅由标签服务使用，写入字段和 merge_fields 必须都仅含 tags。在原文件锁内，以最终重读的完整对象为准，只替换 tags；所有非标签字段的值及字段是否存在均保留，不触发项目目录、会话类型、NPC 标记等修复或推断。最终写入器重读失败、文件缺失或未读到非空对象时，拒绝以部分 tags 字典覆盖或创建元数据，Ops 报 TAG_WRITE_FAILED。复用原子替换及重试机制；原同步写、队列写、fallback 及 pending 视图不得把旧 tags 覆盖到磁盘；缓存失效保留其他待写字段和 rebind 代次。
- S-TAG-11：Ops 校验并解封整条事件链的最终结果。USER 可接管处理或调整返回值；继续到默认 CORE 才执行平台存储操作。重复 next 遵循 Core 普通执行语义，不缓存首次回执或失败；事件返回值不构成写入凭证，提交后改变输出不回滚存储。
- S-TAG-12：CORE 前取消不写。已有会话的 CORE 使用普通 asyncio.to_thread 调用存储服务，取消按既有异步调用语义传播，不增加 shield 或排空等待。已经开始的工作线程可能继续完成原子写入，需重新查询确认；未取消时存储错误正常传播。
- S-TAG-13：嵌套查询/写入沿用 Core 活动 Handler 排除规则，不增加标签专属重入限制。Ops 调用有效性复用现有 Runtime；原生请求身份来自有效 request envelope，不读取用户 params。

- S-TAG-14：rename 必须同时传旧 tag 和 new_tag；add/remove 不允许非 None 的 new_tag。在当前集合中确认旧名存在、新名无冲突后原位置替换，满 32 项可重命名。同一规范名 no-op；缺源报 TAG_NOT_FOUND，已占用新名报 TAG_ALREADY_EXISTS，不覆盖或合并。
- S-TAG-15：在 [`session.create`](S_28_session-create.md) 事件链中，默认 CORE 只为本次创建绑定的会话 ID、渠道和用户读写暂存标签。初始集合为空，同一创建链的 Handler 共享最新集合，`changed` 表示本次操作是否改变暂存集合。查询返回独立副本。整条创建链放行时随首次保存写入非空集合，拒绝、异常中止或取消创建时丢弃。其他调用仍按 S-TAG-04 校验存档。

## 4. 错误和观测

SessionTagError 携带稳定 code。错误码包括 INVALID_TAG、INVALID_TAG_ACTION、INVALID_TAG_INPUT、TAG_LIMIT_EXCEEDED、TAG_NOT_FOUND、TAG_ALREADY_EXISTS、UNBOUND_INVOCATION、TAG_SERVICE_UNAVAILABLE、TAG_SESSION_NOT_FOUND、TAG_ACCESS_DENIED、TAG_BINDING_MISMATCH、TAG_LIFECYCLE_BLOCKED、TAG_DATA_INVALID、TAG_READ_FAILED、TAG_WRITE_FAILED、INVALID_TAG_RESULT、DENIED。底层路径、metadata 原文和堆栈不作为公开错误内容。

字段级解释、填写者、示例 JSON、各层完整调用链和失败边界在两份实施记录维护。基本行为测试位于 [test_session_tags.py](../../../../../tests/unit_tests/extensions_v2/test_session_tags.py)；重命名策略与缺源错误位于 [test_session_tag_rename.py](../../../../../tests/unit_tests/extensions_v2/test_session_tag_rename.py)；非标签元数据保留、状态查询共存及已有用量身份测试位于 [test_session_tag_review_regressions.py](../../../../../tests/unit_tests/extensions_v2/test_session_tag_review_regressions.py)；版本化安装示例位于 [session_tags](../../../../../examples/extensions_v2/session_tags/README.md)。测试结果不替代远端 CI 或产品浏览器验收。
