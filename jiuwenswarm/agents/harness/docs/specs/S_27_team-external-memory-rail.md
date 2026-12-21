# Team 成员外部记忆挂载（swarm.team_external_memory）契约

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_27 / team-external-memory-rail |
| 关联模块 | `jiuwenswarm/agents/swarm/providers/external_memory.py`、`jiuwenswarm/agents/swarm/registry.py`、`jiuwenswarm/agents/swarm/config_specs.py`、`jiuwenswarm/agents/harness/common/memory/{external_memory_builder,external_memory_config,team_provider_facade}.py`、`jiuwenswarm/telemetry/recorder.py`、`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`、`jiuwenswarm/resources/config.yaml` |
| 最近一次修订日期 | 2026-12-20 |
| 关联 feature | F_04_team-external-memory-rail.md、F_08_memory-provider-observability.md |

## 范围 / 边界

本规约管 **team（专家团）成员挂载外部记忆 rail** 的装配契约：rail 类型
`swarm.team_external_memory` 的门控链、角色策略、身份键、插件观测接口注入与降级语义。

不管：单 agent 三 adapter 的 `ExternalMemoryRail` 挂载（interface_deep /
interface_code / interface_flash，契约见各自实现）；`MemoryProvider` 接口与
provider 实现（agent-core 仓）；团队本地记忆 `TeamMemoryManager`/TEAM_MEMORY.md
（agent-core `agent_teams/memory/`，本 rail 与其正交共存）；云端部署的 relay
统一上报链路（`MemoryCloudClient.addThreadMessages` 未接线，另行立项）。

## 不变量

- **N1（零残留门控）**：provider 在任一门控失败时必须返回 `None`——全局
  `is_external_memory_enabled`（engine ∈ {external, both} 且 provider 非空）、
  team 级 `is_team_external_memory_enabled`、`build_memory_provider` 构造成功
  ——三道门控缺一即 `None`，team 成员装配照常。
- **N2（sync 仅 leader；辩论轮 2 条、简单轮 1 条；全部以真实用户文本为 user_msg）**：teammate（allow_sync=False）与"leader_sync=false 的 leader"恒不上报。平台内部消息驱动的 leader invoke 分两类：① 成员汇报（<team-inbound>）/ 框架事件（<team-event>）：整体跳过（sync 不上报 + prefetch 返回空）；② **思辨收束提示**（_DEBATE_FINALIZATION_PREFIXES，cn/en 双语）：不跳过——用缓存的 _last_human_query（本轮真实用户文本）替换收束提示文本作为 user_msg，上报（用户消息, leader 最终汇总）。收束 invoke 的 assistant_msg 是本轮对话的真正回答，丢弃会丢失最有价值的记忆内容。因此辩论轮产生 2 条上报（invoke #1 中间态 + 收束终态），简单轮恰好 1 条。串扰防范：每轮真实用户文本覆盖缓存。收束前缀与 agent-core debate.py 文案耦合，上游变更时需同步；将来若暴露消息 origin 标记应切换为正向判定。禁止任何成员把 leader 派发的任务文本上报记忆云（污染 + N 倍冗余）。
- **N3（成员默认仅工具）**：teammate 默认不 prefetch（`member_prefetch`
  缺省 false），`external_memory_search` 工具全员恒可用；prefetch 开关
  不影响工具面。
- **N4（身份键镜像单 agent 策略）**：`session_id` / `thread_id` 仅对
  `provider == "officeace_cloud"` 透传（thread_id 为 `pc-threads/{thread_id}`
  上报键）；其他 provider 一律 `"__default__"` / `None`——保证 provider 的
  tag/scope 行为不因挂载路径（单 agent vs team）漂移。
- **N5（单一真相源）**：外部 provider 选型（内置名 + 插件通道）只发生在
  `external_memory_builder.build_memory_provider`；单 agent 的
  `build_external_memory_rail` 与本 provider 都必须消费它，禁止复制选型逻辑。
- **N6（thread_id 覆盖写）**：`team_helpers.process_team_message_stream` 每轮
  把请求顶层 `thread_id` **覆盖写**进 `request_metadata["thread_id"]`
  （不信外部 metadata 同键值）；该键随 build-context seed 序列化，分布式
  teammate 进程经 `from_seed` 可读。
- **N7（团队角色策略）** 只由 `TeamScopedProviderFacade` 实现。agent-core 的
  `ExternalMemoryRail` 和 `MemoryProvider` 接口不承载团队角色语义。
- **N8（插件观测可选）** 仅在内层插件显式声明
  `supports_memory_observability = True` 时，Rail 才向 `initialize` 传入 `recorder`。
  观测能力不改变 N1 的挂载条件、N2/N3 的角色策略和 N4 的身份参数。

## 接口契约

### Rail provider（`agents/swarm/providers/external_memory.py`）

