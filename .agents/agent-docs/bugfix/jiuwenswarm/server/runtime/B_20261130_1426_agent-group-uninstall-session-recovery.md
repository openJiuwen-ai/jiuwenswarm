---
id: B_20261130_1426_agent-group-uninstall-session-recovery
title: 专家团卸载后旧会话永久执行中，重装后仍不可对话
type: B
author: weixin_44262710
author_email: waiti518@163.com
designs: []
design_note: 依据 issue #7233 现场日志逐帧定位；修复沿用 TeamManager teardown、worker 运行态快照与前端 interrupt-settle 既有契约，无独立设计文档。
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/server/worker
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/organization_packages.py
  - jiuwenswarm/server/worker/event_store.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/features/sessionOutput.ts
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/agentGroupAvailability.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/server/extensions/test_organization_package_uninstall.py
  - tests/unit_tests/agentserver/test_worker_residency.py
  - jiuwenswarm/channels/web/frontend/tests/agentGroupReinstall.test.mjs
---

# 专家团卸载后旧会话永久执行中，重装后仍不可对话

## 现象

普通 AgentGroup 绑定的集群（Team）会话在专家团卸载后：

1. 旧会话仍可发送消息，但第一条消息即在 assembly 阶段失败，对话中出现
   `agent_group package not installed: <name>`；
2. 错误出现后前端「任务执行 Xs」一直转圈，不收敛；
3. 输入框变为「专家团已删除，无法继续对话」；重新安装同一专家团后，
   不刷新浏览器仍然不能发送消息。

后端并未卡死：现场日志显示失败请求发出 `chat.error`、`chat.processing_status(false)`
与结束帧后，worker 侧团队已 idle。

## 根因

### 1. 卸载只停组织专家团，普通绑定 Team 未停

`organization_packages.uninstall_organization_agent_group` 只处理
`metadata.expert_team` 或带 `org_task_manager` 的 Team，普通 AgentGroup 会话
（只有 `metadata.agent_group_name`）在扫描时被 `continue` 跳过。现场日志中
`agent_groups.uninstall` 之后没有任何 `stop_team` / `stop_session_runtime`，
14:39 激活的运行时一直留在 Runner pool 与 TeamManager 标记中。重装后新消息
仍可能被当作旧运行时的 follow-up，无法干净地冷启动。

### 2. 失败请求终态后，运行时快照仍把未退役的 dispatch 算作 processing

`WorkerEventStore` 收到 `chat.error` 时写入 `record.terminal` 并把
`is_processing` 置 false，但 `record.active` 要到响应处理真正 finish 才清除。
`WorkerDispatcher` 的运行态快照以 `record.active` 判断忙闲。前端在收到
`chat.error` 后立即拉取 `session.get_metadata`，此时快照仍可能返回
`is_processing=true`，把刚熄灭的「任务执行」重新点亮；此后没有新的终态帧，
转圈永久保留（team 模式的 `chat.final` 按契约不负责灭灯）。

### 3. 前端不可用标记只上锁、不解锁

`useWebSocket` 收到 `AGENT_GROUP_NOT_INSTALLED` 时置
`agentGroupUnavailable=true`，全仓没有任何路径在重装后置回 false；
输入框禁用直接读取该标记，因此重装后不刷新页面无法继续对话。

### 4. 重连回放的历史失败会再次锁定

真实服务验证发现：重装后刷新页面，worker journal 会以
`runtime_event.replayed=true` 回放之前的 `chat.error(AGENT_GROUP_NOT_INSTALLED)`。
前端没有区分回放帧，仍然置 `agentGroupUnavailable=true`，导致已经恢复的会话
再次被禁用。

## 修复

- 卸载扫描不再过滤普通 Team：所有 `agent_group_name` 匹配的运行实例都会处理。
  会话自身当前 Team 调用 `TeamManager.stop_session_runtime()` 完成 stream task、
  round、`_active_team_names`、`_initialized_sessions` 的完整 teardown；同会话内
  其他组织专家 Team 保持原有 `runtime.stop_team()`，避免误伤 Owner。
- `DispatchRecord.terminal_settles_turn` 区分真终态：`chat.error` /
  `runtime.completed` 不再计入运行态快照忙闲；`chat.final` 仍是 Team 轮内分段边界，
  保持原语义。`WorkerEventStore.snapshot` 与 `WorkerDispatcher._subscribe_locked`
  同时采用该判定。
