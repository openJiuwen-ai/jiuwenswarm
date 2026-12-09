# Adapter 装配、配置与热重载

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_08 / adapter-assembly-and-config |
| 关联模块 | interface_deep.py / interface_code.py / interface_flash.py |
| 最近一次修订日期 | 2026-12-04 |
| 关联 feature | [[F_01]] |

## 范围 / 边界

- **管**：各 adapter 如何构建 progressive/disabled rails、config 键、subagent lazy 门控、热重载、flash 特例、team/code 路径差异（以 deep 为基准描述）。
- **不管**：AgentManager 选型逻辑全貌（见 server runtime specs）。

## 配置键（react 段）

| 键 | 用途 |
|---|---|
| `tool_lazy_load.enabled` | 控制 lazy 过滤是否生效；false 时 rail 仍可挂载以保留 skill-gated 直接可见（skill-gate-only）；仅 subagent profile 在 `subagents.enabled=false` 时返回 None |
| `tool_lazy_load.eager_tools` | eager 桶；缺省时使用代码默认名单，包含 `send_file_to_user`，与出厂配置的默认交付工具披露一致。显式名单仍整表替换（meta-tools 仍强制存在；pinned 追加在 eager + floor + active skill-gated 之后） |
| `tool_lazy_load.protected_eager_tools` | 注册即可见 floor（BUG20261117410859）：名单内已注册、未 disabled、未声明 `required_skill` 的工具懒加载不裁剪；优先于 eager 交集；缺省/None/malformed → 代码默认名单（`resolve_protected_eager_tools`），显式 `[]` → 关闭；主 / subagent（`deep/progressive_tools.py`）与 team 成员（`team_progressive.py`）共用同一解析 |
| `tool_lazy_load.enable_for_models` | 模型名子串白名单、大小写不敏感；空 = 全部模型启用 lazy |
| `tool_lazy_load.subagents.enabled` 等 | 子代理 lazy（`is_subagent_tool_lazy_load_enabled`） |
| `disabled_tools` | DisabledToolsRail + progressive 种子列表 |

解析辅助：`resolve_string_or_list_config`（disabled_tools）；malformed disabled 时 progressive 构建可忽略并 log（`agent_adapter/deep/progressive_tools.py`）。

## 装配入口

| Adapter | Progressive | Disabled | 备注 |
|---|---|---|---|
| **interface_deep** | `_build_progressive_tool_rail(config)` → `build_progressive_tool_rail_from_config`（`deep/progressive_tools.py`） | `_build_disabled_tools_rail(config)`（`deep/adapter_statics.py`） | 主产品路径；热重载重建 rail |
| **interface_code** | 同族构建；仅 normal / plan 模式构建，`_CODE_EAGER_TOOLS` 固定追加（`lsp`、`coding_memory_*`、`switch_mode`、`enter_plan_mode`、`exit_plan_mode`），不受 `eager_tools` 配置裁剪 | 同族 | `test_code_adapter_progressive_tools.py` |
| **interface_flash** | override `_build_progressive_tool_rail`：合并 flash eager 整表；`_progressive_tool_rail` 在 `_FLASH_RAIL_KEEP` | `_disabled_tools_rail` 由 `_PROFILE_PROTECTED_RAILS` 强制保护、不在 `_FLASH_RAIL_KEEP` | `tool_lazy_load` 深合并对 list 为**替换** |
| **team 宿主** | 仍走 deep `_build_progressive_tool_rail`，只裁宿主工具表 | 继承父 agent disabled 语义 | 六名成员请求不经宿主 rail |
| **team 成员** | `swarm.team_progressive_tool`（`providers/team_progressive.py`）由 `config_specs` 挂到 chat / code.team / team.plan | `swarm.disabled_tools` | **不读** yaml `eager_tools`；角色常驻名单为代码常量；`code.team` / `team.plan` 额外常驻 `switch_mode` / `enter_plan_mode` / `exit_plan_mode`（防 `invoke_tool` 绕过 CodeConfirm / plan 守卫） |

## 不变量

