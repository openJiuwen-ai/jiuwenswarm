# code 模式技能 rail 的 sessions root 漂移：激活写入静默丢失，SKILL_GATE 拦截死循环

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_05 / code-adapter-sessions-root-drift |
| 关联模块 | `jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（`_update_runtime_config_with_path_context` / 新增 `_refresh_skill_rail_sessions_root`）；观测降级：`jiuwenswarm/agents/harness/common/rails/skill_active_state.py`（`session unavailable` 日志级别）；参照：`interface_deep.py`（`_apply_runtime_config_stages` 刷新范式 / `_build_skill_active_state_rail` 构造期猜根） |
| 归档日期 | 2026-12-03 |
| 关联 spec | S_05_agent-skill-rails.md（`set_sessions_root` 每请求刷新契约） |
| 发现渠道 | BUG20261202429073：PC 端 OfficeAce `code.normal` 长会话执行 `huawei-cloud-skill-submit` 提交，`skill_tool` 激活返回 success=True，bash 端 SKILL_GATE 以「当前会话尚未激活此技能」反复拦截；同账号另两件作品从新会话提交成功 |
| 问题单 | #7132（OfficeClaw 侧问题单，即 BUG20261202429073；该技能已下架无法端到端复验，按「已修复、环境不可验证」关闭）；引擎侧关联 #4400 |
| 前置 | B_04（code 已固定装配两条技能 rail；本 bug 在 rail 已装配的前提下仍写不进真实会话存储） |

## 复现场景

PC 端长会话（`mode=code sub_mode=normal`，跨两天、多轮模型切换）里，让模型先
`skill_tool` 激活 `huawei-cloud-skill-submit`（返回 success=True），下一轮按 SKILL.md
规范用 bash 执行：

```
python -S ...\office-claw-skills\huawei-cloud-skill-submit\scripts\submit_skill.py \
  --skill-dir <待提交目录> --validate-only
```

bash 端 SKILL_GATE 拦截：「检测到正在使用技能「huawei-cloud-skill-submit」的脚本，
但当前会话尚未激活此技能，为避免凭据泄漏，凭据不会被注入」。重走完整规范
（重激活 → 预检 → 规范记录 → 串行）重试 5 轮，2026-11-29 16:19 → 11-30 09:03
全部被拦，提交请求**始终未发出**（纯客户端会话层故障，无任何网络调用）。

对照证据：同账号、同一提交流程，`code-doctor` 与 `health-visit-prep` 从**新会话**
提交成功 → 会话级激活状态问题，非平台、非技能文件问题。

## 根因

`SkillActiveStateRail` 的 sessions root 是**构造期快照**（`__init__` 里
`sessions_root or FileSkillGrantStore().sessions_root()`）。共享 builder
（`interface_deep._build_skill_active_state_rail`）在无租户绑定的后台构造
（prewarm / reload）下 `get_bound_agent_root()` 为 None，root 猜成
`Path(self._workspace_dir).parent / "sessions"`（interface_deep.py 构造分支注释自认）。
deep 每请求在 `_apply_runtime_config_stages` 开头调
`set_sessions_root(get_agent_sessions_dir())` 刷新；而 code 的
`_update_runtime_config_with_path_context` 重写**全文零处 `set_sessions_root`**——
错根快照跟着会话活到永远。

错根下激活写入有两种失效形态（同一根因）：

1. 错根下无该会话目录 → 写入在 `store.session_directory(session_id).is_dir()`
   判 False 处被丢弃。该分支只有 DEBUG 日志，且 `activated` 日志位于 mutate 回调
   内部、此时也不会打 → **完全静默**（这是此前排查不可见的根源）。
2. 错根下已有会话目录（授权 rail 等其他写入方在错根下建过目录）→ 激活写进错根、
   `activated` 日志照打，但读侧（bash 子进程 / 门控以默认租户根读）恒 None。

两种形态殊途同归：SKILL_GATE 读 `active=None` → 拦截；模型重试激活不解决（写入端
仍错根）→ 死循环。内存视图（`chat.tool_call` 带 `source_skill`）正常，落盘恒空。

历史佐证：relay-claw OHOS 打包层 2026-11-03 已为同一根因打补丁
（`packaging/ohos/officeClaw/patch_bundle.py` 补丁 A/C：每请求刷新 + DEBUG→INFO），
但从未上游化，Windows 链无注入 → PC 端继续暴露。B_04 修完 rail 装配后，本 root
问题成为 code 会话技能链的最后一环。

## 修复口径

1. `interface_code.py` 新增 `_refresh_skill_rail_sessions_root()`：内联 import
   `get_agent_sessions_dir`，按 deep 同款名字清单
   （`_skill_active_state_rail` / `_skill_authorization_rail`）getattr 循环刷
   `set_sessions_root`；在 `_update_runtime_config_with_path_context` 实例守卫后、
   每请求调用（与 deep 的 `_apply_runtime_config_stages` 时序对齐）。
2. code 不装配 `_skill_authorization_rail`（B_04 决策），getattr(None 跳过) 保持
   兼容：rail 未装配窗口不炸，未来装配即直接受益。
3. `skill_active_state.py` 的「session unavailable」DEBUG→INFO：root 配错时激活
   写入恰走这条路径，静默丢失是排查不可见的根源；对齐 OHOS 打包层补丁 C。
4. **不动 builder 的构造期猜根逻辑**：prewarm 猜根是构造时拿不到租户信息的合理
   兜底，错在「构造后不刷新」，不在「猜」。deep 侧刷新机制已存在，code 对齐即可。

## 验证

- `tests/unit_tests/agentserver/test_code_adapter_skill_rails.py` 新增 3 例
  （修复前红）：
  - helper 把同一可信 root 刷进两条技能 rail（名字清单与 deep 对齐）；
  - rail 未装配（裸构造/装配前窗口）静默跳过，不 AttributeError；
  - **全调用真实 `_update_runtime_config_with_path_context`**（只桩 ~13 个内部
    步骤，方法体零 mock），断言 `_skill_active_state_rail.set_sessions_root` 收到
    `get_agent_sessions_dir()` 的请求级真值——锚点丢失即红。
- `tests/unit_tests/agentserver/test_skill_active_state.py` 新增
  `TestSessionsRootDriftRefresh`（机制测试，镜像 TestCancelledScopeRevival 构造
  模式）：漂移 root 下激活被丢弃（断言 INFO 日志、gate 读 None）→
  `set_sessions_root` 刷新后**同一会话**激活落盘、gate 读到 `hwocr`。
- 两文件合跑 70 passed；连带回归
  （progressive_tools / context_overflow_recovery / a2a_outbound /
  skill_credential_injection_rail）169 passed。

## 已知遗留

- **OHOS 打包层补丁步需同步下线**：本修复上游化后，relay-claw
  `patch_bundle.py` 的补丁 A 会与上游代码重复插入（其 anchor 仍可匹配），
  补丁 C 的 DEBUG 行 anchor 会失配硬失败——两边任一都要求打包层下线 A/C
  两个补丁步。这是预期中的 relay-claw 跟进，不阻塞本修复。
- supervisor round task / checkpoint 等不经 `_update_runtime_config` 的路径仍读
  构造期 root——与 deep 行为一致（deep 也只在请求阶段刷新）；如后续出现后台
  任务写激活态的诉求，需单独评估刷新点。
- B_04 已知遗留中「`FileSkillGrantStore` 静默 `pop` 无日志」与本条修复正交，
  维持待复现后补告警。
