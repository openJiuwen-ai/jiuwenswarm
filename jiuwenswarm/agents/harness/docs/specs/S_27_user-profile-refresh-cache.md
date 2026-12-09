# 用户画像按需刷新与空结果缓存

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_27 / user-profile-refresh-cache |
| 关联模块 | `common/rails/office_ace_user_profile/` |
| 最近一次修订日期 | 2026-12-09 |
| 关联 feature | [F_04](../features/F_04_harness-turn-overhead.md)（限时等待）；缺陷记录见 [B_18](../bugfix/B_18_user-profile-repeated-fetch.md) |

## 范围 / 边界

只约束 jiuwenswarm 产品画像 rail 的读取、刷新频率和降级。
PC、云端共用策略，保留各自接口与鉴权。不改 agent-core 循环、记忆搜索、
对话上报、relay 同步、现有缓存路径、画像段格式及优先级。

## 不变量

- N1：刷新在后台任务中执行，`timeout_seconds` 约束一次刷新。有过期缓存时直接用旧内容，不等网络；
  没有缓存时，同一次拉取的所有等待者共用一个 1 秒截止时间（`_COLD_WAIT_SECONDS`），等不到本次不注入，
  拉取完成后由后续模型调用使用。超过等待上限且未成功后，恢复前的重试只在后台进行，不再让模型调用等待。
- N2：空文件是有效缓存；新鲜时不发 HTTP 请求。不把空串翻译为不存在。
- N3：合法的 200 空正文及 404 是已完成检查，下一次按配置的同步周期检查；
  默认 10 分钟，下限 1 分钟。文件新鲜度与正常检查冷却共用该下限，检查结束后开始计算冷却周期。
- N4：网络失败、超时、400/401/403/429/5xx、非法响应及超大正文均不覆盖旧文件，
  跨轮冷却 30 秒。冷却不是永久禁用，到期后的下一次模型调用可以重试。
- N5：同一事件循环、请求 URL、用户、空间、缓存路径、凭据摘要的在途刷新合并，
  不同身份/凭据不共享负缓存或失败冷却。只共享相应身份的刷新状态，不启动周期任务。
- N6：空响应及 404 保留原有过期画像降级行为，不借本次性能修复改变清空语义。
  缺少 `content` 或类型错误不能被当作正常空画像缓存十分钟。
- N7：每轮仍读取文件。其他合法同步方写入新鲜文件后立即使用，不受失败冷却阻挡。
- N8：正常正文仍原子写盘，仍按 `max_chars` 截断后注入，仍提供中英文画像段。

## 接口契约

- `UserProfileFetcher.read_cache() -> str | None`：空串表示空文件；None 表示不存在/读失败。
- `fetch_once() -> str | None`：保留既有单次拉取入口；空响应及错误仍返回 None。
  此入口不修改共享冷却分类；即使与按需刷新并发调用，也不污染另一请求的冷却结果。
- `_fetch_outcome() -> _FetchOutcome`：内部检查返回不可变的局部结果，
  `kind` 区分 `ok`、`empty`、`not_found`、`error`，正文放在 `content` 中。
- `fetch_if_needed() -> str | None`：rail 使用的按需刷新入口，负责合并拉取、有效期、失败冷却和冷缓存限时等待（N1）。
  成功正文可在磁盘写失败或读不到时短期内存复用；拉取后文件被其他同步方改过，则以文件为准。
- `OfficeAceUserProfileRail.before_model_call`：保留外层总等待超时与旧缓存降级，
  包括等待其他同身份刷新时的超时。取消等待者不取消在途拉取。

## 数据结构

- 文件缓存：原有 `user-profile.md` 正文和 mtime，不引入边车文件，不触碰其他团队文件格式。
- `_ProfileRefreshState`：在途拉取 `task`、等待截止 `wait_until`、`slow`（上次超过等待上限且未成功）、
  单调时钟 `next_fetch_at`、上次成功正文 `content`、
  拉取结束时的文件时间 `cache_mtime_ns`。
- 模块级弱引用索引按 N5 查找状态，活跃 fetcher 持有强引用；最后一个 fetcher
  释放后状态可回收。进程重启或所有相关 fetcher 释放后，空结果冷却不持久化。
- 凭据只取 SHA-256 摘要用于索引，不记录明文。配置凭据或其他索引维度变化后重新选状态。
- 缓存路径在 fetcher 初始化时以字符串方式绝对化并规范大小写；不在模型调用链中执行 `resolve()`。
- 磁盘新鲜度仍按文件 mtime 和配置周期判断；跨轮冷却按单调时钟判断。
  两者通过 `_interval_seconds()` 共用 `max(1, int(fetch_interval_minutes)) * 60`。

## 执行路径全景

1. P1：`OfficeAceUserProfileRail.before_model_call` 读取新鲜缓存，直接按原逻辑注入或移除空段。
2. P2：缓存缺失/过期，调用 `UserProfileFetcher.fetch_if_needed`，按身份取共享状态并重读文件；
   其他 Agent 或同步方已写入新鲜文件时直接返回。
3. P3：没有在途拉取且冷却未到期，返回现有文件或同身份上次成功正文（取舍见接口契约），不发 HTTP 请求。
4. P4：允许刷新时启动 `_refresh` 任务（已有在途任务则复用）；有旧内容立即返回，没有则等到 `wait_until`。
5. P5：`_refresh` 通过 `_fetch_outcome` 使用原 PC/cloud 接口；按当前请求的局部结果设置正常周期或失败冷却。
6. P6：正常正文原子写入并注入；空结果/失败保留旧画像，无旧画像则不注入。
7. P7：刷新超时或被取消时，`_refresh` 的 finally 设置失败冷却；rail 保留超时降级。

