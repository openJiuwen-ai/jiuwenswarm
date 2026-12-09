# Team 成员外部记忆挂载（swarm.team_external_memory）实施与决策归档

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-03 |
| 范围 | `agents/swarm/providers/external_memory.py`（新）、`agents/harness/common/memory/team_provider_facade.py`（新）、`external_memory_builder.py`、`external_memory_config.py`、`agents/swarm/{registry,config_specs}.py`、`resources/config.yaml`、`server/runtime/agent_adapter/team_helpers.py`、`tests/agents/swarm/` |
| 关联 spec | [S_27_team-external-memory-rail.md](../specs/S_27_team-external-memory-rail.md) |
| 关联设计叙事 | 无（上游设计为仓外设计文档《team模式支持memory provider.md》，方案 A / 路线 ①） |
| 测试基线 | 见「实际执行与证据」 |

## 关联依据

- spec：S_27（本次新建，memory 域首份 spec）——装配契约、不变量 N1–N7、边界 case 清单。
- 实际实施范围：M1+M2 全量（rail provider + facade + builder 抽取 + 名单/注册 + 配置面 +
  thread_id 透传 + 单测/装配投影测试）；M3 中的 checkpoint 恢复用例与分布式/真机联调未做（见遗留）。
- 未落地部分：团队共享记忆（TEAM_MEMORY.md）外部化（Phase 2 / 路线 ② 范畴）；云端部署的
  relay 统一上报链路补齐（单 agent 也未接线，另行立项）。

## 决策归属与关系

- 新决定。B_11（`bugfix/B_11_team-office-ace-user-profile-rail.md`）的"成员级 rail 走
  swarm provider 名单、勿只挂 adapter `_instance`"根因结论继续有效，本次是其正向应用。
- agent-core 的 `ExternalMemoryRail` / `MemoryProvider` 运行期契约不受影响（零改动）。

## 实际实现与开发决策

1. **provider**（`agents/swarm/providers/external_memory.py`）：`swarm.team_external_memory`
   `harness_element`，三道门控（全局 `is_external_memory_enabled` → team 级
   `is_team_external_memory_enabled` → `build_memory_provider` 构造成功），任一失败返回
   `None` 零残留。身份键镜像单 agent builder 策略（N4）：`session_id`/`thread_id` 仅对
   `officeace_cloud` 透传。**开发中修正**：thread_id 取 `AgentRequest.thread_id` 顶层属性
   （设计稿误写为 params 内字段，核实 `common/schema/agent.py:77` 后修正）。
