---
id: F_20261216_0853_first-turn-ipc-evaluation
title: 三种单智能体模式的首轮开销与一次性评测
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - agent-server
  - worker-dispatch
  - agent-runtime
  - session-management
  - agent-harness
  - work-agent
  - code-agent
  - enterprise-language-preferences
files:
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
  - jiuwenswarm/common/background_logging.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/eval_mode.py
  - jiuwenswarm/common/eval_sessions.py
  - jiuwenswarm/common/runtime_workspace.py
  - jiuwenswarm/common/utils.py
  - jiuwenswarm/enterprise/config/preferred_language.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/agent_ws_server.py
  - jiuwenswarm/server/ipc/io_loop.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - jiuwenswarm/server/runtime/session/project_store.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/server/worker/dispatcher.py
  - tests/unit_tests/agentserver/test_eval_mode_assembly.py
  - tests/unit_tests/agentserver/test_ipc_control_isolation.py
  - tests/unit_tests/agentserver/test_session_warmup_boundary.py
  - tests/unit_tests/agentserver/test_sysop_builder_agentos_mounts.py
  - tests/unit_tests/test_first_turn_performance.py
designs: []
design_note: 按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261216_0853_first-turn-ipc-evaluation.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 9401f3ec007c7700d7fe9fa6882cb7bfa3eb820f
  migration_sha256: 9874e5bbb909b81e93e8e1e7ff9d2595d7301b280961959b4112a8f4c5458a7d
migration_source: .agents/agent-docs/features/F_20261216_0853_first-turn-ipc-evaluation.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: 9401f3ec007c7700d7fe9fa6882cb7bfa3eb820f
migration_sha256: 9874e5bbb909b81e93e8e1e7ff9d2595d7301b280961959b4112a8f4c5458a7d
---

# 三种单智能体模式的首轮开销与一次性评测

## 常态与评测共用

IPC 仍由独立事件循环持有传输。跨线程唤醒每批最多调度 64 个回调，逐请求复制上下文并创建任务。每个任务独立返回结果、异常和取消，原有流控、心跳、连接生命周期与协议不变。回传前在所属循环读取任务结果，对端关闭后不再投递回执。

Worker 在创建和发送请求内复用配置与项目读取结果。检查文件版本和配置引用的环境变量，项目返回独立副本，请求结束时撤销作用域。语言偏好仅读取标量，保留界面语与回合语的原有决议。Symphony 只复用相同工作区和静态配置的成功校验，遇到动态路径重新校验。常态仍保留用户多轮、历史、用量和检查点。

## 评测专用

沿用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1，将 Normal 的单次评测扩至独立 Work 和 Code。一次用户输入可以包含多次模型和工具调用。会话元数据和运行态按数据根与会话隔离，结束时清理。跳过历史预取、检查点、技能画像和会话文件写入，本地工具复用本轮操作对象，远程沙箱沿用原注册路径。详见[生命周期契约](../specs/jiuwenswarm/server/runtime/agent_adapter/S_06_normal-evaluation.md)。

## 验证与限制

Windows 本地启动 AgentServer，经 WebSocket 从 session.create 计时到 chat.send 终态。模型使用本地模拟服务，关闭预热池，每种模式先暖机一条。基线 06033712b1 缺少 get_agent_teams_dir 导出，基线和候选均改用固定版本 Core 的 get_agent_teams_home。每种模式一批 32 并发的评测中位耗时如下。

| 模式 | 基线 ms | 优化后 ms |
| --- | ---: | ---: |
| Normal | 1369.0 | 1237.7 |
| Work | 5484.2 | 2956.2 |
| Code | 7711.0 | 3427.4 |

另测隐式创建、预热命中和真实 Shell 回显。三种模式第二次模型请求均包含工具结果。常态 16 并发多次测量存在波动，未证实普遍加速。常态 63 个会话保留历史与用量库，Work 和 Code 共 42 份运行态。外部记忆服务和远程沙箱未做集成验证，结果不代表线上模型吞吐。

常态复测复用创建令牌，每种模式 16 个会话，每个会话发送三次，48 份历史均有三次 chat.final。只取首次输入，Normal、Work、Code 的中位耗时分别从 2716、6148、8145 ms 变化到 2685、6190、8029 ms。后两轮复用了会话，未计入首轮样本。

最终定向回归 135 通过，1 跳过，覆盖会话创建、评测装配、语言偏好、首轮缓存、预热、AgentOS 挂载和 IPC 跨批调度及取消。原 AgentOS 测试在 Windows 基线即有三项失败，已改用平台绝对路径并绑定测试用户目录，保留生产环境校验。

## 复查与修复

- IPC 批次由事件循环调度句柄持有，全局索引只保留弱引用。复现关闭前排队且未执行回调的场景，100 个循环在 GC 后的残留从 100 降为 0。
- 隐式首轮按 Runtime 解析后的默认模式判断是否一次性使用。未传 mode 的 Work、Code 经 WebSocket 实测均完成推理，未生成会话历史、运行态或检查点。常态沿用 unknown 标记，创建时在权限选择前重新读取配置。
- 对相同样本比较基线和候选的首个模型请求。仅归一化临时工作区根目录和请求时间后，三种模式的请求体一致，工具数分别为 2、9、9。

## 2026-12-21 迁移至 develop

源分支为 releases/0.2.10，基线为 upstream/develop 的 96362ce9dd。上面的性能数据和端到端验证来自源分支。本次迁移没有重跑模型性能对比。

- Worker 的评测入口随请求处理迁入 execution_requests.py。会话装配和检查点选择分别落在 session_assembler.py、sdk_execution.py。流式输入、历史投影和完成回执沿用 develop 拆分后的服务。
- 常态 Normal 保留 develop 的文件工具、项目指令和授权流程。一次性评测仅提供 bash 和 read_file。渐进式工具披露的配置和部署默认值在 develop 已生效。
- 模型选择缓存命中前仍取得会话资源锁，避免并发替换时读取旧值。文件内容在释放锁后解析。覆盖热缓存下的线程和进程写入，以及锁不可用时的错误传播。
- Windows 项目虚拟环境中，对迁移相关测试文件的一轮回归有 1602 项通过、62 项跳过，另有 8 个子测试通过。6 个工作目录用例在未修改的基线上同样失败，涉及手动和自动权限下的 evidence.txt 写入。后续模型选择、会话元数据和评测装配复测 336 项通过。
