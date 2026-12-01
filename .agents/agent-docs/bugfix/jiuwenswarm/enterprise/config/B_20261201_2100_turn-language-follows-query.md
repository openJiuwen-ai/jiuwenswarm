---
id: B_20261201_2100_turn-language-follows-query
title: 会话语言跟随请求 query，界面语言只控制界面
type: B
author: whds5279
author_email: 2755136018@qq.com
designs: []
design_note: 无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。
modules:
  - jiuwenswarm/enterprise/config
  - jiuwenswarm/common/i18n
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/agents/harness/team
files:
  - jiuwenswarm/common/i18n/translate.py
  - jiuwenswarm/common/i18n/__init__.py
  - jiuwenswarm/common/schema/chat_send.py
  - jiuwenswarm/enterprise/config/preferred_language.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/request_context.py
  - jiuwenswarm/server/runtime/agent_adapter/user_turn.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/agents/harness/team/config_loader.py
  - tests/unit_tests/agentserver/test_request_language_context.py
  - tests/unit_tests/agentserver/test_team_config_loader.py
  - tests/unit_tests/agentserver/test_team_helpers.py
  - tests/unit_tests/common/test_i18n_translate.py
  - tests/unit_tests/common/test_i18n_language_defaults.py
  - tests/unit_tests/enterprise/test_preferred_language_memo.py
  - tests/unit_tests/server/test_user_turn.py
---

# 会话语言跟随请求 query，界面语言只控制界面

## 现象与影响

Issue #7491：英文 query 执行中文 swarmflow 流程时，同一轮对话里并存
「英文用户消息 → 中文引导句 → 中文工具旁白 → 中文进度 → 英文正文」。

受影响的不止企业版单 Agent：团队与 design 路径共用同一条语言决议链，同样混排。

## 关联设计与当前契约

无独立设计文档。相关契约：

- 语言偏好以 `jiuwenswarm.enterprise.config.preferred_language` 为准（memo / DB / yaml）；
- 用户回合信封语言沿用 `UserTurn` 的 `match` 契约（与 content 同语）；
- 系统类回合（cron / heartbeat / 跨会话）没有用户原文，信封语言跟配置偏好。

本修复不改变上述信封契约，只修正「由谁决定 `UserTurn.language` 与框架文案语言」。

## 根因与修复决策

**一句话**：`ui_language` 同时驱动「框架文案」与「模型输出」两条轨道，且 team 路径与
单 agent 路径各有一套决议，二者互相矛盾。

修复决策（可复用契约）：

1. **单一回合语言**：`resolve_turn_language()` 统一为
   显式 `preferred_response_language` > query 语言检测 > 偏好链。
   `ui_language` 只控制 Web 界面，不再参与会话语言决策。
2. **query 检测收窄**：`detect_query_language()` 按「CJK 字符 / ASCII 字母」占比判定，
   ≥25% 判 `zh`，否则含 ASCII 字母判 `en`；纯符号 / 数字 / 空返回 `None` 回退偏好链。
   阈值取 25% 是因为英文 query 常夹带中文流程名、产品名与 `run_id`；
   覆盖范围刻意只含基本区 `U+4E00–U+9FFF` 与 ASCII 字母，假名 / 谚文 / 西里尔 /
   带音标拉丁不计入，避免硬映射。
3. **系统类回合独立**：`UserTurn` 新增 `system_language`，系统通道信封用它，
   取 `configured_preferred_language()`（独立 ContextVar，不被回合语言覆盖）。
   否则 cron 这类无用户原文的回合会被当成「跟随本轮检测值」。
4. **团队语言是会话级属性**：首轮写入 `session_metadata.session_language` 后整个会话沿用，
   `_resolve_team_runtime_language` 优先读它。原因是团队实例按 `spec.language` 固化
   rails / 工具描述 / persona，每轮重建成本高，且会造成同一轮新旧文案混排。
