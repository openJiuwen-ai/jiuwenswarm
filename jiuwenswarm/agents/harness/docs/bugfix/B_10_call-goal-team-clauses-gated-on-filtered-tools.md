# B_10 — call_goal 团队条款按 ProgressiveToolRail 过滤前全量集门控，团队场景残留幽灵工具引导

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_10 / call-goal-team-clauses-gated-on-filtered-tools |
| 关联模块 | `jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`、`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py` |
| 修复日期 | 2026-11-30 |
| 关联 spec | 无（rail 注册序与 call_goal 注入门控不在已归档 spec 域内） |
| 关联测试 | `tests/unit_tests/agents/harness/common/rails/test_stream_event_call_goal_gating.py` |
| 配套修复 | trace 回流治理线：relay-claw MR 6450（claw_version 契约，见 B_11）；agent-core context 三键扩容 128000→131072 |

## 复现场景

团队模式（member / teammate 场景）下 ProgressToolRail 按 disabled_tools /
lazy load 策略过滤 `ctx.inputs.tools` 后，可见工具集里没有任何团队工具
（spawn_teammate / send_message / build_team 均被过滤），但系统提示里仍出现
「团队工具也必须填 `call_goal`」条款，点名引导模型调用 `spawn_teammate` /
`send_message` / `build_team`——trace 回流里「未声明但被调用」的幽灵工具
调用主要来源之一：模型按条款点名尝试调用，而该工具不在本轮 function
definitions 里，轻则调用失败浪费轮次，重则模型以错误格式硬造参数。

## 根因

三条缺陷叠加，缺一不会复现：

1. **同 priority 注册序在前（interface_deep.py rail_infos 字面量表）**：
   ProgressiveToolRail 与 StreamEventRail 均 `priority = 80`
   （`progressive_tool_rail.py:265` / `stream_event_rail.py:435`）。rail 按
   priority 降序执行、同值按注册序保序
   （agent-core `openjiuwen/harness/rails/builder.py:107` stable sort）；注册表
   里 `_stream_event_rail` 排在 `_progressive_tool_rail` 之前，故同轮
   before_model_call 钩子先跑 StreamEventRail、后跑 ProgressiveToolRail。
2. **门控源错位**：`_ensure_tool_call_goal_prompt` 在 before_model_call 读
   `ctx.inputs.tools` 判断团队工具是否在场；而 ProgressiveToolRail 的
   before_model_call 才把过滤后可见集写回 `ctx.inputs.tools`
   （`progressive_tool_rail.py:1199/1204`）。注册序 stream 在前时，门控读到
   的是**过滤前全量集**——门控集合 ≠ 该轮送入 LLM 的可见集合。
3. **空集豁免误判**：原门控以 `if not tool_names: 保守注入全量条款` 兜底。
   该豁免本意是「ctx / inputs.tools 读不到 → 工具面未知 → 维持旧行为」，
   但过滤后真实空集（可见工具 0 个）同样命中 `not tool_names`，被误判为
   「工具面未知」而注入全量团队条款——正是团队场景幽灵引导的直接来源。

## 修复口径

- **调注册序不动 priority**（`interface_deep.py` rail_infos 表）：把
  `_progressive_tool_rail` 移到 `_stream_event_rail` 之前注册。不改
  priority 的原因：81 已被 deepresearch_execution_rail 占用、82 被
  tool_result_normalize + multimodal_image 占用，抬 progressive 的数值会牵动
  与这两组的相对序；调注册序只影响同 80 组内 stream/progressive 两者的相对
  顺序，语义即「progressive 先过滤写回、stream 再按可见集门控」。flash 复用
  deep 的 rail 表（`_FLASH_RAIL_KEEP` 白名单不改变注册序），同一修复自动生效。
- **空集豁免改为工具面已知性判定**（`_ensure_tool_call_goal_prompt`）：
  `tools_known = isinstance(tools_field, list)`——ProgressiveToolRail 写回的
  恒为 list，读不到 / 非 list 才算「工具面未知」，保留保守注入维持旧行为；
  已知空集不再命中豁免，不注入团队条款。
- **逐工具点名门控**：注入条款内的具体条目（spawn_member / spawn_teammate /
  send_message / build_team）逐一比对过滤后可见集，只点名本轮真实可见的
  工具；工具面未知的保守回退也只点名 spawn_teammate——spawn_member 在两仓
  均无注册（团队模式真名为 spawn_teammate），回退分支不再注入未注册名，
  与去幽灵目标一致（审查收口）。基础 call_goal 条款（填参数 `call_goal`
  的通用要求）不受团队门控影响，按原逻辑注入。
