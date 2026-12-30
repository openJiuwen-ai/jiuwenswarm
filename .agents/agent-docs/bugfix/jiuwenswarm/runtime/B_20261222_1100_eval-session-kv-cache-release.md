---
id: B_20261222_1100_eval-session-kv-cache-release
title: 一次性评测会话缺少 KV Cache 终态释放
type: B
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/agents/harness/minimal
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session/kv_cache
files:
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/session/kv_cache/kv_cache_session_lifecycle_participant.py
  - tests/unit_tests/runtime/test_runtime_service.py
  - tests/unit_tests/agentserver/test_minimal_runtime.py
  - tests/unit_tests/test_kv_cache_affinity_lifecycle.py
designs: []
design_note: 补齐现有一次性评测会话的终态资源释放，复用 Runtime 会话生命周期参与者契约。
---

# 一次性评测会话缺少 KV Cache 终态释放

## 现象与根因

一体机 Office/SWE 实验中，评测会话正常结束后 `session.delete` 多返回 NOT_FOUND，网关日志显示创建、执行和删除的会话 ID、用户及沙箱一致。评测会话的元数据存于进程内，CHAT_SEND 结束后由 `_release_evaluation_turn()` 自动释放。持久化会话删除流程会调用已装配的 KV Cache 会话生命周期参与者，而原评测释放流程没有调用该终态资源清理入口。

## 修复

统一两个 CHAT_SEND 入口的评测收尾流程。对本轮开始时处于活动状态、收尾时仍具备终态清理能力的生命周期参与者，先登记终态，再通知执行结束，释放资源后清理本地运行态和评测记录。关闭亲和后保留的旧终态参与者不会被用于新 OFF 会话。参与者异常不阻断本地清理；取消仍按运行时契约传播。

## 验证

本地使用 Core `21f92431f927d22feffc9431c17d39ece5b8f2b2`，通过 `AgentRuntime.invoke` 与 `stream` 覆盖亲和开启、关闭（保留旧终态参与者）、正常结束、模型报错、取消，确认实际 KV Cache 生命周期参与者使用对应根身份执行释放，并在本地会话记录消失前完成。12 项新增回归及 2 项既有活动契约测试已通过。

以 Gateway `V0.1.1`（`26ccce6e`）及锁定 Core 运行完整 `test_runtime_service.py`、`test_session_lifecycle_participants.py`、`test_eval_mode_assembly.py`，267 项通过。`test_agent_server_stop_joins_startup_before_closing_preparation` 在 Windows 启动等待 1 秒超时；恢复修复前的 Runtime 源码单独重跑，复现相同超时，修复源码已恢复。

2026-12-22 已在一体机更新安装源码，保留同事的评测会话删除记录逻辑。未重启运行中的服务，实际推理侧管理请求和释放结果尚需新一轮评测验证。

## 2026-12-29 补充 · 持续会话缺省选模

Office Work ON 的 43 次输入意图全部返回 `not_needed`。抽查可读取的 42 个会话均缺少显式选模，原逻辑在活动入口直接跳过，Normal 一次性评测的释放兜底也未覆盖 Work 或 Code。

`kv_cache_session_lifecycle_participant.py` 对未显式选模的独立 Normal、Work、Code 会话保留前台和执行状态，活动及删除通过 `bound_model_only()` 禁止创建全局默认绑定。显式模型和模型组沿用原能力校验。离开最后一个前台视图、完成推理、输入意图和删除各有独立条件。

`test_kv_cache_affinity_lifecycle.py` 通过真实 Core Runtime 和记录调用的测试模型验证三种模式下的卸载、预取、驱逐顺序，以及无绑定不触达其他默认服务。现场请求与实际引擎执行需分别验证。

## 2026-12-30 补充 · Normal 多轮会话未登记实际推理模型

Normal 保留历史时直接调用 `agent.stream(inputs)`，Core 创建的 Session 缺少应用级 `kv_cache_runtime`。请求可带有 `agent_hint.session_id`，但 Core 无法登记本次推理的实际模型。此时即使生命周期事件全部到达，也没有可用的绑定。

`MinimalAdapter._stream_turn` 在亲和运行时可用时向 Core 传入 Session，保留默认检查点。一次性评测仍跳过历史。Work 在 `JiuWenSwarmDeepAdapter.start_interaction` 已传入运行时，Code 继承该入口，两者均无需修改。

使用本地 OpenAI 兼容服务复现。修复前只有首轮和追问两条生成请求。修复后依次收到首轮、卸载、预取、追问、驱逐五条请求，均使用同一会话 ID，追问保留首轮内容。该验证不涉及推理引擎的实际缓存块迁移。
