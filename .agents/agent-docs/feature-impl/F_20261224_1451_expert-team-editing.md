---
author: joker320
author_email: 1289657568@qq.com
designs: []
design_note: 依据仓外已评审的《JiuwenSwarm 专家/专家团编辑功能方案设计》（2026-12-10 评审轮）；无独立仓内 D 文档。代码注释中的 § 编号与 decision 编号按该方案章节/待决策点编号，内容已收录于本文各节，可在仓内直接解析。
id: F_20261224_1451_expert-team-editing
title: 专家团编辑（agent_groups.update）
type: F
modules: [agent-server, team-agent, web-ui, protocol-contracts]
files: [jiuwenswarm/server/runtime/extension_package_manager.py, jiuwenswarm/server/runtime/agent_adapter/management_requests.py, jiuwenswarm/server/runtime/agent_adapter/management_routes.py, jiuwenswarm/server/runtime/agent_adapter/team_helpers.py, jiuwenswarm/server/runtime/expert_team_batch.py, jiuwenswarm/runtime/service.py, jiuwenswarm/common/schema/message.py, jiuwenswarm/agents/harness/team/persona_lane_sync.py, jiuwenswarm/agents/harness/team/expert_org/launcher.py, jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx, jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentGroupEditor.tsx, jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentGroupDetailPage.tsx, jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/DefinitionDetailPage.tsx, jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/GroupCard.tsx, jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/GroupCatalogPage.tsx, jiuwenswarm/channels/web/frontend/src/components/ui/PageCard/PageCard.tsx, jiuwenswarm/channels/web/frontend/src/features/agentManagement/adapter.ts, jiuwenswarm/channels/web/frontend/src/features/agentManagement/groupClient.ts, jiuwenswarm/channels/web/frontend/src/features/agentManagement/port.ts, jiuwenswarm/channels/web/frontend/src/features/agentManagement/raw.ts, jiuwenswarm/channels/web/frontend/src/features/agentManagement/types.ts, jiuwenswarm/channels/web/frontend/src/features/agentManagement/viewModel.ts, jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json, jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json, jiuwenswarm/channels/web/frontend/tests/agentGroupManagement.test.mjs, jiuwenswarm/channels/web/frontend/tests/agentManagementLayout.test.mjs, jiuwenswarm/tests/unit_tests/server/runtime/test_update_agent_group.py, jiuwenswarm/tests/unit_tests/agents/harness/team/test_persona_lane_sync.py]
---

# 专家团编辑（agent_groups.update）

日期：2026-12-24。记录个人版（WS + web 前端）专家团编辑的实际实施；专家编辑加固（设计 §3.7）随后续 MR，企业版 HTTP 面与授权接线（§3.8/§3.9）为后批，均不在本文范围。

## 功能与决策

### API 契约（§3.1）

`ReqMethod` 新增 `AGENT_GROUPS_UPDATE = "agent_groups.update"`，WS 路由表与无状态前缀路由各加一行；入参 = 创建参数全集 + `id`（必填），复用创建的 payload 组装，不引入第二套 wire 格式；可选 `forceMemberSync`（跳过漂移确认直接保存）与 `language`（zh/en，默认 zh，决定双语指令更新哪个语言面）。

出参：成功 `{id}`；未带 `forceMemberSync` 且检测到源专家漂移时返回 `{needsMemberSync: [...]}` 且一字不落盘。WS 收敛层对该方法的出参原样透传（跳过通用 `payload={}` 收敛），前端据此弹确认框后带 `forceMemberSync` 重试。

错误码（对齐既有团包风格）：`AGENT_GROUP_NOT_FOUND`（id 不存在）、`AGENT_GROUP_NOT_EDITABLE`（非本地创建）、`AGENT_GROUP_DUPLICATE`（改名撞其他包显示名，判重排除自身）、`AGENT_GROUP_INVALID_PACKAGE`（新包校验失败，不落盘旧包无损）；成员校验复用创建错误码。

### 可编辑字段（§3.2）

创建表单字段全集：名称、能力介绍（README 同步重写）、团级指令（原值为双语结构时保留结构、只更新当前语言面，直接覆盖会丢另一面）、负责人/成员（增删成员、换 leader：新 leader 目录换源专家快照并按建团规则重生成双语规则文件，源专家自带 AGENT*.md 时不覆盖）、团级技能、领域标签/这样问我试试看/分类（空值清键，与创建同形）。底层包 id、来源、市场归属不可编辑；版本号系统管理（decision-3）。

### 后端写路径（§3.3）

