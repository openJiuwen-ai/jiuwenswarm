# 技能读取统一经 sys_operation（去本地/沙箱区分）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-05 |
| 状态 | 已确认（用户 2026-12-05 对齐后授权开发）。本仓部分已实现；agent-core 部分见其合并请求 !4291，合入并更新 `uv.lock` 后生效 |
| 作者 | lead（AI） |
| 范围 | agent-core：`Skill` 模型、`SkillUseRail`、`SkillAuthorizationRail`、`skill_tool` / `list_skill` / `skill_paths`；本仓：`jiuwenswarm/extensions/sdk/skill_meta.py`、`jiuwenswarm/server/runtime/skill/remote_skills.py`、`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`、示例与文档 |
| 关联 spec | skill [S_01](../../runtime/skill/docs/specs/S_01_overview-and-boundaries.md)、[S_05](../../runtime/skill/docs/specs/S_05_agent-skill-rails.md)；harness [S_13](../../../agents/harness/docs/specs/S_13_subagent-authorization-and-approval.md) |
| 替代 | 替代 [F_07](F_07_skill-tool-sandbox-unification.md) 中「扩展携带 sandbox_path + Skill.remote 标记」的做法；F_07 的入口（skill_meta_provider）与「skill_tool 经 sys_operation 读取正文」保留 |
| Refs | #6970 |

## 1. 背景与问题

F_07 落地时，把「脑手分离下沙箱技能进不了技能列表」的解法设计为：扩展经 `SkillMetaSourceExtension.fetch_skills()` 返回带 `sandbox_path` 的元数据；agent-core `Skill` 增加 `remote` 标记，`SkillUseRail` 经 `skill_meta_provider` 合并，`skill_tool` / `list_skill` 对 `remote` 技能走 POSIX 路径拼接、目录树经 `sys_operation`、授权闸门经 `remote_skill_detector` 显式放行。这条方案暴露两个问题：

1. **按技能区分本地/沙箱是多余的**。技能文件的位置由部署方式决定（本地部署在脑侧磁盘，脑手分离在沙箱），读取通道本就经 `sys_operation`（沙箱模式路由沙箱、本地模式路由本地），无需给每个技能打 `remote` 标记再分两套逻辑。
2. **元数据不应携带路径**。挂载由插件在创建沙箱时完成，挂到与单机相同的布局（`<workspace>/skills`），技能目录可以按「技能根目录 + 名称」推导，无需逐条注入 `sandbox_path`。

目标：技能元数据只含 `name` + `description`，技能目录按部署推导，读取（正文、目录树）一律经 `sys_operation`，去掉 `remote` 标记及其全部特判。

## 2. 目标设计

```
脑手分离部署
  手侧沙箱：后端声明数据在载体内，技能根目录固定是工作区下的 skills（如 /workspace/skills）
  脑侧：扩展注入 name+description → SkillUseRail 合并进技能列表
        模型 skill_tool(name) → 目录 = <skills_root>/<name>
        → sys_operation.fs().read_file 路由沙箱读取正文 → 归属
  安装/卸载：用户在手侧操作，模型默认无权限（disabled_tools 已默认禁用）
```

- **元数据**：`SkillMeta` = `name` + `description`（进程级；清单何时向扩展获取，原沿用 F_07 的注册期冻结，已由 §8 取代）。
- **目录推导**：`directory = <skills_root>/<name>`。远端工作区下 `skills_root` 的取值见 D-07；其余部署沿用脑侧技能目录（`skills_dirs[0]`，技能目录随宿主一起挂进载体）。
- **单根**：脑手分离下所有沙箱技能位于同一个技能根目录，因为元数据无法表达技能属于哪个根目录。
- **无 remote 标记**：`Skill` 只有 `name`/`description`/`directory`，读取与目录树统一经 `sys_operation`。
- **入口保留**：`SkillUseRail.skill_meta_provider` 仍是扩展元数据进入技能列表的通道。

## 3. 决策