```
TEAM_EXTERNAL_MEMORY = "swarm.team_external_memory"

@harness_element(kind=ElementKind.RAIL, name=TEAM_EXTERNAL_MEMORY)
def _build_team_external_memory_rail(params: dict, ctx: SwarmBuildContext)
    -> ExternalMemoryRail | None
```

- 忽略 `params`，直接读取配置。leader 和 teammate 均将包装后的插件传给 Rail。
- 构造 `ExternalMemoryRail` 时沿用 `user_id`、`scope_id` 和 N4 的身份参数。
  单 Agent 和团队入口共用 `external_memory_builder.memory_recorder_kwargs`。
  当 Rail 构造函数显式接受 `recorder` 时，为该 Rail 创建一个 `TraceRecorder`。
  旧版 agent-core 省略此参数。构造前检查签名，构造失败时不重试。
  Rail 通过 agent-core 原生观测接口记录预取和同步，`TraceRecorder` 供插件补充业务事件及子 span。
  包装类和 Rail 共用同一实例。预取或同步被策略跳过时，包装类记录 `jiuwen.memory.skipped`，
  标明预取关闭、同步关闭、内部消息或缺少用户消息。插件未声明支持也能区分策略跳过与实际调用。
  此时 Rail 的 `returned` 仅表示包装方法返回。

### 配置面（`memory.external.team`，模板已声明）

| 键 | 默认 | 语义 |
|---|---|---|
| `enabled` | `true` | team 级总开关（false = 成员不挂，零残留） |
| `leader_sync` | `true` | leader 每轮对话上报 |
| `leader_prefetch` | `false` | leader prefetch 召回（默认关——召回质量待验证） |
| `member_prefetch` | `false` | teammate prefetch 召回 |

布尔解析容忍 `${VAR:-}` 注入的字符串（`_team_bool`：1/true/yes/on）。

### Facade（`team_provider_facade.TeamScopedProviderFacade`）

`(inner, *, allow_prefetch, allow_sync)`：**所有成员（含 leader）一律经 facade**——
leader 不再裸用 provider，因内部消息过滤需要覆盖 leader 路径（N2 修复）。
行为折叠：`allow_prefetch=False` → `prefetch` 返回 `""`；`allow_sync=False` →
`sync_turn` no-op；内部前缀分两类——team-inbound/team-event → sync 跳过 +
prefetch 返回 `""`；**收束前缀 → sync 替换 user_msg 为 `_last_human_query`
缓存后上报**（不跳过，N2 收束终态对）。`_last_human_query` 在
prefetch/sync 遇到真实用户文本时更新（每轮覆盖，防串扰）。
其余（name/is_available/initialize/get_tool_schemas/handle_tool_call/
system_prompt_block/shutdown/on_session_end）全部委托 inner。

`supports_memory_observability` 是只读属性，按
`getattr(inner, "supports_memory_observability", False) is True` 返回结果。
缺少声明、字符串 `"true"` 或整数 `1` 均不启用。Rail 在初始化时判断该属性，
包装类的 `initialize(**kwargs)` 原样转发参数。插件单独接收 `recorder`，不将它序列化到业务配置。

## 数据结构

| 数据 | 谁写 | 谁读 | 清理 |
|---|---|---|---|
| `request_metadata["thread_id"]` | `team_helpers` 每轮覆盖写 | 本 provider（构造 rail 时一次性读取） | 随 seed 生命周期，无需显式清理 |
| `TraceRecorder` 实例 | 构造 Rail 时创建 | Rail 初始化时交给已声明支持的插件 | 随 Rail 重建，不写入配置、seed 或 checkpoint |
| rail 实例（prefetch 缓存 / 熔断计数） | `ExternalMemoryRail` 自身 | 同左 | 成员 agent 销毁即弃；**已知差异**：team 成员随 spec 重建会重置熔断/缓存状态（单 agent 刻意跨热重载保留——team 场景轮次频率低，接受） |
| 成员 `DeepAgentSpec.rails` 中的 `RailSpec(type="swarm.team_external_memory")` | `config_specs` 名单烘焙 | `recover_from_session` 重建 | checkpoint 兼容：provider 模块 import 期注册（同 B_11 先例）；改名需按 `LEGACY_TEAM_SHARED_SKILL_LINK_REFRESH` 别名先例处理 |

## 执行路径全景

- **P1 装配**：relay chat.send（顶层 thread_id）→ `process_team_message_stream`
  写 `request_metadata["thread_id"]`（N6）→ `get_swarm_enriched_team_spec` →
  成员 `SwarmBuildContext`（seed 携带）→ AgentConfigurator 按
  `_COMMON_RAIL_NAMES`/`_CODE_RAIL_NAMES` 烘焙 `RailSpec` → provider 三道
  门控（N1）→ `build_memory_provider`（N5）→ 角色折叠 facade（N2/N3）→
  `memory_recorder_kwargs` 按构造签名注入 → `ExternalMemoryRail` 挂载。