`update_agent_group`：入参与成员校验（复用创建，锁外；技能名锁外只做形状校验）后，同 id 锁内走完整个读-改-写：守卫（包存在、本地创建、改名判重排除自身）与旧清单读取 → 技能存在性双根校验（包内优先）→ 漂移检测 → `.ag_*` 临时容器搭新包（成员重快照、双语 leader 规则、团级技能、保留式合并清单、README）→ 整包校验（失败即弃临时包，旧包无损）→ 两步 rename 交换（旧包→`.swapbak` 备份、新包→目标；第二步失败从备份回滚）→ 市场记录保留 installed/source 后更新。所有拷贝环节不跟随符号链接。

- **保留式合并**：以现有清单为底，仅覆盖本次编辑拥有的字段；表单不拥有的字段（版本号以外的 tools/rails/未知键）一律保留。
- **decision-3**：清单有版本号则递增最后一个数字段（1.2.3→1.2.4、1.0→1.1），非数字版本原样透传。
- **启动对账**：服务启动在枚举/安装前调 `reconcile_interrupted_package_swaps`——备份存在且目标包缺失或整包校验不过 → 从备份回滚；目标校验通过 → 清备份；`.ag_`/`.at_`/导入临时目录清扫带 mtime 阈值（`_STAGING_SWEEP_MAX_AGE_S`，1 小时），避免共享卷上误删其他写者正在使用的暂存容器。列表枚举忽略 `.` 前缀目录。
- **锁语义**（`package_lock`）：按 `(kind, package_id)` 键，仅更新流程持锁，覆盖整个读-改-写——旧清单读取与漂移检测也在锁内，并发编辑同团时后写者基于先写者已提交的清单重建（版本号连续递增），不会以锁外旧快照覆盖先写者（last-writer-wins）；删除/安装/卸载不持锁，依赖两步交换给读者"整旧或整新"的一致视图 + 启动对账兜底。键含 kind，跨 kind 竞态（如编辑专家同时团快照它）不在此串行，由各流程自身的原子交换约束可见性。threading 锁为进程内锁，前提是单写者进程（WS 处理同步调用 package_manager）。
- **漂移豁免只匹配根级**：播种 leader 规则文件豁免按相对路径精确比对（`AGENT.zh.md` 仅指成员目录根级），深层同名文件（如 `skills/AGENT.zh.md`）属真实内容，照常计入漂移。
- **技能包内优先**：导入包的团级技能可能只存在于包自身 `skills/`（清单注册进包，工作区未必有同名目录）。锁内存在性校验按"被编辑包目录优先、工作区兜底"双根判定，staging 拷贝同源——同名工作区技能不得静默替换包内既有内容，仅包内没有的新增技能取自工作区。校验失败发生在搭暂存包之前，旧包无损。

### 生效时机（decision-2：不热生效）

运行中团队持内存态旧配置不受编辑影响；变更在下次启动/恢复生效，toast 文案明示。冷恢复路径（launcher 的 `_build_enriched_spec` 之后）调 `sync_leader_prompt_lane`：经官方 evolution frontmatter 重写 leader 的 `member_prompt` lane（`baseline_sha256` 留旧值使新 body 判定为 evolved、压过过期 DB 行），以 `propagated_sha256` 幂等去重；手工演化 body 永远优先，符号链接共享工作区的预定义成员跳过（避免一个团的渲染泄漏进其他团），任何异常只告警、绝不失败恢复。池内存活团队不走此路径。

lane 上可能存在运行时追加段——属主指令（batch 流）与群聊 `leader_prompt_suffix`（launcher create）都追加在渲染 prompt 之后，且 spec 重建时未必携带。两层保护：①batch 冷启动流把 sync 调用放在 owner_instruction 追加之后，spec 携带与 build_team 写 lane 时一致的完整 prompt，未编辑时两相等直接跳过，编辑后覆盖写入的 body 自带属主段；②`_sync` 前缀守卫——lane body 以 spec prompt 开头且非本钩子既往写入（propagated 标记与 body 不匹配）时，视为"渲染段未变 + 运行时追加段"，跳过不覆盖；标记匹配（body 就是自己上次写的）时仍可覆盖，人设缩短为旧值前缀的回退编辑照常送达。

### 前端（§3.6）

编辑器复用创建表单增加编辑模式，编辑态不暴露底层 id；入口 = 团卡片"⋯"菜单 + 团详情页按钮（仅"我的 + 本地创建"显示）；`groupClient.updateGroup` 复用创建 payload 组装；回填用团详情透出的成员溯源（每个成员带源专家 id 与角色），技能回填只用 `groupSkills`（团级列表）而非详情卡的成员技能展示并集——并集含成员私有技能名，回传会被校验拒绝；漂移确认弹窗；专家详情页编辑按钮去掉"已安装"前提（decision-4，与卡片条件统一）；编辑/详情拉取带 revision 过期守卫（晚到响应不得把已切走的界面拖回编辑态，"新建团"bump revision 作废 in-flight 请求）；中英文案齐全。保存失败后端保证旧包无损，前端报错并保留表单内容。

