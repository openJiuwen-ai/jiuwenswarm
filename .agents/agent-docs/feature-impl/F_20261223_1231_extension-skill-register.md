---
id: F_20261223_1231_extension-skill-register
title: 扩展事件 skill.register 跨仓实现与验证归档
type: F
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - extension-runtime
  - agent-harness
  - work-agent
  - code-agent
  - team-agent
files:
  - jiuwenswarm/agents/harness/common/skill_register.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/agents/swarm/assembly.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/agents/swarm/group_chat.py
  - jiuwenswarm/agents/harness/team/expert_org/launcher.py
  - tests/unit_tests/agentserver/test_skill_register_extension.py
  - docs/zh/extension/1.【概览】OpenJiuwen 扩展性概览.md
  - docs/zh/extension/3.【事件】使用事件响应宿主流程.md
  - docs/zh/extension/7.【API文档完整版】OpenJiuwen 扩展参考.md
  - docs/zh/extension/8.【API文档索引快查】OpenJiuwen 扩展 API 索引.md
designs:
  - D-20261223-1055-extension-skill-register
design_note: 关联设计方案位于仓外 Obsidian（D:\wiki\extension\Term-2-feature-skill-and-rail\D-20261223-1055-extension-skill-register.md），已按 2026-12-23 对齐与评审修订落地。
---

# 扩展事件 skill.register 实施与决策归档

## 关联依据

