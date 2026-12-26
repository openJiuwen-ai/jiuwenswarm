# F_13 AgentArts Memory 会话状态外置（agentarts-memory checkpointer）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-26 |
| 范围 | `server/runtime/agent_adapter/deep/checkpoint_db.py`、`server/runtime/agent_adapter/interface_deep.py`、`resources/config.yaml`、`resources/secret_registry.yaml`、`agents/harness/common/memory/external_memory_builder.py` |
| 验证 | `tests/unit_tests/agentserver/test_checkpoint_agentarts_wiring.py`、`tests/system_tests/test_agentarts_checkpointer_e2e.py`（真实云端三阶段）、`tests/unit_tests/agentserver/memory/test_external_memory_builder.py`（officeace 系列） |
| 关联 | agent-core `openjiuwen/extensions/checkpointer/agentarts/CODEC.md` |

## 能力

会话状态完全外置到 AgentArts Memory（`CHECKPOINT_TYPE=agentarts-memory`）：
沙箱销毁后仅凭原始 session_id + 凭据完整恢复。远端 Session ID 不派生，
agent 侧可用原始 id 精确过滤召回当前会话记忆。编码映射（一帧一行、
standard 投影 + 原生帧 data 分片、`openjiuwen/v1`）由 agent-core 插件
实现，本侧只做装配。

## 装配与配置

1. `get_configured_checkpoint_type()` 优先级不变（env > yaml > 默认
   persistence）；`CHECKPOINT_TYPE=agentarts-memory` 经共享常量
   `CHECKPOINT_TYPE_AGENTARTS_MEMORY` 判定。
2. `build_checkpointer_conf`：`AGENTARTS_MEMORY_DATA_ENDPOINT` /
   `AGENTARTS_MEMORY_SPACE_ID` / `HUAWEICLOUD_SDK_MEMORY_API_KEY`
   （SDK 原生名，非空优先；未设或为空时回退旧名
   `AGENTARTS_MEMORY_API_KEY`）与 `AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED`
   （true/false/1/0，非法值快速失败）注入白名单 conf。
3. `create_or_reuse_checkpointer` 按事件循环 + 完整配置去重实例。
4. **权威后端异常传播**：`set_checkpoint` 初始化失败（含非 ValueError 的
   网络 / 内部错误）向上抛出，不静默回退 shared persistence——数据安全
   优先于可用性。
5. 凭据登记 `resources/secret_registry.yaml`（`HUAWEICLOUD_SDK_MEMORY_API_KEY`、
   旧名 `AGENTARTS_MEMORY_API_KEY`、config.yaml 明文路径
   `checkpointer.conf.api_key`）。
6. officeace_cloud 记忆接线回退链：显式 config > SDK 原生 env > 旧名 env >
   默认地址（builder 内置；config.yaml 模板为单层 `${VAR:-}`，不支持嵌套
   默认值）。

## 边界

- 云端 parts 上限 10（插件按目标 32 设计、conf `part_limit` 可调）；
- 云端剥离投影 part 的 `role` 字段（外层 role 正确保留）；
- 记忆提取依赖 Space 开启 `memory_extract_enabled` + semantic 策略 +
  非空 `memory_extract_idle_seconds`（默认不自动触发）。