## 异常分支与退出路径

| 分支 | 再检查时机 | 正文处理 |
|---|---|---|
| 新鲜正文/空文件 | 文件过期后 | 使用正文或不注入 |
| 200 合法空正文 / 404 | 默认十分钟后 | 保留旧文件；无旧文件则不注入 |
| HTTP 异常状态 / 格式错误 / 超限 | 30 秒后 | 保留旧文件 |
| 网络异常 | 原有最多三次尝试，结束后冷却 30 秒 | 保留旧文件 |
| 拉取超时 | 超时后冷却 30 秒 | 使用旧文件；无旧文件则不注入 |
| 冷缓存 1 秒内未返回 | 拉取继续，不重复发起 | 本次不注入，完成后的调用使用 |
| 等待者取消/超时 | 不影响在途拉取 | 不取消在途拉取 |
| 正常正文但写盘失败 | 正常周期后 | 当轮注入，活跃状态内复用正文 |

HTTP 5xx 仍直接降级，不在本次改动中新增请求内重试。
空响应不会推进旧文件 mtime，避免把旧正文伪装成刚同步成功的正文。

## 边界 case 清单

| 场景 | 期望 | 测试 |
|---|---|---|
| PC/cloud 冷启动有画像 | 首个模型前获得画像，后续五轮仅请求一次 | `test_cold_profile_is_available_to_first_model_and_fresh_cache_skips_network` |
| 新鲜空文件 | 零请求 | `test_fresh_empty_file_is_valid_cache` |
| 空结果与旧正文 | 默认周期内一次，不覆盖旧正文或推进 mtime | `test_no_profile_uses_normal_interval_and_preserves_old_content` |
| 无文件且空结果 | 连续十轮一次，到期可获取新画像 | `test_empty_cold_profile_is_checked_once_then_new_profile_can_appear` |
| HTTP/格式/超限错误 | 30 秒内一次，到期可恢复 | `test_errors_use_short_cooldown_and_recover` |
| 超时 | 不反复等待，旧画像仍注入 | `test_timeout_preserves_stale_profile_and_does_not_repeat_next_round` |
| 云端一直无响应 | 只等一次 1 秒，之后后台重试；恢复后可用 | `test_unresponsive_cloud_costs_one_bounded_wait_and_recovers` |
| 云端慢于 1 秒 | 首次不注入，后续调用注入 | `test_slow_profile_is_used_by_a_later_call` |
| 六个并发 rail | 同身份一个在途请求 | `test_concurrent_rails_share_one_cold_empty_request` |
| 身份/凭据变更 | 不沿用原负缓存 | `test_identity_and_credential_changes_do_not_reuse_negative_cache` |
| 冷却中同步写文件 | 使用新文件 | `test_new_local_profile_is_used_during_error_cooldown` |
| 拉取后同步方更新过文件，随后过期 | 刷新期间用文件内容，不用更早的内存正文 | `test_expired_local_update_wins_over_older_memory_content` |
| 写盘失败且磁盘留有更旧内容 | 使用内存中的新正文 | `test_failed_write_does_not_fall_back_to_older_file` |
| 取消等待者 | 不取消所有者请求 | `test_cancelled_waiter_does_not_cancel_shared_fetch` |
| 网络失败 | 保留请求内三次预算，跨轮不重复 | `test_network_failure_cooldown_keeps_existing_retry_budget` |
| 同步周期为负数/0/1 | 文件新鲜度与空结果检查均采用一分钟下限 | `test_interval_floor_is_shared_by_file_freshness_and_empty_result_cooldown` |
| text/plain 空/非空、JSON 数组 | 正常正文/空结果按周期检查，非法结构短暂冷却 | `test_response_formats_have_correct_refresh_interval` |
| 写盘/读盘 OSError | 当轮可降级或注入，后续复用检查结果，不重复请求 | `test_failed_atomic_write_still_injects_and_reuses_profile_in_memory`、`test_read_cache_oserror_falls_back_without_repeated_requests` |
| 公开单次检查与按需刷新并发 | 两次检查的分类互不污染 | `test_direct_fetch_cannot_change_another_requests_failure_cooldown` |
| 刷新键热路径 | 不解析文件系统路径 | `test_refresh_key_does_not_resolve_filesystem_paths_each_round` |
| 公开单次检查返回值 | 正文返回 str，404/错误返回 None | `test_fetch_once_preserves_public_return_contract` |

测试文件：`tests/unit_tests/agents/harness/common/test_office_ace_user_profile_refresh.py`。

## 修改检查单

- 改结果分类：核对正常空、缺失字段、404、鉴权错误及旧正文降级，不把鉴权失败当永久无画像。
- 改身份或配置：核对索引维度、凭据刷新、不同事件循环和文件目录；现有磁盘缓存隔离不由内存索引替代。
- 改等待/取消：核对等待者共用截止时间、取消等待不取消拉取及下一轮冷却。
- 改文件格式/路径：核对同步方；本规约不授权修改 relay-claw。
- 改画像注入：核对 PC/cloud、普通 Agent 及专家团成员现有装配，保留大小限制和中英文段。

## 与其它 spec 的关系

本规约管理画像概览同步，不改变 [[S_07]] 的模型失败重试。
专家团装配沿用 [B_11](../bugfix/B_11_team-office-ace-user-profile-rail.md)，
不修改装配名单，不涉及 ExternalMemoryRail 的相关记忆搜索和对话上报。
