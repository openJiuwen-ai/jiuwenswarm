---
id: B_20261130_2109_worker-failure-history
title: Worker 异常退出后保留会话错误提示与侧栏标记
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/server/runtime/session/session_info.py
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/sidebarModel.ts
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/types/index.ts
  - tests/unit_tests/agentserver/test_worker_failure_history.py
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

Front 在请求所属租户中异步执行磁盘工作，以既有 history 写入锁和跨进程 session 生命周期锁提交 `chat.error`。按 request ID 去重，已保存完成边界或主错误时不追加；中间 `chat.final` 不等于整轮完成。缺失、删除或隔离的会话不被迟到错误重建。主动关闭 Front、只订阅输出及非 chat.send 请求不保存为 Worker 崩溃。

会话 metadata 的可选 `last_turn_error` 包含 `request_id`、`error`、`code`、Unix 秒 `timestamp`。更新只合并该字段，并保留时间更新的故障摘要。`to_session_info` 将其投影到列表；侧栏在没有实时错误及较新轮次时使用该摘要，因此无需先打开会话。Web 使用持久记录的稳定消息 ID，历史仍复用现有还原器。新用户消息或已有较新回复清除当前标记，旧故障文本保留。未选择仅保存 localStorage，因为它不能成为会话历史或其他客户端的事实来源。

磁盘保存最多等待 5 秒，保存异常或超时不会吞掉实时失败响应；超时后的磁盘线程可能继续完成写入。持久化不可用时无法承诺刷新恢复。替代 Worker 就绪与原请求成功是独立事实，原请求不自动重放。

## 回归证据与适用范围

Windows、CPython 3.11.15；两个候选各自使用 `uv sync --frozen --group test` 创建隔离环境，依赖按各自锁文件安装。未修改 Core、Gateway 或锁文件。

- 新增 20 项后端用例：跨新 Supervisor 恢复、离线客户端、去重、租户绑定及非事件循环写盘、主动关闭、存储失败、完成边界与中间 final、主错误、JSONL/旧 JSON、缺失/隔离会话和故障摘要时间顺序。
- develop 相关回归 133 passed。0.2.10 相关回归 121 passed、1 failed；失败为 `test_watchdog_still_closes_a_silent_worker` 的测试连接缺少 `probe_heartbeat`，未修改的 release 基线以相同错误失败。本次未修复该既有用例问题。
- 每个前端 37 passed，分别为 `test:sidebar-model` 的 13 项与历史恢复、错误展示的 24 项；两分支 `npm run build` 通过。初次检视前误执行一次只读 Ruff，未修改文件，发现仓库禁止静态检查后停止。
- 两分支分别运行 resident 和 front_loopback，共四组真实 Worker 故障注入。确认 PID、创建身份、命令行、父子关系后终止本次实验 Worker；原请求失败、不重放，替代 Worker 就绪，历史及摘要保留，同一 session 后续请求成功，所有实验 Worker 实际退出。业务使用确定性 Runtime 替身；生产 Worker main、IPC、dispatcher、journal 与持久化路径保留。
- 两分支用 Chromium 挂载现有 ConversationSidebar、MessageList，输入为上述实际落盘数据：未打开会话的标记、切换、刷新、下一轮清除及历史保留均通过，页面无异常。该受控组件页面不是原始每日 WHL 或完整产品/真实模型复现。

复现命令：`python -m pytest tests/unit_tests/agentserver/test_worker_failure_history.py --no-cov`；前端执行 `npm run test:sidebar-model` 和 `node --test tests/historyRestorePagination.test.mjs tests/chatError.test.mjs`。本次完整日志、JUnit、进程结果及浏览器截图位于本地 `D:\work_space\issue6794-fix-20261130\evidence\`，不作为产品运行日志提交。

## 资料同步与遗留

中英文 `docs/*/runtime-worker-lifecycle.md` 同步错误保留、清除、去重与存储失败边界。未增加独立 spec 或全仓规则；继续使用既有历史和生命周期事实源。相关源码、依赖或前端恢复契约变化时重验受影响路径。

未验证原始 2026-11-17 WHL、Linux/macOS/HarmonyOS 真机、真实模型或远端 CI。PR 创建、CI 和合并状态分别查询，不以本地通过替代合并或原始环境验收。