- 前端 `AGENT_GROUP_NOT_INSTALLED` 处理补 `stopStreaming`、session/workspace
  `is_processing=false`，并调用 `markInterruptSettled` 建立收尾窗口，使随后到达的
  滞后 busy 快照不能重新点亮；新一轮发送会自动结束该窗口。
- AgentGroup 安装成功（详情页安装、创建并安装、导入并安装）先在安装回调中直接清除
  对应绑定会话的不可用标记，再广播 `agent-group-availability-changed`。安装发生在
  「专家管理」页时 ChatPanel 已卸载，若只依赖事件监听会丢事件、回会话后仍需刷新；
  直接清 store 后重装即可继续对话。ChatPanel 的监听保留给其他事件来源，并复用同一
  `clearAgentGroupUnavailable` 工具函数。
- 不可用状态不使用弹窗：仅禁用输入框、显示「专家团已删除，无法继续对话」占位提示，
  并保持回合已终态（不显示执行中转圈）；历史消息仍可查看。
- `sessionOutput.isReplayedFrame` 识别 worker journal 回放帧；回放的
  `AGENT_GROUP_NOT_INSTALLED` 不再锁定输入框，历史错误气泡仍由 history 提供。

## 验证

- `pytest tests/unit_tests/server/extensions/test_organization_package_uninstall.py`
  42 passed：新增普通绑定 Team 卸载走完整 teardown、且不调用裸 `stop_team`。
- `pytest tests/unit_tests/agentserver/test_worker_residency.py` 73 passed：
  新增「chat.error 后 dispatch 未 finish 时快照必须 idle」；原有 warming/queued
  用例保持 busy。
- `pytest tests/unit_tests/agentserver/test_team_completion_runtime_snapshot.py
  tests/unit_tests/agentserver/test_cron_session_runtime_snapshot.py
  tests/unit_tests/runtime/test_web_cron_cancellation.py` 106 passed。
- 前端 `npm run test:agent-group-reinstall` 3 passed：新增「安装成功后直接清锁」、
  「安装失败不清锁」与「卸载后仅内联禁用输入框、不渲染弹窗」断言；
  `node --test tests/agentGroupUninstall.test.mjs` 7 passed（原有卸载导航行为不变）。
- 前端 `npm run test:replayed-frame` 2 passed：回放帧识别与真实帧区分。
- 真实环境（当前仓库 `fix/7233-agent-group-uninstall-recovery`，`start-fork-instance.sh`
  启动的 dev 实例，http://127.0.0.1:6173）：
  - 绑定探针专家团的 team 会话首轮正常回复（任务用时约 1m21s）。
  - 卸载后发送：出现 `agent_group package not installed`，不弹窗；输入框禁用并显示
    「专家团已删除，无法继续对话」，不展示「任务执行」转圈；
    `session.get_metadata` 返回 `is_processing=false / status=idle`；日志出现
    `stop_team: team jiuwen_team_web_7233dev_01 ... removed from pool`。
  - 重装后不刷新页面：输入框恢复，发送后正常回复（任务用时约 1m30s）。
  - 重装后刷新页面：历史中的 `AGENT_GROUP_NOT_INSTALLED` 回放不再禁用输入框。
  - 截图：`/root/yangtao/fork/issue-7233-shots/dev-01-bound-working.png`、
    `dev-02-live-error.png`、`dev-03-unlocked.png`、
    `dev-04-after-reinstall-chat.png`、`dev-05-after-reload-guard.png`。
- 说明：PR 隔离实例验证时共享模型 API 触发 429 `max_parallel_requests`，属于外部
  限流，不影响上述状态机结论；最终复测在 dev 实例完成。

## 遗留

- 卸载前占用检查/确认、进入已卸载模板会话时的前置横幅属于产品交互增强，本次未做；
  当前行为是首次发送时返回带 `AGENT_GROUP_NOT_INSTALLED` 的终态错误并禁用输入。
- 历史落盘仍会把失败写为 `role=assistant, event_type=chat.error` 的文本行与尾部空
  assistant 记录，后续可改为结构化错误卡。