- skill.register 的事件契约与目录组合见 [agent-core 实施记录](https://gitcode.com/openJiuwen/agent-core/blob/d9b35d900264495db0c601b8b82a5255ada13c99/.agents/agent-docs/feature-impl/F_20261223_1318_extension-skill-register.md)。
- 设计：`D-20261223-1055-extension-skill-register`（仓外 Obsidian：`D:\wiki\extension\Term-2-feature-skill-and-rail\D-20261223-1055-extension-skill-register.md`）。
- 关联 `agent-core` 提交：`56537777d`（分支 `feat/extension-core-rail-register`，包含 `openjiuwen/core/events/builtins/event_types/skill_register.py`、`openjiuwen/harness/skill_compose.py`、`tests/unit_tests/harness/test_skill_compose.py`）。
- 日期：2026-12-23。
- 实际实施范围：完成 I-01 ~ I-07 全部单元，覆盖 `work` / `code` 单 Agent 初始化与 `refresh_skill_rails()`、`work.team` / `code.team` 团队级组装注入、隔离跳过、滚动升级降级、包内路径防逃逸与存在性校验、fail-open 异常隔离及 `docs/zh/extension/` 四份中文文档同步。

## 决策归属与关系

本记录为 `skill.register` 二阶段延伸特性的新建实施归档；沿用 `D-20261223-1055-extension-skill-register` 中 D-01 ~ D-06 决策及 2026-12-23 修订（`member_declared` 高于 `extension_skills`），不替代已有 `subagent.register` 或 `extension_binder._bind_skill` 机制。

## 实际实现与开发决策

1. **`agent-core` 事件契约与组合工具（提交 `56537777d`）**
   - `openjiuwen/core/events/builtins/event_types/skill_register.py`：定义 `SKILL_REGISTER`、`SkillDirEntry`、`SkillRegisterInput`、`SkillRegisterOutput`、输入/输出校验器、支持 `language` / `mode` / `role` 子集匹配的 `_match_pattern` 与空返回 CORE handler，经 `bootstrap.py` 自动注册。
   - `openjiuwen/harness/skill_compose.py`：实现 `skill_register_handler(dirs)` 与 `compose_skill_dirs(...)`。`skill_register_handler` 返回 `SkillRegisterOutput(dirs=(*added, *output.dirs))`，使外层（先注册）扩展包目录排在最前。路径校验通过 `asyncio.to_thread` 执行，严格校验 `target.is_relative_to(package_root)` 与 `target.is_dir()`；`compose_skill_dirs` 二次复核防绕过并前置去重合并，保留 `original` 完整不变；非 `CancelledError` 异常 fail-open 返回 `original`。
2. **`jiuwenswarm` 能力探测与统一封装**
   - `jiuwenswarm/agents/harness/common/skill_register.py`：新增 `supports_skill_register_event()`、`normalize_skill_register_mode()`、`prepend_unique_skill_dirs()`、`resolve_extension_skill_dirs()`；遇 `is_eval_mode()`、缺失符号或 `bus is None` 直接返回 `()`。
3. **单 Agent（`work` / `code`）接入**
   - `interface_deep.py`：在 `JiuWenSwarmDeepAdapter.__init__` 增加 `_extension_skill_dirs` 与 `_extension_skill_dirs_resolved`；新增 `_prepare_extension_skill_dirs(mode=...)`（幂等；缺失 `Capability.SKILL_LIBRARY` 时直接跳过并置空）；在 `create_instance()` 构建 rails 前异步调用 1 次；在 `_build_skill_rail()` 与 `refresh_skill_rails()` 中通过 `prepend_unique_skill_dirs` 将缓存前置到 `_skill_scan_dirs()` 之前（`deep_config.skills` 仍位于最前）。
   - `interface_code.py`：在 `_create_instance()` 的 `composed_spec.build(...)` 前异步调用 `await self._prepare_extension_skill_dirs(mode="code")`；`_build_skill_rail_via_config()` 复用父类 `_build_skill_rail()` 自动生效。
4. **Team（`work.team` / `code.team`）接入**
   - `assembly.py`：新增 `resolve_team_extension_skill_dirs(...)`；`enrich_team_spec_for_swarm()` 新增可选参数 `extension_skill_dirs: Sequence[str] | None = None`。当 `ext_skills_dirs` 或 `project_skills_dirs` 非空时向 `spec.agents` 普通成员调用 `_with_project_skill_dirs`（保留 `member_declared` 在最前，随后 `ext_skills_dirs` → `global_skills_dir` → `project_skills_dirs`）；`spec.reviewer_agent` 仅在 `project_skills_dirs` 非空时注入 `base_skills_dirs`，显式隔离 `ext_skills_dirs`。`build_app_role_team_spec` 保持独立路径不触发。
   - 在 `team_manager.py`（`get_swarm_enriched_team_spec`、`create_team`）、`group_chat.py`、`expert_org/launcher.py` 四个异步调用点于 `enrich_team_spec_for_swarm` 前各调用一次 `resolve_team_extension_skill_dirs` 并传入结果。
5. **文档同步**
   - 更新 `docs/zh/extension/` 下概览、事件指南、API 参考完整版与 API 索引快查 4 份文档（`docs/en/extension/` 当前仅含 `BuiltInSystemPlugins.md`，无对应 1/3/7/8 英文副本）。

## 与设计的偏差

1. **`ExtensionEventBus` 隔离 USER handler 非法输出**：设计稿 `output_validator` 按契约定义，`ExtensionEventBus` 实际会将 USER handler 返回的非法输出记录 ERROR 并 fail-open 跳过（返回下游 CORE 的 `SkillRegisterOutput(dirs=())`），不向调用方抛 `ValidationError`；非法输入仍向调用方抛 `ValidationError`。测试已按总线真实行为断言。
2. **适配器会话 ID 属性名**：设计稿泛指 `self._session_id`，实际适配器字段为 `self._parent_session_id`；实现通过 `getattr(self, "_parent_session_id", None)` 读取。
3. **验证项 V-13**：设计稿第 11 节交接文案仅写 `V-07 ~ V-12`，本次自验证已一并覆盖第 10 节修订新增的 `V-13`。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-23 / `V-01 ~ V-06` + `CancelledError` | `agent-core` `56537777d`，Python 3.14.9，pytest 9.2.0 | `pytest -o addopts="" tests/unit_tests/harness/test_skill_compose.py -q` | 通过（15 passed） | 无 |
| 2026-12-23 / `V-07 ~ V-13` | `jiuwenswarm` `feat/extension-rail-register`，editable `agent-core` `56537777d` | `pytest -o addopts="" tests/unit_tests/agentserver/test_skill_register_extension.py -q` | 通过（12 passed） | 无 |
| 2026-12-23 / Team 装配回归 | 同上 | `pytest -o addopts="" tests/unit_tests/agents/swarm/test_enterprise_team_mcp_config.py -q` | 通过（随组合命令 61 passed，含 `test_enterprise_team_mcp_config.py` 全量通过） | 无 |
| 2026-12-23 / Subagent 扩展回归 | 同上 | `pytest -o addopts="" -o asyncio_mode=auto tests/unit_tests/agentserver/test_subagent_compose_extension.py -q` | 通过（20 passed） | 无 |

## 验证结论

- 已证明范围：`agent-core` 契约注册、前置合并顺序、同名 Skill first-loaded wins 覆盖、`..`/符号链接逃逸拦截、不存在/普通文件拦截、fail-open 异常隔离、手写 handler 二次校验、`CancelledError` 传播；`jiuwenswarm` 四模式（`work` / `code` / `work.team` / `code.team`）单次触发与刷新保留、空 `project_dir` 兜底、`member_declared` 优先、Reviewer / App-role / Task Pane 隔离、`eval` 跳过与旧版 `agent-core` 降级。
- 未覆盖或未通过的承诺：未执行端到端真实 LLM 会话联调；未运行格式化与静态检查工具（遵守仓库本地协作约束）。
- 可支持的交付判断：满足设计稿 `V-01 ~ V-13` 全部单元/集成验收条件，可交接 `jw-review` 检视。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| `R-RISK-01`：手写 USER Handler 伪造 `SkillDirEntry.package_root` | 范围外 / 本批按设计正文暂不扩展 `allowed_package_roots` 白名单 | 文档已推荐统一使用 `skill_register_handler()` | 后续若需强安全隔离，可在 `compose_skill_dirs` 增加已激活包根目录白名单核验 |
| `SkillRetrievalToolkit` 未联动扩展目录 | 有意取舍（D-06） | 开启 `symphony.retrieval.enabled=true` 时检索工具仍只读原扫描目录 | 后续专项治理 Team/单 Agent 检索目录一致性 |
| `docs/en/extension/` 无对应 1/3/7/8 英文副本 | 仓库现状 | 本批仅同步已存在的 `docs/zh/extension/` 四份文档 | 后续统一补齐英文扩展指南时一并纳入 |