- **注册序契约显式校验**（审查收口）：调注册序的依赖原本只写在注释里，
  priority 或注册序被改动会让门控静默读到过滤前全量集。新增模块级
  `_validate_call_goal_rail_contract`（`interface_deep.py`），在装配期
  显式校验 progressive 先于 stream（priority 降序 + 同值保序），错序即
  RuntimeError fail fast；单侧缺席（如 progressive 构建失败被跳过）无从
  谈错序，放行。
  - 校验调用归属（评审 2026-11-30 Must Fix 收口）：校验挂在
    `_build_agent_rails` 末尾而非共用的 `_instantiate_rails`——code 适配器
    重写 `_build_agent_rails` 自建 rail_infos（`_stream_event_rail` 固定
    前段注册、`_progressive_tool_rail` 仅 normal/plan 末尾追加），注册序
    与本契约相反，但 code 模式工具面无团队工具（spawn_teammate /
    build_team 仅团队装配注册），门控 team_tools_present 恒 False、不受
    progressive 执行序影响；校验挂共用层会让 code normal/plan 装配直接
    RuntimeError。flash 经 `_instantiate_rails` 覆写装配后仍回到
    `_build_agent_rails`，契约保护不丢。同文件追加 3 用例锁调用点归属
    （code 装配不触发校验 / deep 装配必触发一次 / 校验调用不得回到
    共用 `_instantiate_rails`，防 CI 桩测漏拦）。

## 验证

- **新增测试**（`test_stream_event_call_goal_gating.py`，门控行为专属文件，
  4 用例）：
  - `test_known_empty_tool_face_does_not_inject_team_clauses`：过滤后空集
    （已知空面）不注入团队条款——直接覆盖根因 3。
  - `test_filtered_face_without_team_tools_does_not_inject_team_clauses`：
    可见集只有非团队工具（bash）不注入。
  - `test_visible_team_tools_inject_team_clauses`：可见集确有 spawn_teammate
    时正常注入，正向行为不回归。
  - `test_unknown_tool_face_fallback_names_only_spawn_teammate`：工具面
    未知（inputs.tools 读不到 None）保守注入，且回退只点名 spawn_teammate、
    不注入未注册的 spawn_member（审查收口）。
- **注册序契约用例**（同文件追加 4 例，锁 `_validate_call_goal_rail_contract`
  校验器自身行为）：正序（progressive 注册在前）放行；逆序（stream 注册在
  前）RuntimeError；stream priority 抬到 81（与 deepresearch_execution_rail
  同级会插队）RuntimeError；单侧缺席（progressive 构建失败被跳过等）放行
  不报错。
- **回归**：`test_stream_event_call_goal_gating.py` 8 passed（4 门控 + 4 契约）
  + rail 装配回归（`test_deep_adapter_rail_build_timing.py` /
  `test_agentserver_modes.py` / `test_excluded_spawn_tools.py` /
  `test_officeclaw_team_recovery.py`）合计 179 passed / 0 failed（.venv），
  契约校验未误伤冷启动 / 热重载 / 团队模式装配。

## 防错教训

- **同 priority 的 rail 注册序是行为契约**：两个 rail 在同一钩子（before_model_
  call）上存在「写回→读取」数据流依赖时，注册序决定谁读到什么；这类隐式
  依赖不能只写在注释里——已由装配期显式校验（`_validate_call_goal_rail_
  contract`）+ 回归测试双锁，调序或改 priority 都会 fail fast 而非静默破裂。
- **门控集合必须等于真实可见集合**：以 `ctx.inputs.tools` 做门控源的前提是
  「本轮所有过滤/写回都已完成」；否则门控的是「名义工具面」而非「实际
  工具面」，等于把系统提示条款写在了与 function definitions 不一致的集合上。
- **「空集」与「未知」是两个语义**：`if not tool_names` 把合法空集吞进未知
  兜底；判空兜底必须区分「读不到（未知）」与「读到空（已知为空）」，
  `isinstance(x, list)` 是这里最便宜的区分手段。

## 遗留与后续

- officeClaw 线上部署同步 harness 侧两个文件后自然恢复；不依赖数据迁移。
- 团队场景线上验证：观察 trace 回流里「未声明但被调用」的 spawn_teammate /
  send_message 样本是否随本修复归零（结合 claw_version 维度可区分版本，
  见 B_11）。
- agent-core 若未来把 rail 执行序文档化（priority + 注册序语义），本条的
  注册序依赖应回写到 rail 契约说明，避免后续调表再次踩序。