persona 语言面往返：详情卡的 `persona` 文本取自双语 instruction 的 zh/cn/en 优先面，卡片同时透出 `personaLanguage`（来源面的键，纯字符串 instruction 为空串）；编辑回填把它带进草稿，保存时作为 `language` 写回来源面（cn 归一为 zh，后端只收 zh/en），界面语言仅是新建/无来源时的兜底——否则英文界面下保存会把回填的中文文本覆盖进 en 面、丢掉原 en 内容。

## 取舍与边界

- **decision-1 选 A（编辑时全量重快照）**：团内成员 == 所选专家最新版，语义与建团一致；代价是只改描述也连带刷新成员（源专家期间改过则属"意外升级"），以保存前漂移确认弹窗缓解，文档明示标准路径 = 编辑源专家 → 团里保存一次。增量保留（B）会让漂移永久化且用户无刷新手段，弃。
- 运行中团队不热生效（decision-2）；热生效需新增推送/重启通道，本期风险大。
- 锁与对账以单写者进程为前提；多写者（共享卷多实例）场景下 staging 清扫靠 mtime 阈值防误删，但同 id 并发写不受跨进程保护——已写入 `package_lock` docstring 作为显式前提。
- `needsMemberSync` 依赖 WS 收敛层的原样透传分支；若未来统一包装出参，确认弹窗链路会断（代码注释已锁定该前提）。
- 交换成功后的备份清理为 best-effort：清理失败只告警不失败本次编辑，残留备份由下次启动对账清除（目标已校验通过 → 走清备份分支）。
- 漂移检测用全量内容 SHA-256，不做 (mtime,size) 预筛：预筛的正确性依赖 mtime 忠实，同尺寸原地改写、时钟回拨、共享卷跨机写入都可能造成漏报，而一次漏报＝未经确认静默覆盖成员修改（decision-1 缓解①失效），风险收益不对称；成员目录树为 KB 级文本，全量哈希代价可接受。
- 群聊 `leader_prompt_suffix` 只在 create 时追加、无处持久化：未编辑的冷恢复由前缀守卫保护，但"编辑过人设 + 群聊团冷恢复"时覆盖写 lane 仍会丢 suffix（spec 重建拿不到它）。batch 流的属主指令无此问题（恢复时可从 spec 重追加）。suffix 的持久化/重建记后续 issue。
- staging 重建只带受管文件（清单/成员快照/团级技能/README），旧包内其他手工放置的文件（如自定义头像）在编辑保存后丢失；成员目录改名（同 member 名换源专家）按"新快照无需确认"跳过漂移弹窗。两处均为检视留档的非阻塞项，待后续 MR。

## 验证基线

[!13062](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13062/discuss) 中，作者在评论 `213356590` 记录了变基目标 `35633887db`。自动检视的 R6 记录（评论 `213678648`）报告在 `7699fe2cbc` 复跑下列两个后端测试文件，共 49 项通过。该复跑仅覆盖后端，前端和手工冒烟的受测提交未单独注明。

后端单测 `test_update_agent_group.py` 33 项通过：字段重写与保留合并、双语指令单面更新、空值清键、守卫与改名判重、两阶段成员同步（漂移报告不落盘、根级播种 leader 规则文件豁免且深层同名文件照常计漂移、强制同步后不再误报、新增成员仍需报告旧成员漂移）、校验失败旧包无痕、暂存容器成功即清、启动对账 4 项（清备份/回滚损坏目标/回滚缺失目标/带阈值清扫且新鲜容器保留）、交换第二步失败回滚旧包、锁键语义（同键串行异键独立）、并发编辑串行化（后写者基于先写者已提交清单重建，版本号连续递增不丢更新）、persona 语言面选择 7 项参数化与详情卡 `personaLanguage` 透出、技能包内优先 4 项（工作区缺失时复用包内技能、同名时包内内容不被工作区替换、新增技能取自工作区、双根都缺失时拒绝且旧包无痕）。`test_persona_lane_sync.py` 16 项通过（新增：未编辑冷恢复保住运行时追加段、自己既往写入后被运行时追加仍不覆盖、编辑后连属主段整体送达、人设回退为旧值前缀照常写入）。

前端 node 测试 `agentGroupManagement.test.mjs` 17 项（含 `personaLanguage` 透传与草稿回填断言）、`agentManagementLayout.test.mjs` 74 项（含 groupClient 语言面写回的源码断言）、`agentManagement.test.mjs` 45 项通过，含漂移确认弹窗与过期响应守卫的源码断言。

手工冒烟：开发栈全编辑链路通过——表单回填、成员漂移确认弹窗、保存、详情/列表刷新、运行中团队不受影响、团队重开/恢复后生效。