- **P2 运行**（每个成员 DeepAgent 各自的 rail 实例）：
  `before_invoke` 首次初始化时按 N8 传参 → `before_model_call` prefetch（5s 超时，
  leader 和 teammate 各按对应开关）→ 工具 `external_memory_search` 按需 →
  `after_invoke` sync_turn（仅 leader 生效，串行 + 熔断在 rail 内）→
  `uninit` provider.shutdown。
- **P3 恢复**：checkpoint 内 RailSpec 名重建 → 注册表含
  `swarm.team_external_memory` → provider 按当时 config/seed 重新门控。

## 异常分支与退出路径

| 异常 | 语义 |
|---|---|
| 任一门控失败 | 返回 None，零残留，团队照常（fail-open） |
| 构造签名检查或 `TraceRecorder` 初始化失败 | 记录警告，省略 `recorder` 后正常构造 Rail。支持该参数的 Rail 默认使用 `NoopRecorder` |
| `ExternalMemoryRail` import / 构造失败 | warning + None（fail-open） |
| prefetch 超时 / 异常 | rail 既有降级：跳过注入仅 warning |
| sync_turn 失败 | rail 既有熔断：连续 5 次失败冷却 120s |
| thread_id 缺失 | PC provider 既有分支：sync 静默跳过，检索/prefetch 不受影响 |
| 心跳 / cron 轮 | rail 既有 `_is_background_run`：不上报 |

## 边界 case 清单

| 场景 | 现行为 | 风险 | 测试覆盖 |
|---|---|---|---|
| `memory.engine=none`（记忆总开关关） | N1 门控 → None | 无 | test_provider_returns_none_when_external_memory_disabled |
| `memory.external.team.enabled=false` | None（灰度回退开关） | 无 | test_provider_returns_none_when_team_section_disabled |
| 凭据缺失 / provider 构造失败 | None（零残留） | 无 | test_provider_returns_none_when_builder_yields_no_provider |
| teammate 误上报任务文本 | N2 facade 拦截 | 无 | test_member_mount_folds_sync_and_prefetch |
| `leader_sync=false` 的 leader | facade 折叠（不报） | 上报中断属配置意图 | test_leader_sync_disabled_folds_facade |
| `member_prefetch=true` | facade 委托 prefetch，sync 仍关 | 外呼随成员数放大（配置者自担） | test_member_prefetch_enabled_delegates_prefetch |
| 非 officeace provider | session/thread 键不透传（N4） | 无 | test_thread_id_forwarded_only_for_officeace |
| 插件显式支持观测 | 透传同一实例（N8） | 包装类漏传能力声明 | test_team_rail_passes_recorder_through_facade |
| 旧插件或非布尔声明 | `initialize` 不接收 `recorder` | 配置序列化失败 | test_facade_only_forwards_explicit_observability_opt_in、test_facade_delegates_tool_face_and_lifecycle |
| 观测初始化异常 | 仍挂载记忆插件 | 记忆功能被误关 | test_broken_recorder_does_not_disable_memory |
| `both` 引擎 + team 本地记忆开 | 双轨并存：工具名不冲突（memory_search vs external_memory_search） | 成员提示 token 变大 | 已知接受，feature 记录；无专门用例 |
| 分布式 teammate 进程 | thread_id 随 seed 传递（N6） | teammate 进程 env 凭据可见性待联调 | M3 联调项（feature 遗留） |

## 修改检查单

- 改 `_COMMON_RAIL_NAMES`/`_CODE_RAIL_NAMES` → 必查 `test_swarm_assembly`
  名单计数与 `tests/agents/swarm/test_team_external_memory_rail.py` 投影。
- 改 `build_memory_provider` 签名/选型 → 必同步单 agent
  `build_external_memory_rail` 与本 provider 两个消费方（N5）。
- 改 Recorder 注入时，核对单 Agent、leader 和 teammate 的初始化参数，覆盖旧版
  Rail 和缺少能力声明的插件（N8）。同步运行 `tests/unit_tests/agentserver/memory/test_external_memory_builder.py`
  和 `tests/agents/swarm/test_team_external_memory_rail.py`。
- 改 `memory.external.team` 键名 → 模板 + `_team_bool` 解析 + config.yaml
  用户 override 清理语义（`merge_template_with_override` 删模板不存在字段）。
- 改 team_helpers 的 request_metadata 写入位置 → 必核对
  `to_seed/from_seed` 序列化与 image_files 覆盖写先例的一致性。

## 与其它 spec 的关系

- B_11（`bugfix/B_11_team-office-ace-user-profile-rail.md`）：成员级 rail
  provider 的装配先例与「adapter `_instance` 挂载不覆盖 team」的根因结论，
  本 spec 的 P1 路径与其同构。
- agent-core `ExternalMemoryRail` 的运行期契约（5s prefetch / 串行 sync /
  熔断）不在本仓 spec 展开——本 spec 只约束"挂到成员上"的装配层行为。
- server/runtime 域 [[S_01]] cache_key 不受影响（本 rail 是成员 spec 内的
  RailSpec，不是新的装配分支）。