- **D-01 元数据去路径**：删除 `SkillMeta.sandbox_path`，目录由 `name` + `skills_root` 推导。依据：挂载由插件在创建沙箱时按单机布局完成，路径是可推导的部署信息，不是逐技能的元数据。
- **D-02 去 `Skill.remote` 标记**：删除 `remote` 字段及 `SkillUseRail`/`skill_tool`/`list_skill`/授权闸门中按该标记的特判。依据：位置由部署决定，`sys_operation` 已按部署路由，无需逐技能标记。
- **D-03 目录树统一经 `sys_operation`**：`skill_tool` 的目录树不再按 remote 分支走本地 pathlib，改为一律经 `sys_operation` 的 `list_directories`/`list_files`。本地模式由本地 fs 实现承载，脑手分离由沙箱 fs 承载。
- **D-04 路径拼接统一 POSIX**：`build_skill_file_path` 一律按 POSIX 规则拼接。本地 Windows 宿主接受 `/` 分隔符，沙箱要求 `/`，统一后两端一致。
- **D-05 授权闸门去探测器**：删除 `remote_skill_detector` 与 `build_remote_skill_detector`，沙箱技能回落到「清单无法解析 → 无声明放行」的通用分支。功能结果与 F_07 相同（无声明放行），仅日志原因不同。
- **D-06 只读声明收敛为部署级默认**：删除 `SkillMeta.read_only`。脑手分离下所有沙箱技能目录都只读，平台默认注入「不要修改技能目录」提示（列出全部已注册沙箱技能）。依据：SE「所有技能都是只读的」，组网形式决定了只读是部署级事实，不是逐技能元数据。
- **D-07 沙箱技能单根**（用户 2026-12-05 拍板，2026-12-08 确认修订技能根默认值）：脑手分离下所有沙箱技能位于同一个技能根目录，技能根目录是沙箱后端所声明工作区下的 `skills`（`<workspace>/skills`，与单机布局一致；后端的声明方式见 server 模块 [F_04](F_04_session-scoped-sandbox-isolation.md) §12.6）。依据：`SkillMeta` 只含 name+description，多根会推导错路径。12-05 的默认值是脑侧技能目录，但脑手分离下脑侧没有技能文件，两边路径相同没有实际收益，反而让 Windows 脑侧必须靠覆盖才能工作。
- **D-08 沙箱技能计为内置可信**（2026-12-10）：授权闸门的 trust 判定把后端声明的技能根与内置技能目录一并作为可信目录（`interface_deep._trusted_skill_dirs`，接入 `build_default_trust_resolver` 的 `builtin_dirs_provider`）：沙箱技能判 `BUILTIN`，与内置技能一样可复用会话内批准。依据：沙箱技能由插件 / 镜像预置（开箱即用，非用户安装），与内置技能同等可信；其目录在载体内，永远落不进宿主的 builtin / prebuilt 路径，不把技能根交给 trust 判定就会一律落到「外部」，拿不到会话内允许与批准复用。清单读取语义不变：脑侧仍读不到 `skill_permissions.json`，按「无声明放行」（D-05）。宿主挂载的载体没有远端工作区，可信目录仍只有内置目录。

## 4. 拒绝的方案

- **R-01（F_07 现状）扩展带 `sandbox_path` + `remote` 标记**：能跑通，但引入逐技能本地/沙箱区分与逐条路径，与「数据只是换了个存储位置」的模型不符。本次回退其标记与路径部分。
- **R-02 扫描沙箱目录发现技能**：SE 2026-12-05 否决。注入元数据让模型先跑起来、用到技能再挂载，直接扫描沙箱有性能影响。
- **R-03 给脑侧本地建技能占位目录**：违背脑手分离「脑侧零技能文件」前提，且路径会路由错。

## 5. 已知遗留 / 待确认

- **脑手分离多根**：按 D-07 实现单根，本地多根不受影响。若未来需要脑手分离多根，扩展须带回路径，届时修订 D-07。
- **授权闸门告警**：去探测器后，沙箱技能每次加载会在闸门记「manifest 无法解析」级别日志（功能仍是放行）。是否要消除该告警，待确认。

## 6. 验收

| ID | 场景 | 预期 |
|---|---|---|
| V-01 | 扩展注入 name+desc，沙箱技能经 skill_tool 加载 | 目录按 `skills_root/name` 推导，经 sys_operation 读取正文并触发归属 |
| V-02 | 本地部署 | 无扩展注册时行为与 F_07 之前基线一致；本地技能目录树正常 |
| V-03 | `Skill` 模型 | 不再有 `remote` 字段，`asdict()` 结构不变 |
| V-04 | 授权闸门 | 无探测器参数，沙箱技能按无声明放行 |
| V-05 | Windows 脑侧路径 | 拼接结果以 `/` 分隔，单元测试覆盖 |

## 7. 落地与验证

- **落地顺序**：agent-core 的改动须先合入并更新 `uv.lock`；在此之前，所装 agent-core 至少要已支持 `skill_meta_provider`。
- **先合入本仓是安全的**：`core_supports_skill_meta_provider()` 只检查 `skill_meta_provider` 参数，区分不了两版 agent-core。仍带 `remote` 字段的旧版由 `_merge_remote_skills` 把 provider 注入的条目统一标记为远端，本仓改动在其上同样可用，不会把沙箱技能当成本地技能。
- **生效时机**：D-02（去掉 `remote` 标记）只有在 agent-core 合入并更新 `uv.lock` 之后才真正生效，届时需要重新验证。
- **agent-core 改动**：openJiuwen/agent-core 合并请求 !4291（分支 `dsh-skill-sysop-unification`）。
- **扩展契约**：脑手分离下技能根目录是沙箱后端所声明工作区下的 `skills`，扩展不配置路径，见 D-07。
- **验证**：未做真沙箱端到端验证。

