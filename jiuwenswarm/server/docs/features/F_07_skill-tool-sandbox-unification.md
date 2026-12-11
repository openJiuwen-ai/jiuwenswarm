# 统一 skill_tool 解析沙箱技能（脑手分离）设计方案

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-02 |
| 状态 | 已确认（按 Q1–Q6 的建议值），开发中 |
| 作者 | hewenjie |
| 范围 | agent-core（上游 PR）`openjiuwen/harness/rails/skills/skill_use_rail.py`、`openjiuwen/harness/tools/skills/skill_tool.py`、`openjiuwen/harness/tools/skills/list_skill.py`、`openjiuwen/core/single_agent/skills/skill_manager.py`（Skill 模型）、`openjiuwen/harness/rails/skills/skill_authorization_rail.py`；本仓 `jiuwenswarm/extensions/sdk/`（新 SkillMeta SPI）、`jiuwenswarm/extensions/registry.py`、`jiuwenswarm/server/runtime/agent_adapter/`（装配）、`jiuwenswarm/server/runtime/skill/`（身份/账本）、`jiuwenswarm/agents/harness/common/rails/skill_protocol_prompt_rail.py`（提示词清理） |
| 关联 spec | skill [S_01](../../runtime/skill/docs/specs/S_01_overview-and-boundaries.md) N1 / N2（技能状态单一事实源、core 只认目录，需演进）、[S_05](../../runtime/skill/docs/specs/S_05_agent-skill-rails.md)；harness [S_13](../../../agents/harness/docs/specs/S_13_subagent-authorization-and-approval.md)；与 [F_06](F_06_prompt-section-extension.md) 的关系见 §1 |
| 确认 | 用户已于 2026-12-02 口头确认方向"统一"，并在同日确认流程说明与实际意图一致（包括流程说明中列出的推断点：清单为进程级、脑侧不保存技能文件、沙箱技能加载时不弹审批等），要求按待决问题 Q1–Q6 的建议值开发 |
| Refs | [#6970](https://gitcode.com/openJiuwen/jiuwenswarm/issues/6970) |

## 1. 设计定位与阅读说明

本文是脑手分离技能访问的**目标设计**，用于替代 F_06 中以提示词清单访问沙箱技能的做法：把 F_06 的"提示词注入清单 + 协议例外 + read_file 直读"改为"**扩展提供 meta → 平台喂进 skill_tool 解析 → 读取经 sys_operation 落沙箱 → 加载即归属治理**"。前部（§2–§9）写目标方案、取舍与验收条件；开发阶段由 jw-dev 把实际做法、偏差与验证结果补进后部（§10 起），不另建第二份文档。

阅读顺序：先看 §2 问题与目标行为，再看 §4 核心机制与为什么排除 F_06 路径，然后 §5 各层契约与流程，§6 实施顺序，§8 验收。**§3 待决问题 Q1–Q6 是实现前必须先确认的决策点**。用户已于 2026-12-02 确认按各问题的建议值开发（见 §10）；除建议值之外的其他选项仍未采纳。

与 F_06 的关系：F_06（提示词清单、协议例外和通用的提示词段扩展口）始终没有提交，用户于 2026-12-03 决定丢弃它，其未提交改动已从工作区移除。因此本文是脑手分离技能访问的唯一实现，不存在需要迁移的已部署扩展；只读声明由本文的 D-08 承担，不再依赖通用的提示词段扩展口。F_06 技能清单示例中的演示技能保留在 `examples/extensions/skill_meta_source/demo_skills/`。

## 2. 背景、目标与范围

### 2.1 背景与问题

脑手分离部署：技能完整内容（SKILL.md + 脚本）与执行全在 jiuwenbox 沙箱侧，脑侧本地零落盘，脑侧只持有技能 meta（名字 / 沙箱内路径 / 描述）。

F_06（初稿方案，已丢弃）设计的访问链是：扩展把 meta 渲染成提示词文本段（`ext_skill_catalog`）注入 → 模型按段指引用 `read_file` 读沙箱 SKILL.md、`bash` 跑脚本。为让这条链不被框架自身规则堵死，F_06 在 `skill_protocol` 段加了一条例外 bullet。

**已核实的问题（代码事实，非推断）：**

1. **提示词相互打架**：`skill_protocol` 的加载规则是全称的——"遇到技能名或 `.../<skill_name>/SKILL.md` 路径一律走 skill_tool；禁止 read_file 或任何其它工具"（本仓 `skill_protocol_prompt_rail.py:37-40`）。read_file 流程与它直接矛盾，只能靠例外 bullet 调和；例外按"内容特征"（沙箱路径 + skill_tool 查不到）触发，边界交给模型推断，且无条件写入所有 agent 模式（deep / code / flash）的提示词，与是否安装扩展无关。
2. **治理结构性旁路**：`skill_tool` 加载成功才 `set_current_skill_name(...)`（agent-core `skill_tool.py:415`），后续 bash/read_file rail 据此归属技能、驱动授权 / 凭据 / 活跃状态。read_file 直读不触发它 → 沙箱技能永久无归属，SKILL_GATE / 激活凭据 / per-skill 授权都看不见。
3. **根因在解析层不在提示词层**：agent-core 技能原语硬前提"技能 = 本地目录"（skill [S_01](../../runtime/skill/docs/specs/S_01_overview-and-boundaries.md) N2："core 只认目录"）。`SkillUseRail.__init__` 的构造参数中没有任何技能条目的注入口，`self.skills` 全靠 `root.iterdir()` 扫本地 SKILL.md 填充（agent-core `skill_use_rail.py:362-374, 533`）；`get_skills_for_session` 连会话 baseline 都过滤到只剩本地扫出的名字（`:976`）。**没有任何虚拟 / 远端 / meta 条目注入口**。脑侧零落盘 → 扫盘空 → `skill_tool` 必然 `Skill not found`。F_06 在提示词层打补丁，没补这个机械缺口。

**关键有利事实**：`skill_tool` 的读取通道**本就经 sys_operation**——`await self.operation.fs().read_file(Path(skill.directory)/relative)`（agent-core `skill_tool.py:398`），沙箱模式下路由到沙箱；加载成功后的归属钩子 `set_current_skill_name`（`:415`）也早已存在。所以**读取通道与归属钩子可以复用**。仍按"技能在脑侧本地"的假设编写、需要适配的是三处：读取前的路径拼接（`:397`，见 D-07）、目录树遍历（`:430`，见 D-05）、授权闸门读取技能清单（`skill_authorization_rail.py:482-503`，见 D-04）。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为（F_06） | 目标行为 / 可观察变化 |
|---|---|---|
| 模型加载沙箱技能 SKILL.md | skill_tool → not found → 例外口径 → read_file 直读，无归属 | `skill_tool(skill_name=…)` 解析 meta → 沙箱目录 → sys_operation 读沙箱 → 返回正文 + `set_current_skill_name` 触发归属 |
| 会话续跑或恢复后再次加载沙箱技能 | 不涉及（每次直接 read_file，无状态） | 远端标记随会话基线保存，恢复后仍按远端技能处理（见 §5.2） |
| 模型发现有哪些技能 | 本地 skills 段 + 扩展 ext_ 段两份清单、两套访问规则 | skills 段合并渲染本地 + 沙箱技能（单一清单、单一访问规则）；auto_list 模式 list_skill 同样含沙箱技能 |
| 提示词加载规则 | 全称"只能 skill_tool" + 例外 bullet（打架） | 全称规则**保留不动，且对沙箱技能同样生效**；例外 bullet 删除。agent-core「技能」段"先用 read_file 阅读 SKILL.md"的既有表述不在本次范围内（见 §9.2） |
| 扩展作者契约 | `prompt_sections()` 返回渲染好的中英文本 + 自写访问指引 | `fetch_skills()` 返回结构化 `[SkillMeta]` 纯数据；渲染 / 访问 / 治理归平台 |
| 沙箱技能治理 | 旁路（无归属 / 无授权 / 无凭据） | 进入归属链：后续工具调用可归属到该技能，活跃状态与使用统计可见；动态权限声明本期是否支持见 Q1 |
| 未注册任何 meta 扩展 | rail 空转（F_06 零影响） | provider 为空 → 纯本地扫盘，行为与 F_06 之前的基线完全一致（零影响保留） |

### 2.3 本次范围与非目标

- **本次包含**：agent-core 技能原语增加 meta provider 注入口与远端条目支持（发现 / 解析 / 路径拼接 / 目录树 / 会话基线）；授权闸门对远端技能的显式处理（范围由 Q1 决定）；沙箱技能的只读声明与平台生成的只读提示词（D-08）；本仓 SkillMeta 数据源 SPI + registry + 装配接线（deep / code / 经 create_subagent 汇聚点的子代理）；提示词清理（删例外 bullet、ext_ 清单段处置）；按 `skill_tool` 名字挂钩的现有功能逐项核对（见 §5.6）；F_06 范围收窄或迁移策略（视其合入状态，见 §7）。
- **本次不包含**：技能内容向脑侧同步 / 安装（**零落盘前提保持**，内容权威仍在沙箱）；市场 / 分发链（`SkillSourceExtension` 搜索 / 下载 / 安装语义不动）；flash（它的技能选型会对技能目录做宿主本地的路径操作，`flash/skill_selection/rail.py:285`、`explicit.py:128`，直接注入远端条目会出错，另立特性）；按会话差异化的技能清单（v1 清单为进程级，见 §9.2）；meta 的回调式动态刷新（v1 静态注册期冻结、重启刷新，沿用 F_06 取舍，二期再议）。
- **待决范围**：team 成员（swarm providers 装配）是否本期覆盖见 Q4；AgentTool 通道偏离汇聚点（harness S_11 N7 历史缺口）沿用现状，不在本期强行收编。

### 2.4 术语

- **meta 条目 / 远端技能**：脑侧只有 name + 沙箱目录 + 描述（可选 source / version），无本地 SKILL.md 文件的技能。
- **本地技能**：脑侧 skills 目录下含 SKILL.md、由扫盘发现的技能（现状）。
- **provider**：把扩展 meta 喂进 SkillUseRail 发现视图的注入口（agent-core 新增）。
- **归属（activation）**：`set_current_skill_name` 后，后续工具调用被 rail 归属到该技能，驱动授权 / 凭据 / 活跃状态。
- **授权闸门**：agent-core 的 `SkillAuthorizationRail`。它在模型调用 `skill_tool` 或 `skill_complete` 的当时裁决（`before_tool_call`，`skill_authorization_rail.py:842`），不是在后续的工具调用上。
- **权限声明（overlay）**：技能目录中的权限声明文件（`skill_permissions.json`），用于在技能加载后动态调整工具权限。闸门只有在声明存在、会实际改变权限且风险不低时才弹出审批（`skill_authorization_rail.py:912-988`）；读不到技能清单或没有有效声明时直接放行，不建授权。
- **trust**：`SkillTrustLevel`（agent-core `security/skill_authorization/models.py:17`，v1 二值 BUILTIN / OTHER；`approve_session` 仅对 BUILTIN 开放）。

## 3. 设计约束、假设与待决问题

### 已确认约束与依赖

- agent-core 是钉住依赖（uv.lock `decb0ec0`，pyproject `git+…@dev-stable`）。改技能原语需**上游 PR + 版本 bump + 兼容审计**（技术参考对钉住依赖改动的硬要求：核对 imports / 生命周期 / 注册 / 受影响模式）。本地 editable checkout 当前 `e0aa0f49`，与 `decb0ec0` 在 prompts/rails 契约路径 diff 为空，但本方案改动落在 skills 原语，须以上游 proposed revision 重新验证。
- skill [S_01](../../runtime/skill/docs/specs/S_01_overview-and-boundaries.md) N2"core 只认目录"是本方案要演进的不变量。同一份 spec 的 N1（`SkillManager` 账本是 swarm 侧技能安装状态的唯一来源）对远端技能的适用范围也要给出明确说法：远端技能不是安装在脑侧的技能，不进账本，它的存在性来源是扩展提供的 meta（见 §5.1）。两条都随实现同步修订该 spec（§6.2）。
- 读取经 sys_operation 沙箱路由（已核实 `skill_tool.py:398`）；治理钩子 `set_current_skill_name`（`:415`）已存在，复用不新建。
- 不建平行实现、不 monkeypatch core 扫描逻辑（技术参考 / harness 铁律 7 patch 时序红线）。Swarm 侧 monkeypatch core 扫描逻辑属于脆弱的平行路径（见 R-02）。swarm 继承 agent-core 的 rail 类是仓内既有的做法，与 monkeypatch 不是一回事，R-02 对两者分别评估。
- 零落盘：脑侧不写技能内容文件；meta 是脑侧唯一技能表示。
- 脑侧可能运行在 Windows 上（本仓库的开发环境就是如此；agent-core 提交 `e0aa0f49b` 也记录了 Windows 宿主上路径被拼错的线上问题）。除非明确限定脑侧只支持 Linux，远端技能的路径就必须按沙箱的路径规则处理（见 D-07）。

### 关键假设（成立所依赖、需核实）

- A1：沙箱模式下 `operation.fs().read_file(沙箱路径)` 正确路由到沙箱并返回正文（已核实 skill_tool 用此通道；需在真沙箱端到端复验，V-08）。
- A2：扩展提供的 `sandbox_path` 与 launcher 实际挂载点一致（F_06 示例已建立此约定；meta SPI 沿用，路径不一致 = 读取失败，由 skill_tool 现有错误语义暴露）。
- A3：sys_operation 提供目录列举能力，供远端技能的目录树使用。**接口已核实存在**：`fs()` 协议定义了 `list_files` / `list_directories`（agent-core `core/sys_operation/protocal/fs_protocal.py:115-126`），沙箱实现同样提供（`sandbox/fs_operation.py:123-136`）。沙箱服务对任意路径的实际列举效果需在真沙箱复验（V-08）。
- A4：在 Windows 脑侧上，`skill_tool` 现有的路径拼接会把沙箱路径输出成反斜杠形式：拼接按脑侧系统的规则进行（`skill_tool.py:397`），实测输出为 `\workspace\skills\csv-summary\SKILL.md`；沙箱读取接口原样转发、不做纠正（`sandbox/fs_operation.py:32-47`）。D-07 的拼接修正落地后，这条假设不再成立；落地之前，沙箱技能在 Windows 脑侧上读取失败。
- A5：启用 / 停用名单对远端技能同样生效，远端条目在名单过滤之前合并。企业预置租户会传入空的启用名单（`interface_deep.py:7303-7304`）。**已核实（开发阶段）**：启用名单为空时不过滤，停用名单仍然生效；本地技能与远端技能的行为一致。

### 待决问题（实现前必须确认）

| ID | 问题 | 建议 | 影响 | 责任方 |
|---|---|---|---|---|
| Q1 | 远端技能与授权闸门的关系。闸门的实际逻辑（见 §2.4 术语）是：只有技能带有权限声明、声明会实际改变权限且风险不低时才弹出审批；读不到技能清单或没有有效声明时直接放行。因此需要决定三点：(a) 远端技能本期是否允许携带权限声明；(b) 若不允许，闸门如何识别远端技能并显式放行；(c) 若允许，技能清单如何从沙箱读取和校验，是否需要审批 | 建议 v1 **不支持**远端技能携带权限声明：闸门识别出远端条目后，按"无声明"显式放行并记录日志；沙箱内存在权限声明文件时给出告警，说明本期不支持。本期恢复的治理是归属链（激活、归属、活跃状态、使用统计）。"携带权限声明并走审批"作为后续特性，届时 trust 取 OTHER | 决定上游闸门改动的范围，以及用户加载沙箱技能时是否会看到审批卡。需要注意：如果只做注册表注入而不改闸门，远端技能会进入"清单读不到"的分支被放行，每次加载打一条告警。授权结果与建议值相同，但这是意外放行而不是设计行为，应尽快改为显式处理 | skill 模块 + 上游 |
| Q2 | 远端技能的目录树（目录结构 / 嵌套技能名）：降级为空，还是经 sys_operation 列举 | 经 sys_operation 列举（`list_files` / `list_directories`，接口已核实存在，见 A3）；列举失败时降级，并在工具结果中注明"远端目录树不可用" | 模型执行沙箱技能时能否看到目录结构 | 上游 |
| Q3 | F_06 的提示词段扩展口去留 | 保留为**通用引导词注入**口（非技能专用），技能清单用途移除。F_06 未合入时，直接从 F_06 中去掉技能清单示例和协议例外；F_06 已合入或部署时，`ext_skill_catalog` 示例迁移到 SkillMeta SPI | 是否存在需要迁移的已部署扩展。按当前仓库状态，没有 | extensions + 用户 |
| Q4 | 装配面：team 成员（swarm providers）本期是否覆盖 | 本期 deep / code / 子代理（create_subagent 汇聚点）；team 成员另立 provider 接线（follow-up），flash 排除 | team 部署下成员能否用沙箱技能 | server runtime + swarm |
| Q5 | meta 的时效和作用范围：静态注册期冻结还是回调刷新；进程级还是按会话 | v1 静态冻结、重启刷新（沿用 F_06），清单为进程级、不按会话区分。回调刷新和按会话差异化（需要数据源接口带上会话参数）留到二期 | 清单更新是否需要重启；在按会话隔离沙箱的部署下，清单可能与当前会话沙箱的实际内容不一致（见 §9.2） | extensions |
| Q6 | 上游改动面的形态 | ① `SkillUseRail` 增加可选的 `skill_meta_provider` 参数，远端条目在名单过滤之前合并；② `Skill` 模型增加远端标记和来源，并随会话基线一起保存和恢复；③ `skill_tool` 和 `list_skill` 对远端条目按沙箱的路径规则拼接路径；④ 目录树对远端条目经 sys_operation 列举（Q2）；⑤ 闸门对远端条目的显式处理分支（Q1）。读取通道和归属钩子不改 | 上游 PR 范围与兼容审计 | 上游 |

## 4. 总体方案与设计取舍

### 4.1 方案概览

核心机制：**把"发现 / 解析"从纯扫盘演进为"扫盘 ∪ 扩展 meta"，读取与治理复用既有 sys_operation / activation 通道**。扩展只负责取 meta（纯数据），平台负责把 meta 变成 skill_tool 可解析的技能、渲染进 skills 段、并在加载时触发归属。授权闸门对远端技能按 Q1 的结论处理。提示词全称规则不再需要例外。

```mermaid
flowchart LR
  subgraph HAND["手侧（jiuwenbox 沙箱）"]
    SC["技能内容 SKILL.md + 脚本（ro 挂载）"]
  end
  subgraph BRAIN["脑侧（jiuwenswarm，零落盘）"]
    EXT["用户扩展 SkillMetaSourceExtension.fetch_skills() → [SkillMeta]"]
    REG["ExtensionRegistry 冻结 meta 清单"]
    ASM["agent_adapter 装配：构造 skill_meta_provider"]
    SUR["SkillUseRail（agent-core）发现 = 本地扫盘 ∪ meta"]
    SP["SystemPromptBuilder skills 段（合并清单）"]
    ST["skill_tool（agent-core）解析 name → 沙箱目录"]
    AUTH["SkillAuthorizationRail：在 skill_tool 调用时裁决"]
  end
  EXT --> REG --> ASM --> SUR
  SUR --> SP
  SUR --> ST
  ST -->|"调用前裁决（远端技能按 Q1 处理）"| AUTH
  ST -->|"operation.fs().read_file（sys_operation 路由）"| SC
```

箭头含义：实线表示数据、装配或调用的流向。ST→AUTH 表示授权闸门在 `skill_tool` 调用的当时裁决，先于读取；ST→SC 表示读取经 sys_operation 落到沙箱，内容不回流脑侧落盘。读取成功后 `skill_tool` 激活技能（归属），后续的工具调用据此归属到该技能，并照常经过通用的权限裁决。主链路：注册期取 meta → 装配期喂 provider → 发现期合并渲染 → 加载期闸门裁决、解析、沙箱读取、归属 → 执行期按归属记录并走通用权限裁决。

### 4.2 关键决策

#### D-01 统一访问路径到 skill_tool（替代 F_06 提示词例外）

- 选择与依据：沙箱技能与本地技能走**同一个** skill_tool。依据已核实事实：读取通道本就 sandbox-routed（`skill_tool.py:398`）、归属钩子本就存在（`:415`），两者可以直接复用；需要适配的是路径拼接、目录树和授权闸门三处（见 §2.1）。统一后全称加载规则不破、例外 bullet 删除，F_06 引入的提示词矛盾消除。
- 代价与成立条件：需上游改技能原语（D-03）；成立条件是 meta 能进发现视图且沙箱路径读取正确（A1/A2）。
- 实现体现：§5.2 provider hook、§5.7 加载流程、§6 I-01/I-05；验收 V-01/V-03/V-04。
- 相关候选：R-01（维持 F_06）、R-02（Swarm 硬塞）、R-03（本地 stub）。
- 确认依据：用户 2026-12-02 确认方向"统一"；细节待评审。

#### D-02 SPI 契约改为 meta 数据源（替代 prompt-text 契约）

- 选择与依据：扩展返回结构化 `[SkillMeta]`，平台接管渲染 / 访问 / 治理。依据：F_06 的文本契约把"技能长什么样 + 怎么访问"推给扩展作者，平台只当注入管道，正是治理旁路与提示词打架的来源（§2.1）。meta 契约让平台能把技能喂进既有机制。
- 代价与成立条件：新 SPI 与 F_06 prompt-section SPI 并存或迁移（Q3）；扩展作者只写取数，不写文案。
- 实现体现：§5.2 SkillMeta / SkillMetaSourceExtension、§5.3 契约；验收 V-01/V-07。
- 相关候选：R-04（复用 SkillSource SPI）。

#### D-03 演进 core 不变量 N2：认目录 + 显式 meta 条目

- 选择与依据：给 SkillUseRail 一等 provider 注入口，Skill 模型加远端标记。依据：core 发现是扫盘驱动、无注入口（`skill_use_rail.py:362-374, 976`），S_01 N2"只认目录"必须演进才能支持零落盘。
- 代价与成立条件：上游架构改动 + 版本升级 + 兼容审计；skill S_01 的 N1 和 N2 同步修订。成立条件：provider 为空时行为与 F_06 之前的基线完全一致（零影响）。
- 实现体现：§5.2 上游改动、§6 I-01；验收 V-05。
- 相关候选：R-02（Swarm 子类 / monkeypatch 覆盖扫描）。

#### D-04 治理恢复：恢复归属链，权限声明本期不支持（范围由 Q1 决定）

- 选择与依据：`skill_tool` 加载成功即激活技能（`set_current_skill_name`），后续工具调用可以归属到沙箱技能，活跃状态和使用统计对沙箱技能可见。依据：归属钩子已经存在（`skill_tool.py:415`），只是 F_06 的 read_file 路径不经过它。授权闸门方面，闸门只在技能带有有效权限声明时才弹出审批（`skill_authorization_rail.py:912-988`），而它读取技能清单的方式是在脑侧本地读文件（`:482-503`），对沙箱路径必然读不到，于是远端技能会进入"清单读不到"的分支被放行（`:888-898`）。建议 v1 不支持远端技能携带权限声明：闸门识别出远端条目后，按"无声明"显式放行并记录日志。
- 代价与成立条件：上游闸门需要一个识别远端条目的分支。沙箱技能即使带有权限声明文件，本期也不会生效，需要有告警提示。如果只做注册表注入而不加这个分支，远端技能同样会被放行，授权结果相同，但属于意外放行，不应作为最终状态。
- 后续：如果之后要支持远端技能携带权限声明，需要让闸门经 sys_operation 从沙箱读取清单并校验，届时 trust 取 OTHER（沙箱目录不在 prebuilt / builtin 的信任快照内，`interface_deep.py:7404-7405`），非低风险的变更走审批。这部分不在本期范围。
- 实现体现：§5.9 安全与授权边界、§6 I-04；验收 V-04。
- 确认依据：待决 Q1。本条的建议值与初稿不同：初稿建议"trust 取 OTHER 并走审批"，评审核对代码后发现审批只在技能带有权限声明时才会触发，已按实际情况改写（见 §10）。

#### D-05 远端技能的目录树（待决 Q2）

- 选择与依据：`_skill_layout_metadata` 是本地 pathlib 走盘（`skill_tool.py:430`），对沙箱路径优雅降级（空树 + partial errors，不抛，`:267-280`）。建议经 sys_operation 的 `list_files` / `list_directories` 列举远端目录树（接口已核实存在，见 A3），列举失败时降级并注明。
- 代价：列举方案需要上游修改目录树的实现；降级方案下模型看不到目录结构。
- 实现体现：§5.2、§6 I-01；验收 V-01（目录树断言）。

#### D-06 F_06 prompt-section SPI 处置（待决 Q3）

- 选择与依据：建议保留为通用引导词注入口（非技能专用），技能清单用途移除、示例迁移。依据：SPI 本身对别的引导词仍有价值，可疑的是"用它当技能访问机制"。
- 代价：取决于 F_06 的合入状态。F_06 未合入时没有迁移成本；F_06 已合入或部署时，`ext_skill_catalog` 扩展需要迁移到 SkillMeta SPI。
- 实现体现：§7 兼容与迁移；验收 V-07。

#### D-07 远端技能的路径按沙箱规则拼接

- 选择与依据：`skill_tool` 和 `list_skill` 为远端条目拼接路径时，使用沙箱的路径规则，不使用脑侧操作系统的规则。依据：现有拼接写法 `str(Path(skill.directory) / relative_file_path)`（`skill_tool.py:397`；`list_skill.py:108` 是同样的写法）在 Windows 脑侧上会把 `/` 输出成 `\`，而沙箱读取接口原样转发、不做纠正（A4）。agent-core 提交 `e0aa0f49b` 已经为模型直接调用的文件工具修正过同类问题，但 `skill_tool` 不经过那一层。
- 代价与成立条件：上游需要在两处拼接点区分远端条目。同时，SkillMeta 在注册时校验 `sandbox_path` 必须是以 `/` 开头、不含反斜杠和盘符的绝对路径（见 §5.2），把格式问题挡在注册阶段。
- 替代做法：限定脑侧只支持 Linux，并在部署说明中写明。这样不需要修改拼接，但 Windows 脑侧上无法加载沙箱技能。
- 实现体现：§5.2 的路径处理与 SkillMeta 校验；验收 V-09。

#### D-08 只读声明采用声明式，提示词由平台生成（2026-12-03 设计调整）

- 选择与依据：扩展通过 `SkillMeta.read_only` 声明某个沙箱技能的目录是否为只读挂载；存在声明为只读的技能时，平台在系统提示词中注入一段固定文案（中英文由平台维护），列出只读目录并说明不要修改、需要变更时告知用户。依据有三点：(1) 与 D-02 一致，扩展只提供结构化数据，提示词由平台负责；(2) 只读标记与技能路径放在一起声明，避免清单与提示词两处表述不一致而给模型错误信息；(3) 文案由平台统一维护，位置固定在技能执行规范之后。
- 适用范围：标记只对沙箱技能有意义。本地上传的技能不经过 `SkillMeta`，仍然可以修改和优化重写。沙箱技能默认可写，只有扩展明确声明只读时才产生提示词。
- 代价与成立条件：平台新增一个提示词 rail（`RemoteSkillReadOnlyPromptRail`）并装配到 deep、code 和子代理；flash 不包含。文案的灵活性有限，部署特有的额外说明不在此列。
- 与初稿的关系：初稿（及 F_06）约定只读声明由扩展通过通用的提示词段扩展口以自由文字注入。本条取代该做法：只读声明不再依赖提示词段扩展口。Q3 中"保留提示词段扩展口"的决定不受影响，但该扩展口不再承担只读声明。
- 实现体现：§5.1 的 N-RO、§5.2 的 `SkillMeta.read_only`、§5.6；验收 V-14。
- 确认依据：用户于 2026-12-03 确认采用此方案（见 §10）。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
|---|---|---|---|
| R-01 / D-01 维持 F_06 提示词例外 + 收紧门控 | 不动工具层，仅把例外按注册表非空门控 / 限定作用域 | 治理永久旁路仍在、提示词两套制度仍在、边界仍靠模型推断；只消除"无条件削弱"，不解决根因 | 上游改动不可行（PR 周期 / 兼容风险）时作为回退止血管 |
| R-02 / D-03 不改 agent-core，在 swarm 侧把远端技能加进技能列表 | 两种做法：monkeypatch core 的扫描函数；或继承 `SkillUseRail` 并覆盖刷新方法 | monkeypatch 违背技术参考和 harness 铁律 7，否决。继承并覆盖不违反该规则，仓内已有很多继承 agent-core rail 的做法，但被覆盖的是 core 的内部方法，会随上游变化而失效；而且路径拼接、目录树、授权闸门三处问题仍然要另外处理 | 作为上游改动合入之前的临时过渡，并限定使用期限；上游合入后替换为正式的注入口 |
| R-03 / D-01 脑侧本地 stub 目录 | 给每个沙箱技能建本地占位目录骗过扫盘 | 违背零落盘前提；skill.directory 会是本地路径 → 读取路由错误；stub 内容 staleness | 无（与部署前提冲突） |
| R-04 / D-02 复用 SkillSourceExtension | 用既有技能源 SPI 取 meta | 它是市场 / 分发链（搜索 → 下载 ZIP → 验签 → **安装到本地工作区**，`extensions/sdk/skill_source.py:5-7`），用它会脑侧落盘；非运行时 meta 源 | 无（职责不符） |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 承担行为 | 不承担 |
|---|---|---|
| agent-core 技能原语 | SkillUseRail provider 注入与发现合并；Skill 远端标记及其在会话基线中的保存和恢复；skill_tool 和 list_skill 对远端条目按沙箱规则拼接路径；目录树对远端条目经 sys_operation 列举；授权闸门对远端条目的显式分支 | 不感知安装账本（仍由 swarm 管）；不取 meta（meta 由 swarm 喂） |
| extensions（本仓） | SkillMeta SPI 契约 + registry 冻结 meta 清单 | 不渲染提示词、不决定访问机制 |
| server/runtime/agent_adapter | 装配期读 registry → 构造 provider → 喂 SkillUseRail（deep/code/子代理）；只在 deep / code 的装配路径上注入，不注入 flash 的技能组件 | 不新建平行技能注册表 |
| server/runtime/skill | S_01 N1 / N2 的演进说明（远端技能不进安装账本，存在性来源是扩展 meta） | 不管 core 扫盘实现；不为远端技能建立安装记录 |
| agents/harness | 删 skill_protocol 例外 bullet；ext_ 清单段处置 | 不改全称加载规则本身 |

**关键不变量（目标）：**

- N1′（对 skill S_01 N1 的补充）：远端技能不是安装在脑侧的技能，不进入 `SkillManager` 账本；它的存在性只来自扩展提供的 meta，启用 / 停用沿用同一份名单。
- N2′（演进版，替代 skill S_01 N2）：core 技能原语认"本地目录 ∪ 显式 meta 条目"；meta 条目目录可为沙箱路径，无需本地 SKILL.md；provider 为空时退化为纯扫盘（现状）。
- N-READ：技能正文读取一律经 sys_operation（沙箱模式路由沙箱），脑侧不落盘内容。
- N-ACT：技能加载成功必触发归属（`set_current_skill_name`），沙箱技能与本地技能同语义。
- N-ZERO：无 meta provider 注册时，提示词 / 工具 / 治理行为与 F_06 之前的基线完全一致（零影响）。
- N-SINGLE：SKILL.md 正文的加载只有一个入口 skill_tool，不保留 read_file 直读沙箱技能 SKILL.md 的平行路径。技能目录下的参考文件和脚本仍通过 read_file / bash 访问，与本地技能一致。
- N-FILTER：启用 / 停用名单对远端技能同样生效。远端条目在名单过滤之前合并；SkillMeta 的 name 必须与 sandbox_path 的最后一段相同，因为名单过滤是按目录名判断的（`skill_use_rail.py:668-674`）。
- N-PATH：远端技能的路径一律按沙箱的路径规则拼接，不受脑侧操作系统影响（D-07）。
- N-RO：只读提示词只依据 `SkillMeta.read_only` 生成，文案由平台维护；没有声明为只读的沙箱技能时不产生任何提示词，行为与没有这项能力时一致（D-08）。

### 5.2 关键类与函数设计

> 以下 agent-core 符号为**目标设计**（上游 PR 待提交）；本仓符号标注新增 / 修改。当前实现事实见 §2.1 代码锚点。

#### 5.2.1 关键类

| 类 / 所属模块 | 变更类型与可见范围 | 职责与边界 | 关系 |
|---|---|---|---|
| `SkillMeta`（本仓 `extensions/sdk/skill_meta.py`） | 新增；公开 frozen dataclass | 一个远端技能的脑侧 meta：name / sandbox_path / description / read_only | 由扩展产出，registry 冻结，装配转成 core Skill |
| `SkillMetaSourceExtension`（本仓 `extensions/sdk/skill_meta.py`） | 新增；公开 ABC（BaseExtension） | 用户实现取数：`fetch_skills() -> list[SkillMeta]`；注册期调用一次、纯数据无 IO | 与扩展包已有的 SkillSourceExtension 同款注册模式 |
| `Skill`（agent-core `core/single_agent/skills/skill_manager.py:11`） | 修改；公开 pydantic BaseModel | 现仅 name/description/directory；**增加远端标记 `remote: bool = False`**，供路径拼接、目录树、授权闸门区分远端；标记随会话基线保存和恢复 | SkillUseRail 发现视图元素 |
| `SkillUseRail`（agent-core `harness/rails/skills/skill_use_rail.py`） | 修改；公开 | `__init__` 增可选 `skill_meta_provider: Callable[[], list[Skill]] \| None`；`_prepare_skills` 在名单过滤之前合并扫盘结果与 provider 结果；会话基线保存和恢复远端标记；`get_skills_for_session` 对远端条目优先使用当前的对象 | 构造期由 swarm 装配注入 provider |
| `SkillTool`（agent-core `harness/tools/skills/skill_tool.py`） | 修改（路径拼接、目录树）；公开 | 解析 / 读取 / 归属的逻辑不变；对远端条目，读取前的路径拼接改用沙箱规则（D-07），`_skill_layout_metadata` 经 sys_operation 列举目录树（Q2）或降级注明 | get_skills 已由 SkillUseRail 喂 |
| `ListSkillTool`（agent-core `harness/tools/skills/list_skill.py`） | 修改（路径拼接）；公开 | auto_list 模式下返回给模型的 SKILL.md 路径，对远端条目按沙箱规则拼接（现 `:108` 是同样的本地拼接写法） | 与 SkillTool 共用远端路径拼接逻辑 |

##### SkillMeta（本仓新增，目标契约）

```python
@dataclass(frozen=True)
class SkillMeta:
    name: str                  # 技能名，进程内唯一；必须与 sandbox_path 的最后一段相同（见 N-FILTER）；与本地技能同名时见 §5.8
    sandbox_path: str          # 沙箱内技能目录绝对路径（与 launcher 挂载一致，A2）
    description: str = ""      # 一句话描述，进 skills 段供模型选择
    read_only: bool = False    # 目录为只读挂载时声明为 True；平台据此生成只读提示词
```

- 构造与生命周期：扩展 `fetch_skills()` 产出 → registry 注册期校验并冻结（拷贝为不可变快照）→ 进程级存续，重启刷新（Q5）。
- 校验：name 非空且符合技能名惯例。sandbox_path 必须是以 `/` 开头、不含反斜杠和盘符的绝对路径：沙箱是 Linux 环境，其他形式的路径在那里无法定位文件，应在注册时就拒绝。name 必须与 sandbox_path 的最后一段相同（原因见 N-FILTER）。违例抛 `ValueError`，该扩展加载失败，不影响其他扩展。
- 字段取舍：早期草案中的 source_id / version / fingerprint 已删除（2026-12-03）。它们是为"远端技能携带权限声明"预留的身份信息，而 Q1 已确定本期不支持权限声明，这三个字段没有任何使用者：version / fingerprint 从未映射到任何地方，source_id 映射到的 `Skill.source` 也走不到任何消费方（远端技能在授权路径解析时直接返回"无法解析"）。公开接口只保留有实际作用的字段，将来支持权限声明时再随新契约加回。

##### SkillMetaSourceExtension（本仓新增）

```python
class SkillMetaSourceExtension(BaseExtension, ABC):
    @abstractmethod
    def fetch_skills(self) -> list[SkillMeta]:
        """注册期调用一次；纯数据、无 IO（取数在扩展内部完成）。"""
```

##### SkillUseRail provider hook（agent-core 目标改动）

- `__init__(..., skill_meta_provider: Callable[[], list[Skill]] | None = None)`：可选，缺省 None → 纯扫盘（N-ZERO）。接口不带会话参数，v1 的清单是进程级的（Q5）。
- `_prepare_skills`：远端条目在名单过滤**之前**与扫盘结果合并。现有的顺序是先收集、再按名单过滤（`skill_use_rail.py:477`），合并点放在过滤之前，启用 / 停用名单才会对远端技能生效。同名冲突策略见 §5.8。
- 会话基线：基线在会话首轮保存（`:1025-1042`）、恢复时读回（`:992-1012`），现在只保存 name / description / directory，恢复出来的对象没有远端标记。需要把远端标记和来源一起保存，并在恢复时带回。同时，`get_skills_for_session`（`:962-979`）对仍在当前列表中的名字，要改为优先使用当前的对象，而不是基线里的旧对象，这样续跑或恢复后的会话里沙箱技能仍按远端处理。按名字合并的逻辑本身不需要修改：远端条目进入当前列表后，现有的合并逻辑会保留它们。
- `skills_meta` property 自然含远端条目 → resolver / skills 段 / list_skill 自动可见（发现合并无需额外改渲染）。
- 路径处理：`skill_tool`（`:397`）和 `list_skill`（`:108`）对远端条目使用沙箱的路径规则拼接（D-07）。
- 与 flash 隔离：flash 的技能选型读取同一个技能列表，并对技能目录做宿主本地的路径操作（`flash/skill_selection/loading.py:112`、`rail.py:285`）。provider 只在 deep / code 的装配路径上注入，不注入 flash 的技能组件。

### 5.3 接口定义与消息契约

| 入口 | 调用方 / 消费者 | 输入与成功结果 | 失败语义 |
|---|---|---|---|
| `SkillMetaSourceExtension.fetch_skills()` | registry 注册期 | 无参 → `list[SkillMeta]`（空列表 = 不提供） | 抛异常 → 该扩展加载失败（fail-fast），不影响其他扩展 |
| `registry.register_skill_meta_source(ext)` | 扩展 `register_extensions` | 校验 + 冻结 meta；进程内 name 去重 | 违例 / 重名 `ValueError` |
| `registry.list_skill_meta() -> list[SkillMeta]` | 装配期 provider 构造 | 冻结清单快照 | registry 未初始化 → 空（装配 fail-open，N-ZERO） |
| `SkillUseRail(skill_meta_provider=…)` | agent_adapter 装配 | provider 返回远端 Skill 列表 | provider 异常 → 告警 + 空远端视图（不阻断本地技能） |
| `skill_tool(skill_name, relative_file_path)` | 模型 | 调用前经授权闸门裁决（远端技能按 Q1 处理）→ 解析（含远端）→ 按沙箱规则拼接路径 → 沙箱读取 → 正文 + 归属 | not found / 读取失败沿用现有语义。本期远端技能不带权限声明，按 Q1 的建议值不会出现审批；基础权限策略对 `skill_tool` 的拒绝规则照常适用 |

SkillMeta 字段见 §5.2.1。注册契约（进程级 / 静态冻结 / name 唯一）沿用 F_06 prompt-section 同款语义，降低扩展作者心智负担。

### 5.4 配置与能力控制

- 扩展 manifest `capabilities` 登记 `skill-meta-source-v1`（advisory，沿用 F_06 loader 不强校验 capabilities 的现状）。
- 装配门控：registry 有 meta 清单才构造 provider；无则 SkillUseRail 走纯扫盘（N-ZERO）。
- 生效时机：注册期冻结，重启刷新（Q5）；热重载经 SkillUseRail 原位更新约定（skill S_05：skill_mode/disabled 原位改不重建）——provider 随装配重建注入，远端条目不被热重载丢弃（需验证 V-05）。
- 版本兼容：`skill_meta_provider` 是 agent-core 的新增参数，本仓通过更新依赖版本来获得它。如果需要兼容尚未包含该参数的 agent-core，装配时可以沿用现有的能力探测写法（`interface_deep.py:7318-7322` 处理 `enabled_skills` 参数的方式：先带新参数构造，遇到 `TypeError` 再去掉新参数重试）。是否需要这层保护，由实现时根据是否允许混用版本来决定。

### 5.5 数据模型与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建 / 更新 / 释放 |
|---|---|---|---|
| 技能 meta | 脑侧技能表示（name/沙箱路径/描述/身份） | 扩展产出 → registry 冻结快照 | 注册期创建；进程级；重启刷新 |
| 技能内容（SKILL.md/脚本） | 手侧权威内容 | **沙箱**（ro 挂载） | 平台/业务侧维护；脑侧不落盘 |
| 发现视图（skills_meta） | 本地 ∪ 远端合并 | SkillUseRail 实例 | 扫盘 + provider 每轮刷新 |
| 会话基线 | 会话首轮可见的技能及其远端标记 | 会话状态（`skill_use`） | 会话首轮保存；恢复时读回 |
| 技能归属（活跃状态） | 加载后当前会话的活跃技能，远端技能与本地技能同语义 | 会话状态与技能活跃状态文件（skill S_01 N5） | 加载成功时建立；按现有活跃状态的生命周期清理 |
| 授权身份 / trust | 本期不涉及：远端技能不携带权限声明，不建立授权（Q1 建议值） | — | — |

### 5.6 受影响的现有功能与处置

远端技能进入技能列表并经过 `skill_tool` 之后，下面这些现有功能会开始看到远端技能。实现时逐项核对，并按表中的处置方式处理。

| 功能 | 位置 | 对远端技能的处置 |
|---|---|---|
| 技能加载的授权闸门 | agent-core `skill_authorization_rail.py`（本仓的薄适配在 `agents/harness/common/rails/skill_authorization_rail.py`） | 增加识别远端条目的分支，按"无声明"显式放行（Q1） |
| 只读提示词 | 本仓 `agents/harness/common/rails/skill_read_only_prompt_rail.py`（`RemoteSkillReadOnlyPromptRail`，段名 `remote_skill_read_only`，段位 46） | 新增。每次模型调用前读取声明为只读的沙箱技能，生成平台维护的中英文提示词；没有只读技能时移除段落、不产生内容。deep、code 与子代理装配，flash 不装配 |
| 子代理技能授权 | 本仓 `agents/harness/common/tools/subagent_executor/authorization.py:250`（解析器读取技能列表） | 沿用。子代理加载远端技能时走同一套闸门逻辑，需要验证（V-10） |
| 技能活跃状态与完成 | 本仓 `agents/harness/common/rails/skill_active_state.py` | 沿用，远端技能与本地技能同语义，需要回归 |
| 技能使用统计 | 本仓 `agents/harness/common/rails/skill_sleep_rail.py` | 沿用；需要确认它不会按技能目录对脑侧文件做读写 |
| symphony 编排检测、收尾判定 | 本仓 `agents/harness/common/rails/symphony/orchestration_rail.py`、`last_iteration_finalize_rail.py` | 沿用，需要回归 |
| 技能生命周期事件、上下文压缩后的技能内容重注入、技能演进、使用信号采集 | agent-core `harness/rails/skills/`、`core/context_engine/processor/forked/compressor/reinjection/builders.py`、`harness/rails/evolution/`、`agent_evolving/`、`rsi/` | 沿用。按技能目录的用法检索，没有发现这些代码在宿主机上写技能目录；技能演进相关的 rail 没有逐个审计，实现时需要确认它们不会对沙箱路径做宿主侧的写入 |
| 技能管理（安装、卸载、列表） | 本仓 `server/runtime/skill/skill_manager.py` | 不受影响。它不读取技能列表，只管理账本中的本地技能；远端技能不会出现在管理结果里，也不能通过管理面卸载 |
| flash 技能选型 | 本仓 `agents/harness/flash/skill_selection/` | 不受影响，前提是 provider 不注入 flash 的技能组件（见 §5.2） |
| 树检索的可见性来源 | 本仓 `server/runtime/agent_adapter/interface_deep.py:5995`（`_visible_skill_names_for_list_skill`，只扫描本地目录） | 不改动。远端技能不会出现在检索树里；启用检索时需要经 `skill_tool` 直接按名称加载。这是 skill S_05 N8（三方技能视图一致）的有意例外，已登记在该 spec |
| 团队成员的技能组件 | agent-core `openjiuwen/agent_teams/rails/team_skill_use_rail.py`（`TeamSkillUseRail`） | 不接入 provider，团队成员本期看不到远端技能（Q4） |

### 5.7 正常执行流程

```mermaid
sequenceDiagram
  participant EXT as 用户扩展
  participant REG as ExtensionRegistry
  participant ASM as agent_adapter
  participant SUR as SkillUseRail
  participant M as 模型
  participant ST as skill_tool
  participant SB as 沙箱(sys_operation)
  participant AU as 授权rail
  EXT->>REG: fetch_skills() → [SkillMeta]（注册期冻结）
  ASM->>REG: list_skill_meta()
  ASM->>SUR: 构造 skill_meta_provider 注入
  SUR->>SUR: 发现 = 扫盘 ∪ meta → skills 段合并渲染
  M->>AU: skill_tool(skill_name=csv-summary)
  AU->>AU: 闸门裁决：识别远端条目，按无声明放行（Q1）
  AU->>ST: 放行，继续执行工具
  ST->>SUR: get_skills_for_session → 解析 name→沙箱目录
  ST->>ST: 按沙箱规则拼接路径（D-07）
  ST->>SB: operation.fs().read_file(沙箱/SKILL.md)
  SB-->>ST: 正文
  ST->>ST: set_current_skill_name（归属）
  ST-->>M: 正文 + 目录树（Q2）
  M->>SB: 后续 bash 执行脚本（归属到该技能，经通用权限裁决）
```

1. 注册期：扩展取 meta，registry 校验冻结。
2. 装配期：adapter 读 registry 构造 provider，喂 SkillUseRail（deep/code/子代理汇聚点）。
3. 发现期：skills 段渲染本地 ∪ 远端（auto_list 模式 list_skill 同源）。
4. 加载期：模型调用 skill_tool(name) → 授权闸门在调用当时裁决（远端技能按 Q1 处理）→ 解析出沙箱目录 → 按沙箱规则拼接路径 → sys_operation 读沙箱 → 正文 + 归属。
5. 执行期：后续的工具调用归属到该技能，照常经过通用权限裁决，在沙箱中执行。

### 5.8 异常、中断与重试处理

- **meta 取数失败**：扩展加载失败（fail-fast），不影响其他扩展；已注册 meta 不受影响。
- **provider 运行期异常**：告警 + 空远端视图，本地技能照常（fail-open，不阻断对话）。
- **沙箱读取失败**：skill_tool 返回现有错误语义（`read_file_result.code != 0` → error），模型可见失败原因。
- **同名冲突**（远端 meta 的 name 与本地扫盘技能同名）：建议**本地优先，远端条目跳过并告警**，避免远端技能覆盖本地的同名技能。现有的去重规则是保留先加载的条目（`skill_use_rail.py:646-666`），把远端条目排在扫盘结果之后合并，就能得到这个结果。多个扩展之间的重名由 registry 在注册时拒绝。该策略待确认，可以和 Q1 分开决定。
- **授权拒绝**：本期远端技能不带权限声明，按 Q1 的建议值不会触发审批。基础权限策略对 `skill_tool` 的拒绝规则，照常适用于远端技能。以后如果支持远端技能携带权限声明，审批被拒绝时沿用现有的处理方式（拒绝指纹 / force_finish 收口，harness S_13）。
- **取消 / 中断**：沿用现有工具中断语义；归属随技能加载建立，中断不产生孤儿（harness S_19）。
- **沙箱技能带有权限声明文件**：本期不生效。闸门记录告警，说明该技能的权限声明不受支持（Q1）。
- **Windows 脑侧上的路径**：D-07 落地之前，读取会因为路径分隔符不正确而失败，错误由沙箱读取接口返回，模型可以看到；D-07 落地后不再出现（V-09）。
- **会话续跑或恢复**：远端标记随会话基线保存和恢复。旧会话的基线里没有远端技能，按现有逻辑处理，不需要迁移（见 §7）。

### 5.9 安全与授权边界（Q1）

- 裁决时机：授权闸门（`SkillAuthorizationRail`）在模型调用 `skill_tool` 的当时裁决（`before_tool_call`，agent-core `skill_authorization_rail.py:842`），先于读取和激活。
- 对远端技能的处理（建议值，待 Q1 确认）：远端技能本期不携带权限声明。闸门识别出远端条目后，按"无声明"显式放行并记录日志，不建立授权。沙箱内存在权限声明文件时给出告警，说明本期不支持。
- 为什么不能依赖现有行为：闸门读取技能清单的方式是在脑侧本地读文件（`:482-503`），对沙箱路径读不到，于是进入"清单读不到"的放行分支（`:888-898`）。如果只做注册表注入，远端技能就是这样被放行的：结果与建议值相同，但这属于意外放行，而且每次加载都会记录一条告警。
- 可信来源：**不把"沙箱目录存在"或"meta 已注册"当作授权证明**。扩展是受信任的进程内代码，由它决定哪些技能进入列表。远端技能不获得任何额外权限，后续的工具调用照常经过通用权限裁决。
- 身份信息：本期远端技能不建立授权身份，`SkillMeta` 也不提供来源 / 版本 / 内容指纹字段（见 §5.2.1 的字段取舍）；以后支持权限声明时，再设计如何经 sys_operation 从沙箱读取清单并校验。
- 隔离：沙箱的只读挂载和沙箱策略是物理边界；授权闸门是技能级的治理边界。两者叠加，互不替代。

### 5.10 跨仓适配（agent-core 上游 PR + 本仓接线）

- 上游改动面（Q6）：① `SkillUseRail` 增加 `skill_meta_provider` 参数，在名单过滤之前合并，并在会话基线中保存和恢复远端标记；② `Skill` 模型增加远端标记和来源；③ `skill_tool` 和 `list_skill` 对远端条目按沙箱规则拼接路径；④ 目录树对远端条目经 sys_operation 列举（Q2）；⑤ 授权闸门对远端条目的显式分支（Q1）。读取通道和归属钩子不改。
- 本仓接线：SkillMeta SPI、registry、装配时构造 provider、提示词清理；并按 §5.6 逐项核对受影响的功能。
- 接入顺序：上游 PR 合并并发布新版本 → 本仓更新依赖版本并做兼容审计 → SPI 与装配 → 闸门对远端条目的显式处理 → 提示词清理 → 根据 F_06 的合入状态收窄或迁移。
- 真实联调边界：单元测试和模拟的 sys_operation 可以证明解析、合并、归属这些逻辑；真沙箱端到端（V-08）证明读取路由、模型发现和执行，需要 Linux 和 jiuwenbox；Windows 脑侧的路径拼接单独验证（V-09）。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
|---|---|---|---|
| I-01 | agent-core `skill_use_rail.py` / `skill_manager.py`（Skill 模型）/ `skill_tool.py` / `list_skill.py` | provider 参数与名单过滤前的合并；Skill 远端标记及会话基线的保存和恢复；远端条目按沙箱规则拼接路径；目录树经 sys_operation 列举（Q2 / Q6） | 上游 PR；V-01 / V-05 / V-09；版本升级 + 兼容审计 |
| I-02 | 本仓 `extensions/sdk/skill_meta.py`（新） | SkillMeta + SkillMetaSourceExtension + 校验 | D-02；V-01 |
| I-03 | 本仓 `extensions/registry.py` | register_skill_meta_source / list_skill_meta（冻结快照，修正 F_06 content 可变 P3-2） | I-02；V-01/V-05 |
| I-04 | agent-core `skill_authorization_rail.py`（与本仓的薄适配 `agents/harness/common/rails/skill_authorization_rail.py` 一起核对） | 闸门识别远端条目的显式分支：按"无声明"放行并记录日志；沙箱内存在权限声明文件时给出告警（Q1） | I-01；V-04 |
| I-05 | 本仓 `agent_adapter/`（deep/code/子代理汇聚点） | 装配期构造 provider 喂 SkillUseRail；热重载不丢远端 | I-01/I-03；V-01/V-05 |
| I-06 | 本仓 `agents/harness/common/rails/skill_protocol_prompt_rail.py` | 不需要执行：协议例外属于 F_06，从未进入任何提交 | — |
| I-07 | F_06 的范围处置（Q3） | 已处置：F_06 于 2026-12-03 整体丢弃，没有需要迁移的扩展 | V-07 不需要执行 |
| I-08 | 测试 | 解析 / 合并 / 名单过滤 / 归属 / 会话恢复 / 零影响 / 异常 / 兼容 / Windows 脑侧路径 / 真沙箱 | V-01–V-13 |
| I-09 | 文档同步 | §6.2 | 与代码同 PR |
| I-10 | 受影响的现有功能（§5.6） | 逐项确认处置方式并补充回归用例；重点确认技能演进相关的 rail 不会对沙箱路径做宿主侧的写入 | I-01；V-04 / V-10 |

顺序：I-01 与 I-04（上游）先行 → I-02 / I-03（SPI）→ I-05（装配）→ I-10（核对受影响的功能）→ I-07 → I-06 → I-08 / I-09。I-06（删除协议例外）排在 I-07（收窄或迁移 F_06 的技能清单部分）之后，是为了避免出现"协议例外已经删除、但沙箱技能还不能经 skill_tool 加载"的空档。上游未合并之前，本仓侧可以先完成 SPI 契约和测试骨架（标注未接线），不预填实施结论。

### 6.2 文档同步

- spec：skill [S_01](../../runtime/skill/docs/specs/S_01_overview-and-boundaries.md) N2 演进为 N2′，并补充 N1 对远端技能的说明（N1′）；[S_05](../../runtime/skill/docs/specs/S_05_agent-skill-rails.md) 装配 / 可见性条目；harness [S_13](../../../agents/harness/docs/specs/S_13_subagent-authorization-and-approval.md) 若子代理装配变化同步；skill_protocol 例外删除后 S_05 加载规范条目回退。
- 架构 / 模块约定：skill AGENTS"core 只认目录"铁律演进；harness AGENTS 公开入口 / 装配点登记 provider。
- 其他入口：`docs/zh/Provider扩展.md` 增 SkillMeta SPI 用户面节；F_06 的技能清单示例和 README 按其合入状态收窄或迁移；F_06 回写与本文的关系说明（本文确认后）。
- 开发计划：本文 §8 验收为唯一来源；实施进度由 jw-dev 补进本文后部。

## 7. 兼容与迁移

- **影响对象**：F_06 中的技能清单部分（`ext_skill_catalog` 示例和协议例外）；旧会话的技能基线；既有的本地技能链。
- **F_06**：已整体丢弃，从未部署，不存在需要迁移的扩展，V-07 不需要执行。
- **旧会话的技能基线**：旧会话的基线里没有远端技能，按现有逻辑处理，不需要迁移。新会话的基线保存远端标记，恢复时读回（I-01）。
- **零影响回退**：不注册提供 meta 的扩展，技能列表就回到纯本地扫盘的状态（N-ZERO）。上游的 provider 参数缺省为 None，不传该参数的调用方行为不变。
- **回退边界**：关闭这项能力的方法是不注册提供 meta 的扩展。F_06 的"提示词清单 + read_file"做法已丢弃，不作为回退路径。

## 8. 验证设计与通过条件

> 本章只定义预期与通过条件；实际执行 / 结果 / 证据由 jw-dev 补进后部。沿用 F_06 验证分层（单测 / 模拟 / 真实装配 / 真沙箱）。

| 验证 ID | 场景 / 前置 | 操作 / 入口 | 预期 / 通过条件 | 层级与环境 |
|---|---|---|---|---|
| F_07-V-01 | 注册 meta provider（沙箱技能 csv-summary） | 真实装配 agent，模型调 skill_tool(name) | 解析到沙箱目录；按沙箱规则拼接路径；经 sys_operation 读回正文；目录树按 Q2 处理；`set_current_skill_name` 触发 | 单测 + 模拟 sys_operation + 真实装配 |
| F_07-V-02 | 本地 + 远端技能共存 | 渲染 skills 段 / list_skill | 单一清单含两类技能；无 ext_ 平行清单 | 单测（真实 SystemPromptBuilder） |
| F_07-V-03 | 提示词清理后 | 渲染 skill_protocol 段 | 全称加载规则在位；**无例外 bullet**；9 条执行规范计数不变 | 单测（协议抽取 + flash 守卫回归） |
| F_07-V-04 | 沙箱技能加载后执行 bash（Q1 建议值） | 观察闸门日志和后续的工具调用 | 闸门把该技能识别为远端条目，按"无声明"放行并记录日志：不弹出审批，不建立授权；后续的工具调用归属到该技能；活跃状态可见 | 单测 + 真实装配 |
| F_07-V-05 | 无 provider / 热重载 | 纯扫盘 + reload | 无 provider 时行为与 F_06 之前的基线一致；热重载后远端条目不丢 | 单测（rails 域 + 热重载回归） |
| F_07-V-06 | meta 取数失败 / 沙箱读取失败 / 同名冲突 / 基础权限策略拒绝 skill_tool | 注入故障 | fail-fast / 现有错误语义 / 本地优先并告警 / 拒绝按现有方式收口，不阻断对话 | 单测 |
| F_07-V-07 | F_06 的技能清单部分迁移（仅在 F_06 已合入时需要） | ext_skill_catalog → SkillMeta SPI | 迁移后清单经 skills 段发现、经 skill_tool 加载；通用的提示词段扩展口仍可用（Q3） | 单测 + 示例 |
| F_07-V-08 | 真沙箱端到端 | 自然 query（不点名技能）→ 模型自选 → skill_tool 加载 → bash 执行 → 产物 | 模型经合并清单发现技能、skill_tool 读沙箱 SKILL.md、脚本在沙箱执行、产物落在沙箱工作区；证伪对照（不注册 meta / 清单删项 / 描述不匹配） | 手工，Linux + jiuwenbox |
| F_07-V-09 | Windows 脑侧 | 在 Windows 上运行脑侧，加载沙箱技能 | 发给沙箱的读取路径是以 `/` 分隔的沙箱路径，读取成功；Linux 脑侧的结果相同 | 单测（路径拼接）+ 可选的真实环境 |
| F_07-V-10 | 子代理加载沙箱技能 | 经 create_subagent 创建子代理，子代理调用 skill_tool(name) | 解析和读取与主代理一致；闸门按 Q1 处理；归属在子代理的会话中建立 | 单测 + 真实装配 |
| F_07-V-11 | 会话续跑或恢复 | 会话加载过沙箱技能并保存基线后，恢复会话并再次加载 | 恢复后该技能仍带有远端标记，按远端处理（路径拼接、目录树、闸门） | 单测 |
| F_07-V-12 | 名单过滤 | 启用 / 停用名单中包含远端技能名；企业预置租户传入空的启用名单 | 远端技能遵守名单；空名单的表现与核实结论一致，并有对应用例（A5） | 单测 |
| F_07-V-13 | 注册校验 | sandbox_path 为 `C:\x`、`\workspace\x` 或相对路径；name 与路径的最后一段不一致 | 注册时抛出 `ValueError`，该扩展加载失败，其他扩展不受影响 | 单测 |
| F_07-V-14 | 注册了声明为只读的沙箱技能 | 真实 SystemPromptBuilder + SkillProtocolPromptRail + RemoteSkillReadOnlyPromptRail 渲染提示词（中、英） | 提示词列出只读技能及其路径，排在技能执行规范之后；没有只读技能或 agent-core 不支持时不出现该段 | 单测 |

并发 / 故障构造：provider 异常注入、sys_operation 读取失败模拟、同名冲突构造、授权拒绝路径；真沙箱记录对端版本 / 挂载布局 / 工具调用序列 / 产物。

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对方案的影响 | 已有应对 | 核实方式 |
|---|---|---|---|
| 上游 PR 周期 / 版本升级的兼容风险 | D-03 的成立前提；阻塞 I-01 之后的工作 | 上游改动面保持最小（Q6）；provider 参数缺省 None，向后兼容 | 上游评审 + 兼容审计（imports / 生命周期 / 注册 / 受影响模式） |
| 闸门对远端技能的处理依赖上游改动（Q1） | I-04 之前，远端技能会进入"清单读不到"的分支被放行，属于意外放行 | I-01 与 I-04 放在同一批上游改动中；V-04 断言走的是显式分支 | 上游评审；V-04 |
| 沙箱服务对目录列举的支持不完整（A3） | Q2 的目录树列举不可行，只能降级 | 降级，并在工具结果中注明 | V-08 真沙箱 |
| 沙箱路径与实际挂载不一致（A2） | 读取失败 | 由 skill_tool 现有的错误语义暴露；示例中约定两者一致 | V-08 真沙箱 |
| 按会话隔离沙箱时，清单与当前会话的实际内容不一致（Q5） | 模型可能尝试加载当前会话的沙箱中不存在的技能 | 读取失败由 skill_tool 现有的错误语义暴露；v1 明确清单为进程级 | 部署说明；二期按会话取数 |
| 受影响的现有功能出现未预期的行为（§5.6） | 技能演进等功能可能对沙箱路径做宿主侧的操作 | I-10 逐项核对；V-04 / V-10 | 代码核对 + 回归 |

### 9.2 已知设计限制

- v1 meta 静态注册期冻结、重启刷新（Q5）；进程内不动态刷新。清单是进程级的，不按会话区分；在按会话隔离沙箱的部署下，清单可能与当前会话沙箱的实际内容不一致。
- flash 不覆盖（它的技能选型会对技能目录做宿主本地的路径操作，见 §2.3）；只读提示词同样不装配到 flash。team 成员装配待决（Q4）；AgentTool 通道沿用历史缺口。
- 零落盘保持：内容权威在沙箱，脑侧只有 meta；不解决技能内容向脑侧同步。
- 远端技能本期不携带权限声明，也不建立授权（Q1 建议值，待确认）。携带权限声明并走审批是后续特性。
- agent-core 的「技能」段仍然写着用 read_file 阅读 SKILL.md，它与 `skill_protocol` 中"只能用 skill_tool"的规定并存。这个不一致在 F_06 之前就存在，本方案不处理。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 主题 | 结论 | 修改与依据 |
|---|---|---|---|---|
| 2026-12-02 | 用户（方向）+ hewenjie（起草） | 脑手分离技能访问：F_06 提示词例外 vs 统一 skill_tool | 用户确认方向"统一"；方案细节与 Q1–Q6 待评审 | 本文建立；依据 §2.1 代码事实（core 只认目录 / 读取已 sandbox-routed / 归属钩子已存在） |
| 2026-12-02 | 评审修订（按代码核对；修订人待填写） | 对初稿的代码事实核对与修订 | 仍为草稿，待确认；没有新增任何批准 | 修正 F_06 尚未合入的事实（§1、§7）。核对授权闸门的代码后，发现审批只在技能带有权限声明时触发：D-04 与 Q1 据此改写，Q1 的建议值由"trust 取 OTHER 并走审批"改为"v1 不支持远端技能携带权限声明"。新增 D-07（Windows 脑侧上的路径拼接）。补充会话基线丢失远端标记的问题（§5.2）、名单过滤与合并点（N-FILTER）。更正 flash 的排除理由。新增 §5.6 受影响的现有功能清单。A3 核实为接口已存在。§5 章节重新连续编号，验证项增至 V-13 |
| 2026-12-02 | 用户 | 流程说明核对与开发确认 | 确认流程说明与实际意图一致；按 Q1–Q6 的建议值进入开发。F_06 的未提交文件暂不改动，是否收窄留到开发完成后决定；开发范围同时覆盖 agent-core 与 jiuwenswarm 两个仓库 | 用户在对话中核对流程说明（含列出的推断点）后确认 |
| 2026-12-03 | 用户 | 只读声明的实现方式 | 确认采用声明式方案：由 `SkillMeta.read_only` 声明，平台生成只读提示词；本地技能不受影响。新增 D-08，取代"只读声明经提示词段扩展口以自由文字注入"的初稿做法 | 用户在对话中比较两种方案后确认 |
| 2026-12-03 | 用户 | F_06 的处置与收尾事项 | 丢弃 F_06 的全部未提交改动（本文成为唯一实现）；补 SDK 入口导出、修正示例说明、增加真实组件的组合测试 | 用户在对话中确认 |
| 2026-12-03 | 用户 | 公开接口字段收缩 | 同意删除 `SkillMeta` 的 source_id / version / fingerprint 与 agent-core `Skill.source` | 用户指出这些字段没有实际作用；核对确认三者均无消费方（见 §5.2.1） |
| 2026-12-09 | 用户 | 技能清单的时效（Q5） | Q5 的第一版结论（注册期冻结、重启后刷新）不再适用：清单改为每轮对话向扩展重新获取，平台不对取数的代价提要求。本文中与「注册期冻结」有关的描述以该修订为准 | 用户指出沙箱技能的清单应当随每轮对话更新，与本机模式一致；做法与验证见 [F_08](F_08_skill-sysop-read-unification.md) §8 |

## 11. 参考与交接

- 关联设计 / spec：F_06（初稿方案，已丢弃，未归档）、skill S_01 N1 / N2、S_05、harness S_13。
- agent-core 代码锚点（上游 `decb0ec0` / editable `e0aa0f49`）：`skill_use_rail.py:362-374,477,533,646-674,696,962-1012,1025-1042`、`skill_tool.py:267-280,390-398,415,430`、`list_skill.py:108`、`skill_manager.py:11`（Skill）、`skill_authorization_rail.py:482-503,842-988`、`core/sys_operation/sandbox/fs_operation.py:32-47,123-136`、`core/sys_operation/protocal/fs_protocal.py:115-126`。
- 开发交接：**先确认 Q1–Q6**（尤其 Q1 远端技能与授权闸门的关系、Q6 上游改动面），再按 §6.1 的顺序实施；上游改动先行；验收 V-01–V-13；零影响（N-ZERO）与零落盘（N-READ）是硬约束。
- 关联实施归档：见 §12（开发记录，与本文同一份文档）。

## 12. 开发记录（2026-12-02）

本节记录实际实现、与设计的偏差和验证结果；设计正文（§1–§11）保持不变。两端代码已提交到各自的本地分支，尚未推送。

### 12.1 实现位置

| 仓库 | 位置 | 状态 |
|---|---|---|
| agent-core | 工作区 `D:\agent-core\.agents\worktrees\dsh-fd9ba7e2-f829`，分支 `dsh-fd9ba7e2-f829`（与 jiuwenswarm 开发环境的 `openjiuwen` 指向同一个工作区），基于提交 `e0aa0f49b` | 已提交到本地分支，未推送 |
| jiuwenswarm | 当前开发工作区 | 已提交到本地分支，未推送 |

**agent-core 改动的文件**

- `openjiuwen/core/single_agent/skills/skill_manager.py`：`Skill` 增加 `remote`、`source` 两个字段。
- `openjiuwen/harness/rails/skills/skill_use_rail.py`：`skill_meta_provider` 参数、名单过滤前的合并、会话基线保存和恢复远端标记、`get_skills_for_session` 对远端技能使用当前对象。
- `openjiuwen/harness/tools/skills/skill_paths.py`（新增）：`skill_tool` 和 `list_skill` 共用的路径辅助函数。
- `openjiuwen/harness/tools/skills/skill_tool.py`：远端路径按沙箱规则拼接；远端目录树经 `sys_operation` 列举；远端技能带有权限声明文件时记录告警。
- `openjiuwen/harness/tools/skills/list_skill.py`：远端技能返回的路径使用沙箱形式。
- `openjiuwen/harness/rails/skills/skill_authorization_rail.py`：`remote_skill_detector` 参数、`build_remote_skill_detector`、加载前和加载后的远端分支。
- 测试（新增）：`tests/unit_tests/harness/rails/skills/test_skill_use_rail_remote.py`、`test_skill_authorization_remote.py`、`tests/unit_tests/harness/tools/test_skill_tool_remote.py`、`test_list_skill_remote.py`。

**jiuwenswarm 改动的文件**

- `jiuwenswarm/extensions/sdk/skill_meta.py`（新增）：`SkillMeta`、`SkillMetaSourceExtension`、`validate_skill_meta`。
- `jiuwenswarm/extensions/registry.py`：`register_skill_meta_source`、`list_skill_meta`。
- `jiuwenswarm/server/runtime/skill/remote_skills.py`（新增）：读取注册表清单、构造 provider 和探测器、识别 agent-core 的能力。
- `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`：`_build_skill_rail` 注入 provider，`_build_skill_authorization_rail` 注入探测器。deep、code 和热重载都经过 `_build_skill_rail`。
- `jiuwenswarm/agents/harness/common/tools/subagent_executor/authorization.py`：子代理闸门注入探测器。
- `examples/extensions/skill_meta_source/`（新增）：示例扩展。
- `jiuwenswarm/agents/harness/common/rails/skill_read_only_prompt_rail.py`（新增）：只读提示词 rail；`jiuwenswarm/agents/harness/common/prompt/prompt_builder.py` 增加段位 `SKILL_READ_ONLY_NOTICE`（46）。
- `jiuwenswarm/server/runtime/agent_adapter/deep/rail_factory.py`、`interface_code.py`：只读提示词 rail 的构建函数与装配登记。
- `jiuwenswarm/server/runtime/agent_adapter/interface_flash.py`：`_remote_skill_provider_enabled = False`，flash 不注入技能元数据 provider。
- `jiuwenswarm/extensions/sdk/__init__.py`：导出 `SkillMeta`、`SkillMetaSourceExtension`、`validate_skill_meta`。
- `examples/extensions/skill_meta_source/demo_skills/csv-summary/`（新增）：可直接运行的演示技能（SKILL.md、脚本、样例数据）。
- 测试（新增）：`tests/unit_tests/extensions/test_skill_meta_extension.py`。
- 文档：本文件；skill 模块 S_01、S_05；harness 模块 S_13；`docs/zh/Provider扩展.md` 新增 SkillMeta 一节（追加在文末，没有改动 F_06 已写的内容）。

### 12.2 与设计不一致或设计中没有写明的地方

1. **启用 / 停用名单对远端技能按技能名匹配**（`skill_use_rail.py` 的 `_filter_skills`），本地技能仍然按目录名匹配。注册时要求技能名与沙箱路径的最后一段相同，所以两种匹配的结果相同。
2. **权限声明文件的告警由 `skill_tool` 发出，不是由闸门发出。** 闸门没有访问沙箱的通道。`skill_tool` 在读取成功后检查技能目录下是否存在 `skill_permissions.json`，存在时只记录告警，不改变返回给模型的内容。§5.8 中"闸门记录告警"的表述以这里为准。
3. **闸门的加载后处理增加了一个远端分支。** 设计中只写了加载前的裁决。实现时发现，加载成功后的处理会在脑侧重新解析技能清单，对远端技能必然失败，并且会被记录成"清单不匹配"。现在的做法是：远端技能加载成功后，直接退出上一个技能的临时授权（原因标记为 `remote_skill_no_overlay`），不做清单复核。授权结果与之前相同，日志中的原因变得准确。
4. **路径辅助函数放在独立的模块** `skill_paths.py`，避免两个工具模块互相导入。
5. **子代理不需要额外接线。** agent-core 创建子代理时继承父代理的技能组件（同一个对象），远端技能自动对子代理可见；子代理闸门覆写的两个钩子方法都会被新分支调用到。
6. **树检索看不到远端技能。** 启用 symphony 树检索时，可见性来源只扫描本地目录，远端技能不在检索树里。这已作为有意例外登记在 skill S_05 的 N8，§5.6 也有记录。
7. **A5 已核实**：启用名单为空时不过滤，停用名单照常生效，本地技能和远端技能的行为一致。
8. **只读声明按 D-08 实现。** `SkillMeta.read_only` 默认为否；只有存在声明为只读的沙箱技能、并且 agent-core 支持远端技能时，才注入只读提示词（`remote_skill_read_only` 段，段位 46，紧随技能执行规范）。
9. **评审修复：flash 不再注入技能元数据 provider。** 初版把注入放在 deep 与 flash 共用的 `_build_skill_rail` 里，flash 适配器实际也会被注入，与 §2.3 的"flash 排除"不符。现在由类属性 `_remote_skill_provider_enabled` 控制：deep、code 为 True，flash 为 False。
10. **评审修复：子代理闸门的探测器改由装配层注入。** 初版在 harness 层（`authorization.py`）里直接导入 server 层的 `remote_skills`，依赖方向反了。现在由 `interface_deep.py` 把构造函数经 `remote_skill_detector_builder` 传给授权接线，harness 层不再依赖 server 层。另外，"agent-core 不支持探测器"（存在已注册的沙箱技能时告警一次）与"探测器构造失败"（每次告警）在日志中分开。
11. **路径构造的说明。** 装配时用 `Path(meta.sandbox_path)` 构造 core `Skill.directory`。在 Windows 上它会按宿主规则解析这个沙箱路径，但不影响发给沙箱的路径：agent-core 对远端技能统一按 POSIX 规则输出路径（`skill_paths.py`），并有跨平台的测试。代码中已补充这条说明。
12. **SDK 入口导出**：`jiuwenswarm.extensions.sdk` 的入口文件导出 `SkillMeta`、`SkillMetaSourceExtension`、`validate_skill_meta`，与现有扩展接口的做法一致。
13. **示例说明不再依赖 F_06 的启动器改动**：F_06 丢弃后，启动器示例中没有"技能目录只读挂载"这项功能。示例说明改为：技能由使用者自行放进沙箱，以只读方式挂载时再声明 `read_only`。
14. **agent-core 侧的评审修复**（见 agent-core PR 的后续提交）：路径解析器遇到远端技能时直接返回"无法解析"，沙箱路径不会再被当作脑侧路径读取，也不依赖是否配置探测器；会话基线中同名技能的远端 / 本地属性发生变化时，以当前状态为准。
15. **评审修复：静态检查门禁。** CI 静态检查在本 PR 的改动中命中 6 条，全部来自两处：示例脚本 `summarize.py` 的 5 处 `print`（G.LOG.02），以及沙箱路径校验中一个含 4 个布尔操作数的条件（G.CTL.03）。示例脚本改用 `logging` 输出，沿用仓内命令行脚本的做法（INFO 写 stdout，WARNING 及以上写 stderr，只输出消息本身），命令行输出和退出码不变；没有选择在检查平台为示例目录配置豁免。路径校验拆成具名函数 `_is_canonical_sandbox_path`，判定规则不变，并补充了归一化之后才暴露的非法路径用例。

### 12.3 验证结果

运行环境是 Windows，使用 jiuwenswarm 工作区的虚拟环境；其中的 `openjiuwen` 指向 agent-core 的工作区 `dsh-fd9ba7e2-f829`，也就是本次改动所在的工作区，不需要额外设置加载路径。命令统一为 `python -m pytest <路径> -o addopts="--asyncio-mode=auto" -q -p no:cacheprovider`。

| 范围 | 加载的 agent-core | 结果 |
|---|---|---|
| agent-core：技能组件、工具、闸门和团队技能的相关测试（含新增测试） | 新工作区 | 182 通过，1 跳过 |
| jiuwenswarm：新增测试 `test_skill_meta_extension.py` | 新工作区 | 32 通过 |
| jiuwenswarm：新增测试 `test_skill_meta_extension.py` | 改动前的版本 | 31 通过，1 跳过（需要新能力的那条） |
| jiuwenswarm：装配点周边的回归（扩展、提示词、热重载、子代理、授权闸门等） | 改动前的版本 | 456 通过，1 跳过，1 预期失败 |
| 同上 | 新工作区 | 466 通过，1 预期失败 |
| jiuwenswarm：`tests/unit_tests/agentserver/` 中名称含 skill 的测试 | 新工作区 | 1127 通过，2 失败，6 跳过 |

说明：

- agent-core 跳过的 1 条测试需要创建符号链接，在 Windows 上无法运行，改动前就跳过。
- `test_file_skill_grant_store.py` 的 2 条失败与符号链接和文件原子写有关，在改动前的 agent-core 上同样失败，与本次改动无关。
- 新增的跨仓库测试使用真实的装配入口和真实的 agent-core 技能组件，验证了远端技能与本地技能出现在同一份列表里，并且会话基线保留了远端标记。
- 远端目录树使用内存中的文件系统替身测试，并与同一棵目录树在本地磁盘上的遍历结果逐项比对。
- 单元测试覆盖了 V-01（路径、目录树、读取）、V-02、V-04、V-05、V-06、V-09、V-11、V-13；V-10 和 V-12 只覆盖了装配接线和名单过滤的部分。

**2026-12-03 补充验证**（只读声明与评审修复之后，同样环境下运行）：

| 范围 | 结果 |
|---|---|
| `test_skill_meta_extension.py`（新增只读声明、提示词渲染、flash 排除、探测器注入等用例；之后又加入真实 `skill_tool` + `SkillAuthorizationRail` + `SkillActiveStateRail` 的组合用例，验证远端技能首次加载后归属保留） | 50 通过 |
| 同一文件在改动前的 agent-core（`uv.lock` 锁定的版本）上运行，需要新能力的用例跳过。组合用例原先先导入 agent-core 的新增符号再判断能力，在该版本上因 ImportError 失败；已把能力判断前移到导入之前 | 43 通过，7 跳过 |
| 静态检查门禁的评审修复之后重跑同一文件（新增 4 条路径校验用例） | 新版 agent-core：54 通过；改动前的 agent-core：47 通过，7 跳过 |
| 装配点周边回归（在上一表的基础上加入 `test_code_agent_rail.py`、`test_flash_adapter_rails.py`、`test_flash_skill_protocol_rail.py`、`test_skill_active_state.py`） | 640 通过，1 预期失败 |

其中 V-14（只读提示词的内容与位置）由新增的提示词渲染用例覆盖。

### 12.4 没有执行的项目

- **真沙箱端到端（V-08）**：没有执行，需要 Linux 和 jiuwenbox 环境。沙箱读取、目录列举和模型自行发现技能的行为，目前只有单元测试层面的证据。
- **Windows 脑侧的真实运行**：V-09 只通过单元测试验证了路径拼接，没有在真实的 Windows 脑侧连接沙箱运行。
- **AgentServer 整个进程启动并加载真实扩展包**：没有执行。
- **V-07**：不需要执行，因为 F_06 还没有合入。
- **V-03 中删除协议例外的部分**：不需要执行。协议例外属于 F_06，从未进入任何提交。
- **格式化和静态检查**：按仓库规范没有运行。

### 12.5 遗留

- jiuwenswarm 侧的装配，只有在 agent-core 的改动合入上游、并且 jiuwenswarm 更新了依赖版本之后才会生效。在此之前，注册的技能元数据会被忽略，并记录一条告警。
- F_06 已于 2026-12-03 整体丢弃（备份由用户保管），没有遗留的迁移工作。通用提示词段扩展口随之放弃；以后如果有明确的使用场景，再作为独立特性提出。
- 依赖锁定版本的更新（见上一条）和真实沙箱的端到端验证仍未完成。
- 团队成员、flash、按会话区分的技能清单、远端技能携带权限声明：本期都不支持，与 §2.3 的范围一致。
- 元信息中的需求编号已补充为 #6970；§10 的修订人姓名仍待补充。