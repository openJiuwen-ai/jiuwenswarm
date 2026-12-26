---
id: B_20261222_1519_normal-eval-kvc-binding
title: Normal 评测会话未登记推理模型，结束时可能漏发缓存清理请求
type: B
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session/kv_cache
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/session/kv_cache/kv_cache_application_runtime.py
  - jiuwenswarm/server/runtime/session/kv_cache/kv_cache_session_lifecycle_participant.py
  - tests/unit_tests/agentserver/test_minimal_runtime.py
  - tests/unit_tests/test_kv_cache_affinity_lifecycle.py
designs: []
design_note: 补齐现有 Normal 评测会话的 KV Cache 释放链路，沿用已有配置和协议。
---

# Normal 评测会话的 KV Cache 模型绑定

## 现象

Normal 开启亲和时，生成请求可以携带 `agent_hint.session_id`。如果没有唯一的兜底模型，评测结束时可能无法向实际处理该会话的模型发送 `target=session` 清理请求。网关返回 `session.delete` 成功只能说明会话删除流程完成。

## 原因与修复

`MinimalAdapter._stream_turn` 为一次性评测显式创建 Session，但没有传入应用共享的 KV Cache 运行时。Core 的 `KVCacheModelHook.begin` 取不到运行时会跳过推理绑定。终态清理时，运行时若也没有可用的兜底模型，就找不到可以执行清理的目标。

评测入口沿用 Deep 模式的 `get_kv_cache_runtime()`，让模型调用和终态清理使用同一个运行时。仍由既有会话生命周期负责释放，保留 `NoopCheckpointer`、亲和默认关闭及普通会话的执行路径。权限清理入口只丢弃待处理的审批，不调用模型。

## 验证

`test_normal_eval_evicts_only_the_bound_model_session` 使用本地 HTTP 服务和无兜底模型的 Core 运行时，先执行 Normal 推理，再调用实际的会话资源释放方法。

1. 修复前，开启亲和时只收到生成请求，期望的第二次请求缺失。
2. 修复后，开启亲和时收到一次生成请求和一次使用同一主会话 ID 的非流式 `evict`，目标为 `session`。
3. 关闭亲和时，即使模型声明具备亲和能力，也只收到一次不带亲和提示的生成请求。
4. 上述测试验证应用侧发出请求。推理端实际释放的块数需要在部署后用引擎日志核对。压缩时的 `target=messages` 块范围转换不在本次修复范围内。

## 2026-12-24 默认模型的终态清理

合入选模检查后，Normal 一次性评测可以使用默认模型并完成推理绑定，但会话元数据里可能没有 `model_selection`。原先的清理入口遇到空选择就返回。本地 HTTP 回归在亲和开启、未指定模型时只收到一次生成请求。

仅在 Normal 单智能体评测记录仍存在且没有显式选模时，允许终态释放沿用 Core 已有的会话绑定。Swarm 用 `ContextVar` 在本次释放期间禁止默认模型回退，并在退出时恢复。这样推理前取消的任务不会向其他模型发驱逐，也无需读取 Core 私有状态。显式选择、模型组、预取、卸载及亲和全局开关沿用原有判断。

- `test_normal_eval_evicts_only_the_bound_model_session` 覆盖默认选模、显式选模各三种情况。全局开关关闭，或实际模型不支持亲和时，模型只收到普通生成请求，另一个支持亲和的端点收不到请求。全局开关开启且模型支持亲和时，推理后即使切换默认项，驱逐仍携带原始模型与会话 ID。
- `test_unbound_normal_evaluation_never_evicts_the_cached_default` 预先缓存可用的默认模型，再让没有推理绑定的评测和历史会话并发清理。只有历史会话向该模型发出驱逐。