## 8. 修订：技能清单每轮向扩展重新获取（2026-12-09，用户确认）

**问题**：原契约沿用 F_07 的 Q5，扩展只在注册时提供一次清单，平台把清单保存下来，重启后才重新获取。把清单注入提示词这个动作确实是每轮都做，但注入的内容一直是启动时那一份。结果是沙箱里新增、删除了技能或改了描述，模型看到的清单不变，要重启才生效；本机模式下技能目录每轮都会重新扫描，没有这个问题。

**决定**（用户 2026-12-09）：清单改为每轮对话向扩展重新获取。取数的代价由扩展实现自己负责，平台不提要求。

**做法**（只改本仓，agent-core 不需要改）：

- `ExtensionRegistry` 保存已注册的扩展对象，新增 `refresh_skill_meta()`：**触发一次后台刷新并立即返回当前清单**——刷新线程（同时至多一个）逐个扩展重新调用 `fetch_skills()` 并校验，写好快照后从下一轮对话起生效；调用线程（AgentServer 的事件循环）从不同步等待（合并请求评审意见 CR-006 第二轮：先前的 `worker.join(timeout)` 仍会在事件循环上同步等待，超时值 × 扩展个数全部累加到所有会话上）。一个扩展取数失败（抛出异常、条目不合法、与其他扩展的技能重名、或超过 `_SKILL_META_FETCH_TIMEOUT_SECONDS`）时，沿用它的上一份清单并告警，其他扩展照常更新，对话不受影响。注册那一次失败仍然算扩展加载失败。**刷新请求不丢失**：有刷新在飞时到达的请求记为待办，由该线程结束后立刻补跑一轮（合并请求评审意见 CR-8：否则测试里「改源 → 等待 → 断言」的序列会被在飞的旧一轮吞掉，间歇性失败）。
- `remote_skills.build_skill_meta_provider` 构造的 provider 每次被取条目时都触发上面的后台刷新。agent-core 的 `SkillUseRail` 每轮对话刷新技能列表时向 provider 取一次条目，并自行处理会话中途的变化：新增的技能在当前会话的下一轮可见，删除的技能不再能被 `skill_tool` 解析，描述取当前值。配置了 `SKILL_REFRESH_TTL_SECONDS` 时，刷新频率与本机模式的目录扫描一样受该窗口限制。
- 是否注入 provider 改为看「有没有扩展注册清单」，不再看「当前清单是否为空」：启动时清单为空的扩展，之后提供了技能也能进入技能列表。
- 只读提示词读取本轮已经刷新的清单，不在每次模型调用时再向扩展取数。
- 扩展契约随之修订：`fetch_skills()` 在注册时调用一次，之后每轮对话触发一次后台刷新（每次返回当前的完整清单）；删去「必须廉价、不做 IO」的要求，改为「后台线程里调用、当轮不等待」——慢扩展只会让清单晚一两轮生效，不会阻塞任何会话（合并请求评审意见 CR-006）。SDK 说明、`docs/zh/Provider扩展.md`、示例扩展，以及 skill [S_01](../../runtime/skill/docs/specs/S_01_overview-and-boundaries.md) N2、[S_05](../../runtime/skill/docs/specs/S_05_agent-skill-rails.md) 已同步。

**与原有结论的关系**：F_07 的 Q5（第一版静态冻结、重启刷新）不再适用，F_07 中与「注册期冻结」有关的描述以本节为准。清单仍然对整个进程生效、不按会话区分，这一点没有变。

**验证**（Windows，本机虚拟环境，agent-core 为本机以可编辑方式安装的版本）：`tests/unit_tests/extensions/test_skill_meta_extension.py` 44 条通过。新增用例覆盖：每轮刷新取到新清单；扩展抛错或返回不合法的条目时沿用上一份清单；一个扩展失败不影响其他扩展；启动时清单为空的扩展之后提供了技能；只读提示词跟随本轮的清单；以及用真实装配的 `SkillUseRail` 验证同一会话在三轮对话之间新增和删除技能（`before_invoke` 之后 `get_skills_for_session` 的结果随之变化）。`tests/unit_tests/extensions/` 其余 176 条通过；同目录的 `test_agentos_ssh_relay.py` 在收集阶段因 `cryptography` 的弃用告警报错，与本次改动无关，未纳入。未做真实沙箱的端到端验证。

**遗留**：

- `fetch_skills()` 是同步函数：注册那次在调用线程上执行，之后每次刷新在后台线程里执行（超时默认 2 秒，只约束后台线程）。
- 清单变化最多晚一两轮可见：当轮拿到的是刷新开始前的快照，新清单在后台线程写完后从下一轮起生效。特别慢的扩展会让清单更新滞后，但不影响对话。
- 按会话提供不同的清单仍不支持。