5. **删除死写入**：`inject_turn_response_language` 写的
   `params.preferred_response_language` 无任何 prompt / envelope 消费者，且会污染
   `request.params`——retry（`_make_retry_without_a2ui_call` 复制 params）与
   control-input（同一 request 再次 `_build_inputs`）会把上一轮检测值当成
   「用户显式指定」继承。`framework_language_from_params` 同样无生产调用方，一并删除。
6. **团队路径不再丢弃回合语言**：`_resolve_user_turn` 命中既有 `_user_turn` 时原先原样返回，
   `_resolve_request_language` 的结果没有落到投递的 turn 上；改为 `with_language()` 覆盖。
7. **保留个人版分叉**：`resolve_preferred_language` 个人版仍直接返回 yaml、忽略 memo，
   因此「跟随 query」在个人版不生效。刻意保留，避免扩大本次修复的影响面。

## 附带修复：swarmflow 暂停提示双语化

`_inject_swarmflow_context` 把暂停工作流的说明**直接拼进用户正文**，原文是单一中文字面量，
英文会话下模型会照抄成中文旁白，是 Issue 截图中「中文中间过程」的可见来源之一。

改为按 `turn.language` 查 `_ADVISORY_TEXT` 双语表（`zh` / `en`），三条不变式：

1. `[swarmflow-advisory]` / `[/swarmflow-advisory]` 锚点不翻译——渲染层与摘要层靠它
   从历史剔除这段注入文本；
2. 工具调用签名原样保留（`swarmflow(resume_id="...", action="resume")`），
   只翻译人读的标签与规则说明；
3. 未指定语言时默认中文，旧路径行为不变。

## 回归证据与适用范围

定向 UT（`tests/unit_tests/`）：

- `agentserver/test_team_helpers.py`（含 advisory 中英各 1 例、`_resolve_request_language` 4 例）
- `agentserver/test_team_config_loader.py`、`agentserver/test_request_language_context.py`
- `enterprise/test_preferred_language_memo.py`、`server/test_user_turn.py`
- `common/test_i18n_translate.py`、`common/test_i18n_language_defaults.py`

合计 679 passed, 2 skipped；其中 `test_team_helpers.py` 单文件 286 passed。

覆盖场景：query 优先于 `ui_language`、英文 query + 中文界面的 lead-in 一致性、
系统回合保留配置语言、个人版保持 yaml 分叉、会话语言首轮固定、retry 不被 params 污染、
advisory 中英双语且锚点不翻译。

适用范围与代价：

- 覆盖企业版单 Agent 与团队 / design 路径的框架文案与 lead-in；
- 团队语言按会话固化，**同一会话中途换语言不跟随，需新开会话**；
- 个人版仍以 yaml 为准，「跟随 query」不在其生效范围。

未验证：真实建队端到端联调、多会话并发下的会话语言隔离（依赖部署节点）。

## 防错模式与资料同步

新增语言入口或用户可见文案调用点时：

- 会话语言只经 `resolve_turn_language()` 解析，禁止再从 `params` / `metadata`
  扫描 `ui_language` / `language` / `preferred_language`；
- 不得把回合检测值写回 `request.params`——retry 与 control-input 会把它当成用户显式指定；
- 无用户原文的系统回合必须走 `configured_preferred_language()`，不能复用回合语言；
- 团队实例的 rails / persona 语言按会话级取值，不在回合内切换。

## 遗留与后续

- design 面工具层文案仍为中文：`designer_execution_rail` 的 report-only 提示与
  `ToolCard.description`、`designer_authoring_rail` 的建图失败提示、
  `designer_story_edit` 的工具描述。
- `_DESIGN_LEADER_SYSTEM_PROMPT`（`agents/swarm/assembly.py`）为约 100 行中文行为准则，
  英文版需逐条对齐工具名与 schema 约束，不能机翻。
- designer persona 为纯中文，且 `agent-core` 的
  `harness/resources/extension_loader.py` 把同一份文本同时填入 `cn` / `en`（假双语），
  需跨仓修改加载器并补英文 persona。
- 检测器未剥离代码块 / URL，不支持日韩俄等语种；短回合（`继续`、`1`）
  依赖会话级语言兜底而非检测。
