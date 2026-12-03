---
id: B_20261130_2109_worker-failure-history
title: Worker 异常退出后保留会话错误提示与侧栏标记
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/agents/harness/common
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/server/front
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/supervisor/failure_history_io.py
  - jiuwenswarm/agents/harness/common/session_ops_service.py
  - docs/zh/runtime-worker-lifecycle.md
  - docs/en/runtime-worker-lifecycle.md
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/front/router.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/server/runtime/session/session_info.py
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/sidebarModel.ts
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/types/index.ts
  - tests/unit_tests/agentserver/test_worker_failure_history.py
  - tests/unit_tests/agentserver/test_worker_failure_fork_history.py
  - tests/unit_tests/server/jiuwenmate/test_session_scheduler.py
  - tests/unit_tests/agentserver/test_supervisor_forwarding.py
  - jiuwenswarm/channels/web/frontend/tests/historyRestorePagination.test.mjs
designs: []
design_note: 按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。
---

# Worker 异常退出后保留会话错误提示与侧栏标记

## 现象与当前契约

[Issue #6794](https://gitcode.com/openJiuwen/jiuwenswarm/issues/6794) 报告：手动终止 Worker 后，失败提示在切换会话后消失，侧栏红色感叹号在刷新后消失。工单要求两者保留。基线 develop 为 `4908055ae8e5d2548e3141c53ae20f560c8fb620`，0.2.10 为 `902da6a0374d455fac30545a7585e80f2f95cc3a`。

既有[历史错误标记修复](../../channels/web/frontend/B_20261127_1515_restore-chat-error-indicator.md) 能从已保存的 `chat.error` 恢复当前轮次错误，但没有解决本工单中 Supervisor 自己产生的故障记录缺口。该既有机制及其历史证据继续有效。

## 根因与修复决策

Supervisor 将未完成请求结算为 `WORKER_CLOSED` 或 `WORKER_UNSTABLE` 后，原先只发送实时失败响应。Worker 已退出，无法替 Front 保存这条错误。切换会话重新加载历史时没有对应消息，刷新后新的内存运行态也没有错误。

Front 在请求所属租户中异步执行磁盘工作，以跨进程 session 生命周期锁提交 `chat.error`。不在 Front 等待 Runtime 的历史队列，也不在扫描或追加时持有跨会话的全局文件锁。JSONL 扫描限制单条记录大小，追加中途失败时回滚到原文件长度。按 request ID 去重，已保存完成边界或主错误时不追加；中间 `chat.final` 不等于整轮完成。缺失、删除或隔离的会话不被迟到错误重建。主动关闭 Front、只订阅输出及非 chat.send 请求不保存为 Worker 崩溃。

故障来源以 IPC 终态区分：Worker 返回的 `request_done` 拒绝或业务错误沿用实时响应，不合成为 Worker 崩溃记录；只有 Front 观察到的 Worker 关闭、不稳定或在途恢复失败才进入故障持久化。不能依赖兜底的 `WORKER_CLOSED` 响应码或匹配错误文本来判断 Worker 是否退出。

会话 metadata 的可选 `last_turn_error` 包含 `request_id`、`error`、`code`、Unix 秒 `timestamp`。更新只合并该字段，并保留时间更新的故障摘要。`to_session_info` 将其投影到列表；侧栏在没有实时错误及较新轮次时使用该摘要，因此无需先打开会话。Web 使用持久记录的稳定消息 ID，历史仍复用现有还原器。新用户消息或已有较新回复清除当前标记，旧故障文本保留。未选择仅保存 localStorage，因为它不能成为会话历史或其他客户端的事实来源。

`last_turn_error` 的写入权属于显式字段投影；普通 Worker metadata 快照始终保留磁盘当前值，防止旧快照擦除新错误或复活已显式清除的错误。错误投影在已持有的 project → session 围栏内直接复用 metadata 写入和缓存刷新，不再次按变化后的 project 绑定申请项目锁。

实时错误通知与磁盘保存并行，慢磁盘不会延迟页面收到错误。Front 在通知前登记所属租户、session 的待提交任务；紧接着的历史或会话列表读取等待相关提交，取消读取不取消写入，其他 session 的历史和其他租户的列表不等待它。保存最多等待 5 秒；保存异常或超时不影响实时失败响应，超时后的磁盘线程可能继续完成写入。持久化不可用时无法承诺刷新恢复。替代 Worker 就绪与原请求成功是独立事实，原请求不自动重放。

## 回归证据与适用范围

Windows、CPython 3.11.15；两个候选各自使用 `uv sync --frozen --group test` 创建隔离环境，依赖按各自锁文件安装。未修改 Core、Gateway 或锁文件。

- 新增 20 项后端用例：跨新 Supervisor 恢复、离线客户端、去重、租户绑定及非事件循环写盘、主动关闭、存储失败、完成边界与中间 final、主错误、JSONL/旧 JSON、缺失/隔离会话和故障摘要时间顺序。
- develop 相关回归 133 passed。0.2.10 相关回归 121 passed、1 failed；失败为 `test_watchdog_still_closes_a_silent_worker` 的测试连接缺少 `probe_heartbeat`，未修改的 release 基线以相同错误失败。本次未修复该既有用例问题。
- 每个前端 37 passed，分别为 `test:sidebar-model` 的 13 项与历史恢复、错误展示的 24 项；两分支 `npm run build` 通过。初次检视前误执行一次只读 Ruff，未修改文件，发现仓库禁止静态检查后停止。
- 两分支分别运行 resident 和 front_loopback，共四组真实 Worker 故障注入。确认 PID、创建身份、命令行、父子关系后终止本次实验 Worker；原请求失败、不重放，替代 Worker 就绪，历史及摘要保留，同一 session 后续请求成功，所有实验 Worker 实际退出。业务使用确定性 Runtime 替身；生产 Worker main、IPC、dispatcher、journal 与持久化路径保留。
- 两分支用 Chromium 挂载现有 ConversationSidebar、MessageList，输入为上述实际落盘数据：未打开会话的标记、切换、刷新、下一轮清除及历史保留均通过，页面无异常。该受控组件页面不是原始每日 WHL 或完整产品/真实模型复现。

复现命令：`python -m pytest tests/unit_tests/agentserver/test_worker_failure_history.py --no-cov`；前端执行 `npm run test:sidebar-model` 和 `node --test tests/historyRestorePagination.test.mjs tests/chatError.test.mjs`。本次完整日志、JUnit、进程结果及浏览器截图位于本地 `D:\work_space\issue6794-fix-20261130\evidence\`，不作为产品运行日志提交。

## 资料同步与遗留

### 2026-12-01 冲突、UT 与 CodeCheck 修订

用户提供的 CI 日志对应 develop PR !11358 的 `a8f9f3e6b`：14208 passed、49 skipped，唯一失败为 `test_replacement_worker_reclaims_and_executes_persisted_session[live-owner]`。旧实现把活着的 Worker 返回的会话所有权拒绝误认为 Worker 退出，向仍在使用的会话追加错误，污染原所有者后续请求读到的历史。旧提交在 Windows 隔离 worktree 原样复现同一失败；修订保留原用例断言，通过 IPC 终态来源排除这类拒绝。

develop 合并目标分支时保留 `record_session_turn_error` 与新增会话模式切换实现。两个 PR 同步修复截图中的类间空行、120 字符行宽和过多布尔条件，并修复检视中确认的实时通知等待磁盘、跨会话全局锁及半写错误回滚问题。新增行为回归使故障持久化用例达到每分支 30 项，均通过；其中覆盖真实 dispatch 入口的 Worker 拒绝/Front 故障对照、慢写期间即时通知与普通/流式刷新、租户及 session 隔离、查询取消、并行写入和部分写入失败后的历史完整性。

本轮证据保存在 `D:\work_space\issue6794-revision-20261201\evidence`。Windows develop 新基线在导入时要求符号链接权限，本轮仅在独立测试环境中跳过与本修复无关的目录迁移；不改变系统权限，不将该方式视为目录迁移验收。Linux 完整 UT 和远端 CodeCheck 以新提交的 CI 结果为准。

最终合并基线为 develop `9d80dc50e66f392cc69f5be21006ff2e4cf99213`、0.2.10 `7bfe782a31daffc9f80d0d2c7bb22e38be5c059f`。原所有权回归的三个 Windows 场景在两分支均通过，Linux zombie 场景各跳过一项。develop 的 22 个相关测试文件为 760 passed、1 skipped，最新目标额外 33 passed；release 的 20 个相关文件为 545 passed、1 skipped、1 failed，失败仍为既有 watchdog 测试替身缺少 `probe_heartbeat`。本轮将 develop 已有的六行替身修正同步到 release，保留“静默 Worker 被关闭”的断言，该文件全部 15 项与最新目标的 33 项共 48 passed。

两分支重新完成 resident / front_loopback 共四组真实 Worker 终止、替换、同 session 下一轮及实验进程退出验证，并用本轮真实落盘数据完成 Chromium 的未打开标记、切换、刷新和下一轮验证，页面无异常。前端每分支的 37 项原相关用例通过，develop 另有最新目标的 25 项 viewport 回归通过；两分支产品构建通过。直接调用 viewport 的 Node 文件曾因未生成编译缓存出现模块缺失，使用仓库 `test:virtual-timeline` 脚本后 25 项全部通过。

扩大 Windows AgentServer 扫测未作为全绿证据：release 一次运行在 1608 passed 后遇到 8 项失败并停止；7 项 A4P 在候选与原目标上独立重跑均通过，剩余 POSIX 路径假设在原目标也失败。原目标整目录扫测也出现 10 failed、3556 passed、8 skipped，包含权限链与心跳时序问题，不能用单例重跑掩盖整目录的顺序/平台限制。本轮以明确覆盖的相关回归、原失败用例、真实进程/浏览器证据及新提交的 Linux CI 分别验收。

最终补查新增两项会影响原故障提示的回归：Worker 旧快照覆盖 Front 摘要，以及 project 重绑后投影在 session 锁内再次申请另一个 project 锁。补查用例在修订前均失败；修复后故障持久化共 32 项通过，连同 metadata 写入选项、跨进程更新和真实进程文件锁回归，develop 为 243 passed、release 为 218 passed。metadata 修订后，两分支的两种 IPC 模式共四组真实 Worker 故障实验再次通过。

### 代码审查增补

对两个 PR 相对已合入目标的九个生产文件逐项追踪：Worker 终态及断线重放、Supervisor 故障/主动关闭/取消、租户和会话读取屏障、生命周期围栏、历史与 metadata 投影、会话列表及前端历史恢复。断线重放仍通过 Worker `_done` 返回 `request_done`，没有丢失用于区分业务拒绝的来源标记；前端会话规范化保留可选摘要，下一轮清除当前标记并保留历史。审查另外确认并修复三项 P2：

- 故障追加缺少既有配额门禁，企业工作区满额时仍会写入。复用 `_precheck_workspace_quota_for_history_append`，在扫描/转换/追加前拒绝写入，实时错误仍发送。JSONL、旧 JSON 和实时通知三项反例在修复前均失败。
- 旧 JSON 去重通过 `_read_history` 整份反序列化，内存随历史大小增长。改用已有有界 `iter_history_rows`，只物化目标请求的错误，其他大字段跳过。相同 16 MiB 样本、排除一次性导入后，tracemalloc 额外分配峰值从 33578364 字节降至 250558 字节；新增小于 8 MiB 的上限回归，并覆盖尚无历史文件的首次写入。
- 故障去重比较原始 request ID，但历史准备层已规范化首尾空白，导致已完成请求被误报、同一故障重复追加。准备记录前先规范化 ID，实时消息 ID 使用相同身份，空白 ID 不保存；两种格式的完成边界与重复写入四个反例修复前均失败。

故障持久化现有 45 项回归；与原配额用例共 56 项在两分支均通过。审查后的扩大回归为 develop 26 个测试文件 867 passed、2 skipped；release 24 个文件 653 passed、2 skipped，无失败或错误。反例与修复后记录为本轮 evidence 下的 `review-quota-before.xml`、`review-memory-before.xml`、`review-identity-before.xml`、`review-proofs-after.xml` 及两分支 `*-review-frozen.xml`。

审查修订后，两分支 resident / front_loopback 共四组真实 Worker 故障实验再次通过，JSONL 与旧 JSON 各覆盖两组，所有跟踪的实验进程已退出。旧 JSON 通过现有 `history.get` 的 `page_idx=1` 分页读取；初次探针误用仅支持 JSONL 的游标接口，被既有契约拒绝，调整实验读取方式后通过，未为此修改产品接口。develop 探针另一次从其他 worktree 启动导致 source identity helper 失败，改从候选工作目录启动后通过；失败日志保留，不作为产品故障计数。审查结论限定于所检查的代码和已验证场景，不以 CI 标签替代代码检视。

中英文 `docs/*/runtime-worker-lifecycle.md` 同步错误保留、清除、去重与存储失败边界。未增加独立 spec 或全仓规则；继续使用既有历史和生命周期事实源。相关源码、依赖或前端恢复契约变化时重验受影响路径。

11 月 30 日首次交付未验证原始 2026-11-17 WHL、Linux/macOS/HarmonyOS 真机、真实模型或远端 CI。PR 创建、CI 和合并状态分别查询，不以本地通过替代合并或原始环境验收。

### 2026-12-02 CI 分层 UT 与双分支同步

用户附件 `7f223128-09a9-4013-8416-8904298078de.zip` 中的任务 `j_U95xI615` 为 14558 passed、49 skipped、1 failed，唯一失败是 `test_root_regressions.py::test_no_new_layering_violations`。虽然报告环境标注 `GIT_COMMIT=dadc9f8349`，检出日志确认实际执行的是该 PR 与目标 develop `9730d14aad` 的合并提交 `b87cb370f2`；不能只运行原 PR head 就宣称复现了 CI 候选。

本轮先在原 PR head 运行该用例，两分支均通过；在独立 worktree 合并 CI 当时的目标后，原样用例复现同样失败：企业模型配置新增两条 common → enterprise 依赖，同时 message 模块的一条旧依赖已消除，分层燃尽清单未配套更新。目标分支随后已通过上游 `93779fbc7`（!11025）同步这三项清单变化。本次同步该正式上游修正，分层清单与目标分支保持一致。

本轮合并目标为 develop `ca15f566ec171925c1cc8ea9a25b2ac39bff7fe6`、0.2.10 `89f472c07208f13cd332095e4f79fffaf91de782`，均自动合并成功。相对各自目标的九个生产功能补丁与上一轮保持一致，两个 PR 仍分别为 16、17 个变更文件；依赖按新目标锁文件重新安装。

两分支分别执行包含原失败用例、模型资源用例及 Worker/历史/metadata 的扩大回归：develop 28 个测试文件 930 passed、2 skipped；0.2.10 26 个文件 713 passed、2 skipped，无失败或错误。原分层 UT 和各自 45 项故障持久化用例均通过，结果保存在本轮 evidence 的 `develop-acceptance.xml` 与 `release-acceptance.xml`。每分支前端相关 37 项与产品构建通过。新依赖下 resident / front_loopback 共四组真实 Worker 故障实验均通过，分别覆盖 JSONL 和旧 JSON：错误历史与摘要保留、替代 Worker 就绪、同 session 下一轮成功、所有跟踪的实验进程实际退出。业务仍使用确定性 Runtime；环境和浏览器证据的既有边界继续适用。


本轮证据位于 `D:\work_space\issue6794-ut-20261202\evidence`：原附件、原 head 的 `*-before.xml`、CI 合并候选反例 `ci-merge-before.xml`、新依赖同步日志、扩大回归及四组进程结果。两次本地差异检查均执行；相对新目标的 PR 差异没有空白问题，暂存合并相对旧 head 的检查指出上游已有 `app-market-implementation.md` 文件末尾空行，未将其作为本 PR 的无关修改。新提交的远端全量 CI 仍须按实际 head 另行确认。

### 2026-12-02 第二轮 UT：调度测试隔离与索引收口

附件 `c63aa412-6702-40c8-a880-5da2f7fa07f7.zip` 的 `j_j2LIPas4` 对 PR head `28a8792096` 与目标 `5e9ec13d1a` 的合并候选执行后，14584 passed、49 skipped，唯一失败变为 `test_dispatch_is_reported_running_before_start_execution_returns[True]`。上一轮分层用例已通过。本次超时发生在 `scheduler.drain()` 等待执行驱动准备钉钉工具的 `asyncio.to_thread(service.is_available, scope)`，调度器单测的 Host 意外发现了宿主真实的钉钉 provider。

修订仅在共用测试辅助类 Host 中，通过已有构造参数默认注入无绑定的 `DingTalkCliRuntimeService()`；显式传入测试运行时仍可覆盖该默认值。原调度状态断言、并发交错步骤与 2 秒 drain 上限保留，生产代码与钉钉默认装配不变。共享 Host 的其他调用方也纳入回归，钉钉工具、本地 provider 和生产装配通过各自既有用例验证。

受控反例让自动发现的钉钉 provider 在可用性检查中延迟 3 秒：两分支修订前均在相同调用链触发原 2 秒 TimeoutError；修订后两种参数场景均通过，自动发现和可用性检查调用均为零。该实验验证测试依赖泄漏及修复，不将 3 秒延迟当作 CI 实际环境耗时的测量。原附件无法区分 CI 当时的线程池排队与 provider 内部延迟。

最终六个相关文件回归为 develop 433 passed、3 skipped，release 430 passed、3 skipped；共享 Host 的调用方分别为 103、102 passed，合计 536、532 passed，无失败或错误。初次两分支同时扩大扫测各有一项 Windows 失败：develop 的钉钉缓存并发用例报路径越界，release 的真实 Worker 用例在 10 秒启动等待中超时。两个用例在候选和原提交上独立重跑均通过，随后按分支依次完成相关文件的整组重跑。保留初次失败、基线对照及最终结果，不将单例通过解释为已彻底消除这两项平台不稳定性。

本轮同时核实 release 检视项 `CR-11357-R3-01`：合并保留了旧索引中指向不存在的 `B_20261126_1055_file-size-unit-rounding.md` 条目。使用文档生成器后，相对各自已合入目标仅保留本工单条目与必要模块导航，移除 release 误恢复的无关条目；新增相对链接按实际仓库文件核对。既有上游索引问题不在本次清理范围。

证据位于 `D:\work_space\issue6794-ut-followup-20261202\evidence`，包括原日志、受控修前/修后 JUnit、相关回归与共享测试辅助类调用方回归。生产功能补丁保持上一轮内容；前端构建与真实 Worker 的既有证据仍限定为上一轮已验证版本，不将本次测试修订描述为新的完整产品验收。远端全量 UT 以新 head 的流水线结果为准。

### 2026-12-02 模型切换函数冲突与目标同步

本轮同步 develop `b04af27ac87d8f8c815bbef1c180e2aab519a9e8`、0.2.10 `2012559e3043cb668630a53e5d0f57a5ffcbe0e8`。develop 自动合并成功；release 的唯一内容冲突位于 `session_metadata.py`，本 PR 的 `record_session_turn_error` 与上游的 `switch_session_to_legacy_model` 插入同一位置。保留两个完整函数，错误摘要字段保护继续保留；逐个比对确认两函数体分别与原来源一致，九个生产功能补丁相对各自目标的非空白增删内容与上一轮一致。

本轮 develop 398 项定向回归通过。release 为 465 passed、2 skipped、2 failed；唯一失败文件 `test_debug_worker_shutdown_budget.py` 的两个参数场景在未修改目标 `2012559e30` 上也原样失败：Windows 虚拟环境启动器 PID 与 Worker HELLO PID 不同，后续临时目录清理报文件占用。未据此声称 release 全部 UT 通过。错误持久化的 45 项、模型切换、metadata 写入/跨进程更新、原分层和调度失败用例在两分支均通过；release 额外覆盖关闭预算、Worker 进程与追踪事件及在途恢复。

两分支前端各 37 项与产品构建通过。release 的 resident / JSONL、front_loopback / 旧 JSON 两组真实 Worker 故障实验通过：错误历史与摘要保留，替代 Worker 就绪，同 session 下一轮成功，四个跟踪的 Worker 身份均已退出。首次探针的确定性 Runtime 装配替身未接收上游新增 `trace_state` 参数，适配实验替身签名后用新隔离目录重跑通过；未为此修改产品接口。探针记录实际合入目标及三个核心源文件的 SHA-256，验证结果与待提交源码对应。

证据保存在 `D:\work_space\issue6794-conflicts-20261202\evidence`。文档生成后，相对本轮目标仅保留本工单生成索引与必要导航，继续避免恢复上游已移除条目。新提交的远端 CI 与合并状态另行回读确认，不以本地验证替代 Linux/macOS 或完整真实模型验收。

### 2026-12-02 回退投影与迟到写入修订

对 `4bc3ebd5d2` / `9c2f22de2a` 的只读检视在两分支复现两个 P2：回退移除失败轮次后，`last_turn_error` 仍被普通 metadata 写入保留，刷新会恢复幽灵红标；实时错误已经发送但 Front 写入仍在排队时，回退完成后旧写入可重新追加孤立的 `chat.error`。原始回归探针位于 `D:\work_space\issue6794-review-20261202\evidence`。

主历史替换与截断现在在 project → session → history 锁内推进持久化 `history_revision`，并从保留的历史重建错误摘要和最后用户消息时间。允许摘要回到保留的较早失败；普通消息追加、旧格式迁移和子智能体历史不推进该版本。Front 在转发 chat.send 前以请求租户在线程内取得版本，迟到的错误只有版本仍匹配，或其用户请求确实仍在保留的历史中，才可以提交；后者保留 `up_to` 压缩后的有效在途失败。历史追加后的摘要投影再次校验版本，覆盖追加与投影之间发生回退的窗口。超时结束等待不取消底层线程，因此围栏放在磁盘提交处，而不依赖等待任务或进程内缓存。

增加 JSONL / 旧 JSON 的回退清空、较早摘要恢复、双向部分压缩、保留请求的迟到错误、新请求无用户历史、实时错误后回退、写入超时后线程继续、追加与摘要之间回退等行为测试。另补关闭期间版本读取的回归：读取完成后 Supervisor 若已退出，不向过期 IPC 转发；原在途关闭用例先等待真实请求进入 IPC，再保留原有完成/清理断言。

第一轮合入 `74d55c86e7` / `b8e31e601a` 后，40/43 文件扩大扫测分别为 1425 passed、2 skipped、2 failed，以及 1252 passed、4 skipped、5 failed。新增读取导致的在途测试前置时序及关闭窗口修订后，两分支 144 项相关测试通过。Windows 文件变更路径断言在两条未修改目标上同样失败。release 的三项 Worker 启动超时发生在 dispatch 之前；其完整十项文件在未修改目标及候选的独立运行均通过（候选两分支各 10 passed），不能据独立重跑将首次扩大扫测记为全绿。

验证过程中目标继续推进，本轮再次合入 develop `f3610720dfaf3e5e1b694eed575039468d1e4719`、0.2.10 `4d6ffec3c1866798c69f2dc44f5e58d8e613c799`。保留上游语言随轮次写回、CUA 父历史取消记录与模型切换能力；依赖锁未改变。最终证据记录在 `D:\work_space\issue6794-rewind-fix-20261202\evidence`。中英文生命周期文档同步回退语义；生成索引仅保留本工单条目及必要导航。

最终合并候选的定向验证：develop 844 passed、release 759 passed，无失败、错误或跳过；各显式排除一项已在未修改目标复现的 Windows 文件路径断言。故障持久化文件现有 66 项回归全部通过。两分支前端各 13 + 24 项通过，产品构建通过。四组真实 Worker 实验覆盖 resident/JSONL 与 front_loopback/旧 JSON，分别验证故障历史/摘要、下一轮保留历史、回退清理、第二次真实 Worker 终止后迟到 Front 写入与回退竞争、回退后重试成功；12 个跟踪的 Worker 身份均确认退出，四个生产源文件指纹与最终候选一致。Chromium 挂载现有 ConversationSidebar/MessageList，使用本轮实际落盘数据，验证冷侧栏、切换、刷新、下一轮、回退和回退后刷新，两分支页面无异常；这是受控组件与确定性业务 Runtime 的证据，不扩大解释为原始每日 WHL、完整产品或真实模型验收。本地遵循仓库约束未运行格式化或独立静态检查，最终提交的远端 UT/CodeCheck 需按实际 SHA 单独核对。

### 2026-12-02 默认线程池饱和 UT 与 0.2.10 模式切换冲突

用户附件 `709b0b5b-b40f-4808-b87a-8a52126c4243.zip` 对应 develop PR !11358 的 `04f9fe50f5`，CI 合并目标为 `be58e44fac`。Linux / Python 3.11.5 运行结果为 14934 passed、49 skipped、1 failed、8 subtests passed；唯一失败是 `test_real_worker_survives_busy_pools_timeout_and_reconnect`。新增的历史版本读取使用默认 `asyncio.to_thread`，在该测试主动占满默认线程池时排队五秒，延迟了请求转发，因此网关锁等待尚未触发原十秒超时，十一秒处的诊断断言失败。这是本 PR 引入的调度回归。

读取和写入改用 Front 专用的受限 I/O 线程池，各最多四个操作，分别隔离慢写与请求版本读取；保留调用方 ContextVars、请求租户、超时与持久化版本围栏。调用取消仅停止等待，正在执行的操作仍占有容量，直到实际结束；不与普通业务任务和 Front 查询共用默认线程池。实时通知、当前会话读取屏障及回退阻止迟到写入的行为不变。

新增“默认池全部阻塞时请求转发与错误持久化仍完成”和“四个慢写及调用取消不阻塞版本读取”两个行为回归。前者在修改前因版本读取等待超时而失败。首次本地原始实时用例未进入业务阶段，在十秒 Worker 冷启动门槛失败，未用它代替原 CI 故障证据；最终保持原用例的启动、十一秒诊断、三十六秒心跳、原 Worker 不重启、420 帧及重连断言，两分支均通过。故障历史 68 项加原始用例共每分支 69 passed。

本轮合入 develop `c13c7206d0faa247d73b1209276f30e2037cfd8e`、0.2.10 `a373bb885ef86959e552946cb04a4464f28490ae`。0.2.10 唯一内容冲突位于 metadata 新增会话模式切换段，完整保留上游类与函数和本 PR 的两个错误摘要函数。按 AST 核对，除既有错误字段保护的 `_write_metadata_unfenced` 外，两分支分别 73/67 个上游 metadata 符号与其目标完全一致。依赖以两目标锁文件重新同步。

本轮日志、反例、JUnit、来源指纹及 PR 回读结果保存在 `D:\work_space\issue6794-ut-conflicts-followup-20261202\evidence`。仅将对应候选的实际通过范围记为通过；不以旧 PR 的 CI 汇总标记代替最终提交的远端完整 UT/CodeCheck。

相邻回归结果为 develop 599 passed；release 563 passed、1 failed，失败是 Windows 并发原子替换的 `WinError 5`。在未修改目标 `a373bb885e` 的独立进程重复运行时，第二次原样复现同一 `os.replace` 错误；候选独立连续五次通过。保留第一次扩大运行和基线失败证据，不据重跑将其记为全部通过。两分支前端各 37 项与产品构建通过；两种 IPC / 两种历史格式共四组真实 Worker 终止、替换、持久化、回退拒绝迟到写入及后续重试通过，12 个跟踪 Worker 均确认退出，五个相关生产文件指纹与最终候选一致。未运行本地独立静态检查或格式化工具；最终提交的远端完整 UT/CodeCheck 按相应 SHA 另行确认。

### 2026-12-03 回退后旧 metadata 写回的红标丢失修订

对 `4c7a84c125` / `d618ab0b51` 的只读检视已在两分支复现：第二轮用户历史落盘后，其 metadata 写入仍在排队；回退移除第二轮并恢复第一轮错误摘要后，旧队列又写回第二轮用户时间。实际历史只有第一轮用户和错误，但侧栏据较新的用户时间隐藏第一轮错误。原始探针、生产侧栏反例及候选合并预览保存在 `D:\work_space\issue6794-ut-20261203\evidence`。

沿用生命周期中的持久化 `history_revision`，主历史重写时将同一版本写入 metadata 的派生投影。普通 metadata 提交在既有锁内比较快照版本，旧快照只能提交其余字段，不能恢复旧的最后用户时间、错误摘要或投影版本；重命名仍可提交。进程内待写字段携带其历史版本，缓存合并同样过滤回退前的投影，避免在磁盘正确时仍显示错误的乐观缓存。新用户轮次取得新版本后继续正常更新时间、清除旧标记，并可保存新的失败。

写入回执不能与另一次写入后的文件版本绑定；磁盘读取缓存绑定读到的实际文件版本。develop 沿用上游的读取版本保护，0.2.10 同步该必要保护：读取前后比较文件版本、原子替换后强制重新比对，包含 ctime/inode，防止旧字节或旧回执被缓存为新文件。未在普通排队入口增加磁盘读取或生命周期锁，也未增加对外 SessionInfo 字段。

增加 18 项行为回归，覆盖两种历史格式、回退前排队及回退后到达的旧快照、同步/异步/队列满回退、缓存缺失、合法新轮次、重命名保留、旧写入回执以及读取与缓存发布间的外部替换。其中前 16 项在修复前全部失败；修复后两个目标的故障历史与 metadata 写入选项共各 100 项通过。原审查探针在各自锁定依赖下均通过；将其实际历史和 SessionInfo 交给生产侧栏函数，冷加载得到 `runtime worker closed` 和 `error`，新轮次清除当前标记，内部版本未暴露到 SessionInfo。

本轮合入 develop `11c19c53a5dc46903cdb7da70b41b2cbfaa6f5d5`、0.2.10 `b38b2fe95c400a09a713dd17a1fe9e31d94f779b`，分别按目标锁文件重新同步依赖。最终相关回归 develop 617 passed、release 582 passed，无失败、错误或跳过。覆盖历史、回退/压缩、metadata 字段所有权及跨进程更新、模式切换、在途恢复、线程池饱和及 IPC/网关背压。最初 develop 一轮为 97 passed、1 failed：四个并发写入首次创建 Windows 生命周期锁文件时，在既有 `project_store.file_lock` 的初始化 `flush()` 处遇到 `PermissionError`，尚未进入本次 metadata 提交逻辑；保留 `develop-after.xml/log`，后续定向 100 项和最终相关 617 项均通过，不删除首轮记录或据此声称所有 Windows 并发边界均已覆盖。

两分支前端各 13 + 24 项及产品构建通过。resident/JSONL、front_loopback/旧 JSON 共四组真实 Worker 终止、替换、持久化、回退拒绝迟到错误写入及后续重试通过；12 个跟踪 Worker 均确认退出，五个相关生产文件指纹与最终候选一致。业务 Runtime 使用确定性替身，未扩大为原始每日 WHL、完整产品、真实模型或 Linux/macOS 验收。证据保存在 `D:\work_space\issue6794-rewind-metadata-fix-20261203\evidence`。本地遵循仓库约束未运行独立静态检查或格式化工具；最终提交的完整远端 UT/CodeCheck 按实际 SHA 核对。

### 2026-12-03 分支会话回退的继承错误投影修订

对 `c4e213517f` / `212dd85202` 的验收确认一项 P2：父会话 Worker 失败、继续下一轮后创建分支，再在分支中回退，继承记录上的 `supervisor_failure_record` 被当作分支自身错误，生成 `last_turn_error`。既有前端明确忽略 `forkedFromSessionId` 消息参与当前错误判定，但冷侧栏会读新摘要并亮起幽灵红标。两 PR 的 JSONL/旧 JSON 各两项反例失败；未修改目标 `59da97361b` / `f7a81e9bf1` 各两项通过。原始反例和生产前端消费结果保存在 `D:\work_space\issue6794-final-acceptance-20261203\evidence`。

重建当前错误摘要时排除带 `forked_from` 的父会话继承记录，继续保留原历史文本。分支自身真实失败没有该标记，仍可保存、重建并显示错误；移除自身失败后也不会再次显露父会话红标。最后用户时间和历史版本仍由既有投影逻辑维护，不调整副本身份、历史格式、前端协议或生命周期锁。

新增独立回归文件覆盖两种历史格式下的主历史重写、回退及双向部分压缩，共 8 项，修复前全部失败。每项还验证分支新用户轮次、新失败保存、再次重建摘要和回退清除自身失败，并独立读取历史确认继承文本仍保留。修复后两分支的故障历史、metadata 选项和 fork 相关既有用例各 157 项通过，原始审查探针各两项通过。

本轮合入 develop `9c3683eb35faeeb64c7f73aeb90541b266ed5b4c`、0.2.10 `f7a81e9bf191fba487557e1c1eab7fd39c9bc2df`，分别按目标锁文件同步测试环境。四组真实 Worker 实验除原故障恢复、冷进程读取、正常重试、回退及迟到写入竞争外，增加从真实故障落盘数据创建分支并回退的验证；JSONL/resident 与旧 JSON/front_loopback 均通过。12 个跟踪 Worker 均确认退出。生产前端历史解析和侧栏函数消费本轮实际数据，确认继承错误文本保留、分支冷标记为空，原始父会话故障标记仍恢复。五个生产文件指纹与候选一致。

本轮证据保存在 `D:\work_space\issue6794-fork-fix-20261203\evidence`。业务 Runtime 仍为确定性替身，不扩大为真实模型、原始每日 WHL 或 Linux/macOS 验收；本轮生产前端逻辑验证在 Node 运行，未增加浏览器页面实操。不运行本地独立静态检查/格式化，最终 SHA 的完整远端 UT/CodeCheck 另行确认。

最终合并候选的扩大回归：develop 674 passed、0.2.10 639 passed，无失败、错误或跳过；两目标前端各 37 项及产品构建通过。
