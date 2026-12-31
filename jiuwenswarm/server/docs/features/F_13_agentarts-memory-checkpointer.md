# F_13 AgentArts Memory 会话状态外置（agentarts-memory checkpointer）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-26（e2e 线）/ 2026-12-29（sessionlog 线合入） |
| 范围 | `server/runtime/agent_adapter/deep/checkpoint_db.py`、`server/runtime/agent_adapter/interface_deep.py`、`resources/config.yaml`、`resources/secret_registry.yaml`、`agents/harness/common/memory/external_memory_builder.py`、`common/local_env_config.py` |
| 验证 | `tests/unit_tests/agentserver/test_checkpoint_agentarts_wiring.py`（14 例）、`tests/system_tests/test_agentarts_checkpointer_e2e.py`（真实云端三阶段）、`tests/unit_tests/agentserver/memory/test_external_memory_builder.py`（officeace 系列）、`tests/unit_tests/agentserver/test_checkpoint_jsonl_wiring.py`（模板断言） |
| 关联 | agent-core `openjiuwen/extensions/checkpointer/agentarts/CODEC.md`、[S_03](../specs/S_03_runtime-agent-management.md) N13 |

## 能力

会话状态完全外置到 AgentArts Memory（`CHECKPOINT_TYPE=agentarts-memory`）：
沙箱销毁后仅凭原始 session_id + 凭据完整恢复。远端 Session ID 不派生，
agent 侧可用原始 id 精确过滤召回当前会话记忆。编码映射（一帧一行、
standard 投影 + 原生帧 data 分片、`openjiuwen/v1`）由 agent-core 插件
实现，本侧只做装配。

## 跨仓依赖与合入顺序

先合入 agent-core !4844 到 `dev-stable`，再将本仓 `uv.lock` 中的 `openjiuwen`
更新到包含该插件的 `dev-stable` 提交。使用 `uv sync --frozen --group test` 安装锁定环境后，
运行 `tests/unit_tests/agentserver/test_checkpoint_agentarts_wiring.py`，验证部署和 CI 使用的
SDK 包能够加载插件并创建 `agentarts-memory` checkpointer。

## 装配与配置

1. `get_configured_checkpoint_type()` 优先级不变（env > yaml > 默认
   persistence）；`CHECKPOINT_TYPE=agentarts-memory` 经共享常量
   `CHECKPOINT_TYPE_AGENTARTS_MEMORY` 判定；config.yaml 模板走
   `${CHECKPOINT_TYPE:-persistence}`（默认零变更，`conf: {}` /
   `migration: {}` 开放分桶保用户 override 不被启动清理删除）。
2. `build_checkpointer_conf`：`AGENTARTS_MEMORY_DATA_ENDPOINT` /
   `AGENTARTS_MEMORY_SPACE_ID` / `HUAWEICLOUD_SDK_MEMORY_API_KEY`
   （SDK 原生名，非空优先；未设或为空时回退旧名
   `AGENTARTS_MEMORY_API_KEY`）与 `AGENTARTS_CHECKPOINTER_EXTRACT_ENABLED`
   （true/false/1/0，非法值快速失败）注入白名单 conf；conf 键白名单由
   `AgentArtsCheckpointerOptions.from_conf()` 严格校验，`api_key` 不落
   config.yaml 明文。
3. `create_or_reuse_checkpointer` 按事件循环 + 完整配置去重实例：
   同键并发 create 走 single-flight（`_AGENTARTS_CHECKPOINTER_INFLIGHT`，
   与 JSONL 侧同构）；已 close 的缓存实例视为失效并重建。
4. **远端唯一持久层异常传播**：`set_checkpoint` 初始化失败（含非 ValueError 的
   网络 / 内部错误）向上抛出，不静默回退 shared persistence——数据安全
   优先于可用性。
5. 凭据登记 `resources/secret_registry.yaml`（`HUAWEICLOUD_SDK_MEMORY_API_KEY`、
   旧名 `AGENTARTS_MEMORY_API_KEY`、config.yaml 明文路径
   `checkpointer.conf.api_key` 与 `memory.external.officeace_cloud.api_key`）。
6. officeace_cloud 记忆接线回退链：显式 config > SDK 原生 env > 旧名 env
   （builder 侧 config 值含 `"${"` 的未插值残缺字面量一律视为无效；
   config.yaml 模板为单层 `${VAR:-}`，不支持嵌套默认值）。

## 部署级凭据读取链（Track B 兼容）

checkpoint_db 的 conf 构建与 external memory builder 共用
`local_env_config.read_deploy_env(name)` = `process_baseline ∪ os.environ`
（strip 后字符串，空串即未配置）。为什么不用 `read_env` / 裸 `os.getenv`：
`AGENTARTS_MEMORY_*` 旧名属 `BUSINESS_MIRROR_KEYS`，agentserver 启动时被
`ingest_bare_business_into_tip` pop 进 process_baseline，裸 `os.getenv` 读到
空值；chat 路径绑定 per-agent seal overlay 后 `read_env` miss 即 unset。部署级
凭据是同机共享配置，本就不该走 per-agent overlay。

## 拒绝的方案

1. 凭据读取用 `read_env` 三级兜底：chat 路径 overlay 绑定后 miss 即 unset，
   读到空凭据。
2. 接线失败保持静默回退 persistence：agentarts 部署下配置错误会静默把会话
   写错后端（丢会话）。
3. 改 `resolve_env_vars` 支持嵌套默认值：插值器是通用机制，改动影响全部
   config 段；以"含 `${` 即无效 + env 链兜底"规避。
4. factory type 用裸 `"agentarts"`：注册名就是 `agentarts-memory`，裸名运行时
   必炸（找不到注册的 provider）。

## 边界

- 云端 parts 上限 10（插件按目标 32 设计、conf `part_limit` 可调）；
- 云端剥离投影 part 的 `role` 字段（外层 role 正确保留）；
- 记忆提取依赖 Space 开启 `memory_extract_enabled` + semantic 策略 +
  非空 `memory_extract_idle_seconds`（默认不自动触发）；
- provider 模块注册靠 import 副作用（`_agentarts_cache_key` 内
  `importlib.import_module`）；依赖未合入 rev 上会显式 `ModuleNotFoundError`
  （fail-closed 语义）。

## 已知遗留

- 依赖接线：agent-core 伴生分支 `feature/sessionlog-persistence` 合并前，
  锁定 rev（dev-stable）无 `extensions/checkpointer/agentarts`；合并后须同步
  bump `pyproject.toml` 的 openjiuwen pin 与 `uv.lock`。
- 多租户 service/agent 目录追加场景下的 agentarts 行为未测（单租户实测过）。