- **N1（单 agent 构建集中）**：宿主 / 单 agent progressive 参数（agent_id、agent_card_id、enable_for_models、disabled_tools、protected_eager_tools）在 `build_progressive_tool_rail_from_config`（`agent_adapter/deep/progressive_tools.py`）集中注入——勿在 adapter 第二处重复解析 yaml `eager_tools` / `protected_eager_tools`。
- **N1b（团队成员独立构建）**：团队成员 progressive **不得**复用 yaml `react.tool_lazy_load.eager_tools`（缺 `send_message` / 任务板）。角色名单在 `team_progressive.py` 常量；仅复用 `enabled` / `enable_for_models` / `protected_eager_tools`（floor 主 / subagent / team 共用 `resolve_protected_eager_tools`）/ TTSE / general-purpose 门控与 `_ttse_consult_should_be_eager`。
- **N2（热重载重建式）**：progressive / disabled 均**重建**——旧 rail 进 `rails_to_unregister`，其 `uninit()` 回滚（disabled 重新注册 `_removed_cards`）；新 rail `init()` 按新名单重新挂载。adapter 不调用 `DisabledToolsRail.update_config`。
- **N3（flash eager 替换语义）**：flash 配置对 `eager_tools` 是**整表替换**而非 append——产品 intentional；改 flash 默认须跑 flash 相关测试。
- **N4（AGENT_RELOAD_CONFIG）**：ops 热重载路径须同时刷新 progressive + disabled（`test_progressive_rail_reload.py`）。
- **N5（日志契约）**：构建 progressive 时 log agent_id / enable_for_models / disabled_tools（字段名稳定，便于排障）。
- **N6（成员 meta-tool 会话隔离）**：成员 `agent_card_id` 必须为 `{member_card}_s_{session}`；空 id 会在 `init` 退回共享 `AgentCard.id`，并发成员串 pin。

## 执行路径

### P1：Deep agent 首次创建

```
JiuWenSwarmDeepAdapter.create / rebuild harness
  → read react from config cache
  → disabled_tools_rail = _build_disabled_tools_rail（deep/adapter_statics.py）
  → progressive_tool_rail = build_progressive_tool_rail_from_config（deep/progressive_tools.py；主 agent 总会挂载）
  → register rails on DeepAgent
```

### P2：Config 热重载

```
AGENT_RELOAD_CONFIG / sync config
  → progressive / disabled 均重建：旧 rail unregister 触发 uninit 回滚，新 rail 重新挂载
  → 同步 progressive eager / office_claw bindings 与 DisabledToolsRail 新名单
```

### P3：Team 成员装配

```
build_member_capability_specs（team | code.team | team.plan）
  → RailSpec(swarm.team_progressive_tool)
  → team_progressive._build_team_progressive_tool_rail(SwarmBuildContext)
  → ProgressiveToolRail(eager=角色常量 ± ttse_consult ± task_tool,
                        protected_eager_tools=resolve_protected_eager_tools(lazy_cfg),
                        agent_card_id=成员会话键)
```

## 测试地图（swarm）

| 文件 | 覆盖 |
|---|---|
| `test_code_adapter_progressive_tools.py` | code adapter progressive |
| `test_progressive_rail_reload.py` | 热重载 |
| `test_progressive_tool_rail_stale_id.py` | tool id / invoke 代理 |
| `test_progressive_prefix_cache_stability.py` | prefix cache |
| `test_progressive_protected_eager_tools.py` | 注册即可见 floor（protected_eager_tools）语义 / 排序 / 探测链路 |
| `test_progressive_deepresearch_context.py` | deepresearch 绑定 |
| `test_progressive_disabled_tools_filter.py` | disabled ∩ progressive |
| `test_skill_required_tool_visibility.py` | required_skill |
| `test_progressive_recall_tool_visibility.py` | schema-pinned（recall_compressed_context）可见性与排除 |
| `rails/test_progressive_tool_inherit_flag.py` | inherit_to_subagents |
| `test_disabled_tools_rail.py` | DisabledToolsRail |
| `tests/unit_tests/agents/swarm/test_team_progressive.py` | 团队角色名单 / 成员 card id / MCP 钉选 |

## 修改检查单

- 新 adapter 形态（如 future interface_*）→ 必须显式决定 progressive/disabled 是否装配
- 改 config 键名 → 迁移文档 + 全链 grep + 单测
- 改 rail 注册顺序 → 对照 priority（disabled 1, resilience 70, progressive 80, mcp 95）

## 与其它 spec 的关系

- [[S_01]] 边界
- [[S_04]] [[S_05]] 行为来源
- server runtime agent_adapter（server 模块文档）