2. **角色折叠**：设计稿写为两个 facade 类，实际合并为单一
   `TeamScopedProviderFacade(inner, *, allow_prefetch, allow_sync)`——双开关表达全部组合
    (member戡sync 恒关、prefetch 受 member_prefetch 门控；leader：sync 受 leader_sync
    门控、prefetch 受 leader_prefetch 门控），语义等价且少一个类。
   facade 直用原生 provider），语义等价且少一个类。
3. **builder 抽取**：`build_memory_provider(config, session_id)` 成为 provider 选型单一真相源
   （N5）；`build_external_memory_rail` 保持原签名与行为（单 agent 调用方零感知），仅委托选型。
4. **thread_id 透传**（team_helpers）：在 `request_metadata` 构建处**覆盖写**（不信外部
   metadata 同键，对齐图片清单先例），随 build-context seed 序列化覆盖分布式 teammate 进程。
5. **配置面**：`memory.external.team` 四键（enabled/leader_sync/leader_prefetch/member_prefetch），布尔解析
   用 `_team_bool` 容忍 `${VAR:-}` 注入的字符串（自我检视发现并修正）。
6. **门控与 team 本地记忆正交**：不改 `_strip_memory_rails_from_deep_agent`；`both` 引擎下
   双轨并存（工具名不冲突）。

## 与设计的偏差

| 原方案 | 实际做法 | 原因及影响 |
|---|---|---|
| 两个 facade 类（MemberReadOnly + NoSync） | 单一 `TeamScopedProviderFacade` 双开关 | 组合封闭、少一份重复委托代码；行为与 S_27 N2/N3 等价 |
| thread_id 取自 `request.params` | 取 `request.thread_id` 顶层属性 | 核实 `AgentRequest.thread_id: str \| None` 后修正，params 内无此键 |
| 测试含 checkpoint 恢复用例（M3） | 未写 | 见遗留表；`recover_from_session` 依赖 provider import 期注册（同 B_11 先例），风险低但未验证 |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-03 / 新 rail 单测（门控、角色折叠、身份键、facade 契约） | feat 分支 `feat/team-external-memory-dev-stable`（base origin/dev-stable 1e5fbc84e8），.venv Python 3.13.13 | `python -m pytest tests/agents/swarm/test_team_external_memory_rail.py -o addopts="--asyncio-mode=auto" -q` | 通过（14 例） | 无 |
| 2026-12-03 / 成员规格投影与名单计数 | 同上 | `python -m pytest tests/agents/swarm/test_swarm_assembly.py tests/agents/swarm/test_office_ace_user_profile_member_rail.py -o addopts="--asyncio-mode=auto" -q` | 通过 | 无 |
| 2026-12-03 / 单 agent 路径零回归（builder 重构消费方）+ team_helpers + config 模板 | 同上 | `python -m pytest tests/unit_tests/agentserver/memory/test_external_memory_builder.py tests/unit_tests/agentserver/test_flash_external_memory_integration.py tests/unit_tests/agentserver/test_team_helpers.py tests/unit_tests/test_resource_config.py -o addopts="--asyncio-mode=auto" -q` | 通过（174 例） | 无 |
| 2026-12-03 / 全 swarm 目录回归 | 同上 | `python -m pytest tests/agents/swarm/ -o addopts="--asyncio-mode=auto" -q` | 318 passed / 3 failed | 3 个失败为 `test_named_member_skills` 软链路径断言，**stash 隔离复验确认 origin/dev-stable 无本改动时原样失败**——预存在问题，与本特性无关 |

### 可见行为、副作用与证据有效范围

- 证据均为单元/装配级（mock provider + 直调 provider 函数），未做真机记忆云联调——
  leader `sync_turn` 落 `pc-threads/{thread_id}/messages`、成员检索命中属于 M3 联调范围。
- `build_member_capability_specs` 投影（team/code.team/team.plan 三档含新 rail 名）为
  装配级直接断言，可作为行为基线。
- 环境注记：本地 .venv 的 Pillow 安装损坏（缺失纯 Python 模块），经镜像重装 + 缓存
  外科修复后测试可跑；与本特性代码无关。

## 验证结论

- 已证明范围：门控链零残留、角色折叠契约（member 不上报/默认不召回、leader 默认全开、
  leader_sync=false 折叠）、身份键 officeace-only 透传、名单投影三档覆盖、单 agent
  builder 行为等价（既有 174 例回归）。
- 未覆盖或未通过的承诺：checkpoint 恢复、分布式 seed 传递、`both` 引擎 token 预算、
  真机记忆云上报/检索（M3 范围）。
- 可支持的交付判断：M1+M2 交付成立；上线灰度前需补 M3 联调（P3：relay thread_id
  端到端核对 + 记忆云联调）。

## 覆盖与资料同步

- 已盘点/理解/检视/验证：本次 9 个代码文件 + 2 个测试文件全部经 diff 级自我检视；
  测试证据如上表。
- 资料同步：新建 S_27 spec（memory 域首份）；本 feature；config.yaml 模板注释。
  `agents/harness/AGENTS.md` 的 specs 索引未列 S_27——按该域约定索引由维护者随
  归档域更新，本次不改其"已归档域"清单（memory 域是否纳入声明由域 owner 决策）。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| checkpoint 恢复未写专测 | 范围取舍（M3） | `recover_from_session` 依赖 import 期注册，同 B_11 先例风险低 | 补 `recover_from_session` 含 `swarm.team_external_memory` spec 的重建用例 |
| 分布式 teammate seed / 凭据可见性 | 未验证（M3 联调） | `to_seed/from_seed` 已序列化 `request_metadata`，设计上覆盖；未实证 | 分布式双进程环境联调：teammate 进程读 thread_id + `AGENTARTS_MEMORY_*` |
| `both` 引擎成员 prompt token 变大 | 观察项 | 画像段+本地记忆段+prefetch 段并存；无预算告警先例 | 联调期观测成员 system prompt 体量 |
| team 轮"无 thread_id"时 leader sync 静默跳过 | 设计语义（PC provider 既有分支） | 检索/prefetch 不受影响，仅该轮不上报 | 联调确认 relay team chat.send 顶层恒带 thread_id |
| `test_named_member_skills` 3 个预存在失败 | 非本特性引入（stash 隔离已证明） | 不阻塞本特性合入 | 另行立项修复软链路径断言 |

## 实施演进与修订

### 2026-12-04 N2 修复：平台内部消息驱动的 leader invoke 不应上报

- 原结论与适用范围：N2 原始设计假设"leader after_invoke = 一个用户轮"，即 leader 的每次 invoke 对应一条真实用户消息。
- 新证据与原因：实机联调发现 team 内部协调消息（成员汇报 `<team-inbound>`、任务板 `<team-event>`、思辨收束提示）也以 user 角色驱动 leader invoke，rail 的 `_resolve_user_text_for_memory` 把它们解析为"用户消息"上报——一个用户轮实际产生了 2-3 条 sync_turn，且内部协调文本被当作用户消息污染记忆云（session `officeclaw_1a240156f30`，16:08:20 成员汇报轮、16:08:37 收束提示轮两笔均为错取）。
- 最终变化：`TeamScopedProviderFacade` 增加内部前缀过滤（`_TEAM_INTERNAL_QUERY_PREFIXES` 四个前缀，覆盖 cn/en 双语收束提示），**leader 也一律经 facade**（原实现 leader 裸用 provider）——sync 跳过 + prefetch 返回空，双向过滤。真实用户轮不受影响。
- 旧结论的效力：N2 不变量"每用户轮恰 1 条上报"继续有效；实现路径从"leader 裸 provider + 成员 facade"修正为"全员 facade"。
- 影响与同步：S_27 N2/Facade 节已修订；测试新增 4+2 用例（内部消息过滤 × 4 前缀参数化 + 成员 facade 过滤确认 + leader 现经 facade 断言更新）。175 例全通过。
- 验证：单测全绿；待下一次实机联调回归确认（预期每用户轮恰 1 条 `sync_turn ok`，内部轮出现 `[TeamExternalMemory] sync_turn skipped` 日志）。

### 2026-12-07 收束轮最终汇总不丢弃——替换 user_msg 为缓存用户文本后上报（dcd181e56b）

- 原结论与适用范围：N2 第一阶段修复（e4e32d4991）将收束提示归入内部前缀整体跳过——导致收束 invoke 的 assistant_msg（leader 最终汇总，本轮对话的真正回答）被连带丢弃，记忆云丢失最有价值的内容。
- 新证据与原因：实机联调（session 1a24e3880c3）确认：辩论轮收束 invoke 产出最终汇总，用户期望该内容进记忆云；S_27 N2 "最多 1 条"口径与辩论轮实际需要 2 条（中间 + 终态）矛盾。
- 最终变化：facade 增加 `is_debate_finalization` 分支——收束前缀命中时不跳过，用 `_last_human_query` 缓存（prefetch/sync 真实用户文本时更新，每轮覆盖防串扰）替换收束提示文本后上报 `(用户消息, 最终汇总)`。其他内部消息（team-inbound / team-event）仍整体跳过。N2 口径修订为"辩论轮 2 条、简单轮 1 条"。
- 旧结论的效力：N2 不变量核心（sync 仅 leader、成员不上报、内部消息不上报）继续有效；上报计数口径从"最多 1 条"修正为"辩论轮 2 条（中间+终态）、简单轮 1 条"。
- 影响与同步：S_27 N2/Facade 契约段已修订（2026-12-07）；测试新增 3 用例（收束替换 / 空缓存防御 / 串扰防范）。148 例全通过。
- 验证：实机联调（session 1a24e3880c3，3 轮含 2 辩论轮 + 1 简单轮）：R1 收束 sync (23 chars 用户文本, 727 chars 最终汇总)、R2 收束 sync (18 chars 用户文本, 708 chars 最终汇总)、串扰防范（R2 取到本轮文本非 R1 的）。2 条 finalization sync 日志、33 条成员抑制、42 条 prefetch skip，全部符合预期。

### 2026-12-08 leader prefetch 改为 config 开关、默认关

- 原结论与适用范围：原设计 leader prefetch 恒开（`allow_prefetch = is_leader or member_prefetch`），leader 每轮自动召回注入。
- 新证据与原因：实机联调发现 prefetch 召回的 10 条中大量低相关内容（默认无 top_k/min_score 过滤），且跨团队记忆污染（云端记忆无 team scope，软件团队的成员名泄漏到研究团队上下文导致 create_task 误指派）。
- 最终变化：新增 `leader_prefetch` config 键（默认 false），与 `member_prefetch` 同为独立开关——prefetch 全员默认关，仅保留 `external_memory_search` 按需工具调用。S_27 N3 同步修订。
- 收束替换路径影响：`_last_human_query` 缓存改从 sync_turn 路径填充（prefetch 关时缓存仍可正确更新），收束替换/串扰防范行为不变（测试已更新验证）。
- 验证：148 例全通过。