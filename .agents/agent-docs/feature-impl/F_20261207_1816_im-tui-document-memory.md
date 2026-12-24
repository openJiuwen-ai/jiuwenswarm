---
id: F_20261207_1816_im-tui-document-memory
title: TUI 与 IM 适配 Jiuwen 文档记忆
type: F
author: Wang Tao
author_email: zzyyww0808@gmail.com
modules:
  - jiuwenswarm/channels/tui
  - jiuwenswarm/channels/process_cli
  - jiuwenswarm/agents/harness/common/memory
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime/gateway_adapter
files:
  - jiuwenswarm/agents/harness/common/memory/document_rpc.py
  - jiuwenswarm/agents/harness/common/memory/channel_access.py
  - jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/session-options.ts
designs: []
design_note: 依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。
path_time: '18:16'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261207_1816_im-tui-document-memory.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: im-tui-document-memory
path_date: '2026-12-07'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261207_1816_im-tui-document-memory.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: aa97e5d625cac74cf6d8712b60bcc74917238e37
  migration_sha256: 44309e3255cb082545e32bdd9222839806c5d4967f0c706b059457262758b35e
- migration_source: .agents/agent-docs/features/F_20261207_1816_im-tui-document-memory.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: aa97e5d625cac74cf6d8712b60bcc74917238e37
  migration_sha256: 44309e3255cb082545e32bdd9222839806c5d4967f0c706b059457262758b35e
migration_source: .agents/agent-docs/features/F_20261207_1816_im-tui-document-memory.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: aa97e5d625cac74cf6d8712b60bcc74917238e37
migration_sha256: 44309e3255cb082545e32bdd9222839806c5d4967f0c706b059457262758b35e
---

# TUI 与 IM 适配 Jiuwen 文档记忆

日期：2026-12-07。

## 关联契约与边界

当前契约见 [S_04_coding-document-memory](../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md)。本项延续现有记忆插件、托管 Memory HTTP 服务和文档看门狗，不修改 Core、Gateway、Memory，也不增加渠道隔离维度。

TUI 支持个人／团队的工作、编码场景；Plan 沿用所在场景的记忆。IM 只适配原有可达场景及群聊数字分身权限，不新增项目入口或 `/memory` 控制台。`team.design` 不新增文档记忆。

## 实现与取舍

### 会话环境与项目

- `/mode agent/team` 保留当前工作／编码环境和计划状态。显式跨环境切换被拒绝，使用 `/new --work` 或 `/new --code [目录]` 创建对应会话。Process CLI 复用模式解析函数处理旧别名及两段显示名。
- TUI 在后续对话请求中携带模式，不借用 Web 的 `mode.set`。Runtime 只对 TUI 聊天请求增加环境一致性校验；控制请求按已保存的模式路由，保持 Web／IM 原有命令链。
- `/new`、`/clear`、`/persist` 共用参数解析，创建成功后才切换本地状态；`/persist --code "目录" -- 任务` 明确分隔目录与任务正文。
- 恢复会话以服务端保存的模式、项目和插件选择为准，包括空项目值。终端启动目录和信任目录不得覆盖已保存的绑定。新建工作会话立即清除旧项目；元数据读取失败时报告恢复失败，持久会话明确提示首条任务未发送，不沿用旧项目继续执行。
- `/workspace set` 先完成服务端重绑，再同步本地状态，保留单人／团队及计划状态。TUI 显式角色变化在请求准入时同步保存，使重绑读取到有效角色；持久化合并继续保护模式，避免旧快照撤销重绑结果，不从任意旧快照恢复角色。

### 文档管理与插件开关

复用 `memory.list/edit/status/toggle/open` 五个 RPC；`MemoryAdapter` 在 Jiuwen 路线分派给 `document_rpc`，原生路线保留既有实现。

文件管理支持 Swarm 托管服务及已绑定的 Local 服务。Local 文档根来自服务配置，身份来自有效安装绑定，项目／团队范围复用业务装配规则；不得回退到旧托管目录。服务配置中的文档根须使用绝对路径，修改后先 reload；开关不依赖文档服务可用性，管理状态明确呈现文档错误。

服务端根据会话元数据和当前记忆服务配置确定文档范围：用户画像、当前项目的普通／群体文档及日记、当前 Agent 文档，团队场景另含当前团队文档。使用 Memory 的既有路径生成规则，不能接受客户端任意指定的项目或团队键。列表、编辑及打开入口排除逃离选定范围的路径和符号链接。

保留指令文件的原有查看和编辑能力，不迁移、删除旧自动记忆文件。TUI 本地编辑后由 Memory 看门狗更新索引，不新增索引维护逻辑。文件编辑面向本机或登录宿主后的 TUI；不承诺跨机器直接编辑远端文件。

`/memory toggle memory_enabled` 控制当前会话的 `agent-memory-plugin`，保留其他插件、模板与 MCP 装备。未显式选择时遵守插件默认值；禁用后下一轮卸载该记忆能力，不回退原生路线。原生 Code 的自动记忆开关及内容限制开关保持原语义。

### 群聊权限

权限根据 Gateway 传入的群聊标记生成每轮读写快照，经 `run.context.extra` 传入持久执行任务；Memory Rail 在预取、工具及写队列回调的作用域内恢复权限，并通过 `finally` 清理。无权限的工具在执行前通过既有拒绝机制返回失败；不依赖取消后仍有工具完成回调，也不跨回调保留权限令牌。不依赖自动权限模式，也不把群聊权限写成 Provider 的永久状态：

| 请求 | 读取／预取 | 写工具／自动提交 |
| --- | --- | --- |
| 群聊数字分身，记忆允许 | 允许 | 拒绝 |
| 群聊数字分身，记忆关闭 | 拒绝 | 拒绝 |
| 普通单聊、普通群聊、正常团队 | 原有规则 | 原有规则 |

Provider 统一拦截工作、编码和团队工具、预取、`sync_turn` 及会话结束提交；写工具被拒绝时返回明确失败。Work 在创建后台任务前判断，Code／Team 在写队列入口判断，避免禁写内容进入异步任务。普通请求显式携带允许读写的快照，避免沿用上一轮限制；缺少快照的既有调用仍兼容请求级 `PermissionContext`。

## 验证范围与证据

异常边界回归覆盖控制请求携带旧模式、角色提交后重绑及陈旧队列回写、元数据读取失败、空项目清理、工具取消和非法权限快照。记忆模块、Runtime 请求及会话元数据定向回归共 701 项通过，2 项跳过（当时依赖不支持 Local 接入验证、Windows junction 专属测试）；TUI 构建、基础行为测试及 23 项相关回归通过。此结果为自动化验证，不替代此前真实终端与 IM 验收。

前期自动化回归使用当时仓库声明的版本依赖：Core 0.1.22、Gateway 锁定提交、Memory 0.2.2，未使用本地依赖仓库。相关后端 605 项通过；3 项跳过分别为 Local 专属成员撤销测试和两项 Windows 专属测试。TUI 构建、基础行为测试、16 项记忆命令测试及文件权限测试通过。覆盖权限检查先于缓存返回、写入后缓存失效、Local 回调标识封装、PTC 准入与 TUI 会话项目绑定；下述真实交互证据对应原托管 HTTP 接入，不代表 Local 文档管理已验收。

验收日期：2026-12-08。使用 Swarm `uv.lock` 解析的独立环境：Core、Gateway、Memory 均为声明的版本依赖，无本地源码替换；只有 Swarm 使用待提交源码。Python 3.14，Memory 0.2.2。TUI 使用正常构建及行为测试，没有运行格式化或静态检查工具。

验收分为真实终端／渠道联调、真实依赖组件联调和自动化边界测试。最初的 TUI 证据主要是编译后命令、面板控制器及 WebSocket 调用，未覆盖完整终端操作；本次补充 Linux/WSL 的 tmux PTY 验收，经实际键盘输入进入 TUI、Vim 和模式确认界面。下表明确区分真实交互和自动化边界测试，不代表每个平台、每个异常分支都经过真人操作。真实 LLM 测试同时核对工具原始返回、文档落点和后续检索，不以模型回复单独判定成功。

| 编号 | 结果 | 验证及证据 |
| --- | --- | --- |
| V01 | 通过 | TUI 四场景真实 LLM 写入；核对工具、项目／团队键、文档位置；公共装配与 Web 对照回归通过 |
| V02 | 通过 | 团队真实写入正常；装配行为测试覆盖不重复挂单人轨、成员指令文件及 `team.design` 边界 |
| V03 | 通过 | 真实终端输入 `/mode agent/team`，工作／编码内切换角色；编码及计划状态保持。修复自动补全将裸角色改成 work 子项的问题后复测通过 |
| V04 | 通过 | 真实入口验证同环境切换与跨环境拒绝；无效模式及状态不变由行为测试覆盖 |
| V05 | 通过 | Runtime 定向测试直接提交非法 TUI 请求，校验拒绝及无记忆副作用 |
| V06 | 通过 | 真实终端 `/plan <说明>` 完整发送并收到计划文本，`/plan` 正常退出；角色切换保留 code.plan；别名及 Process CLI 解析自动化通过 |
| V07 | 通过 | 真实团队任务运行中取消切换保留模式；确认后任务被中断并成功切换。确认失败及命令失败状态由专项行为测试覆盖；Web／IM 回归沿用已有证据 |
| V08 | 通过 | 真实 TUI 创建工作／编码会话，核对目录和服务端元数据；缺省参数组合测试通过 |
| V09 | 通过 | 真实团队生成期间 new／clear 均返回 busy 且会话不变；互斥参数、无效目录、创建失败及 persist 忙碌由自动化边界测试覆盖 |
| V10 | 通过 | 真实 `/reset --code` 创建正确项目会话；`/persist --work` 从编码环境创建持久工作会话并收到首条任务的模型回复，元数据 persist_session=true；反向创建编码会话的首条正文及环境正确；init 用法自动化通过 |
| V11 | 通过 | 真实恢复同一会话，跨启动目录仍保留服务端项目、模式及插件选择 |
| V12 | 通过 | 实际 `/workspace set` 将 A 重绑到 B，模型写入只落入 B，B 的实际工具查询命中；A 新会话查询不包含 B 标记；失败保留绑定及团队／计划状态由行为测试覆盖 |
| V13 | 通过 | 实际终端依次 get、add、remove、clear，核对屏幕信任目录列表、服务端元数据和 memory.status，记忆项目键始终保持 A |
| V14 | 通过 | 四场景五 RPC 已联调；完整 PTY 验证 memory／mem 的四页签、键盘导航、插件开关、Vim 保存返回和目录打开；修复 mem 别名未进入同一面板的问题 |
| V15 | 通过 | 真实 Vim 保存项目文档后，新会话记忆查询返回修改值；另有 SQLite 索引读取证据，无需手动重建 |
| V16 | 通过 | 无图形环境打开目录显示路径且终端可继续操作；实际越界编辑被拒绝，后续命令正常。空目录、缺失文件、权限及符号链接由边界测试覆盖 |
| V17 | 通过 | 原指令文件查看、编辑兼容测试通过；旧自动记忆文件不迁移、不删除 |
| V18 | 通过 | 面板状态与插件 RPC 关闭／开启后恢复会话；关闭期间无写入，重开后写入成功且 USER.md 可见；其他装备保留测试通过 |
| V19 | 通过 | 既有敏感内容工具拦截及自动提交限制定向回归通过 |
| V20 | 通过 | 真人飞书私聊 `/mode code` 后调用编码记忆查询，`/mode agent` 后调用工作记忆查询，两轮均命中湖蓝色画像 |
| V21 | 通过 | 真人数字分身群聊只读：查询成功，写工具返回权限拒绝；验收内容未落盘；后台队列限制测试通过 |
| V22 | 通过 | 真人数字分身群聊关闭时读写均拒绝；关闭数字分身的普通群聊可写入并查询天文馆偏好；正常团队真实写入通过 |
| V23 | 通过 | Web、TUI、IM 读取共享画像；相同项目键的文档编辑和新会话检索一致 |
| V24 | 通过 | 真实版本依赖及真实 LLM 的独立 HTTP 联调：团队、项目、Agent 隔离，成员撤权及错误凭据负向对照通过，详见下文 |
| V25 | 通过 | TUI 断开后 Web 仍可读记忆；各入口复用托管服务，运行时共享及关闭顺序回归通过 |
| V26 | 通过 | 正式 Web RPC 修改默认模型，Memory 无重启更新并恢复；TUI 协议请求在记忆模型不可用时写入失败且未落盘，恢复配置后成功 |
| V27 | 通过 | Web 模式、插件及记忆关联回归通过；真人 IM 工作／编码模式、单聊和两种群聊路径正常 |

### 真实权限与隔离对照

- **数字分身群聊**：`enable_memory=false` 时禁止读写；改为 true 后能检索私聊写入的湖蓝色画像，但写入仍拒绝，竖琴偏好与群聊写入验收标记均未进入文档。Provider 和写队列行为测试覆盖自动提交，不仅检查显式工具。
- **普通群聊**：关闭 `group_digital_avatar`、保留 `enable_memory=false`，真实写入天文馆偏好成功；随后检索命中，USER.md、普通记忆和当日日记均有对应内容。该开关组合沿用原有普通群聊规则。
- **团队与项目**：同团队主 Agent 和专家可以读取本团队记忆；另一个团队查不到。项目 A 的普通约定不能从项目 B 或另一个普通 Agent 身份下查到。
- **项目成员授权**：已登记为同项目成员的专家可经集体检索读取该项目记忆；不能仅因专家不是 `main_agent` 就断言应拒绝。`main_agent` 的普通项目补读和项目成员检索是两条路径。撤销专家的项目资格后查不到项目约定，但保留的团队资格仍允许它读取团队记忆。
- **个人服务身份**：内置 HTTP 服务把 org/user 绑定为启动时的认证身份；仅改 Provider 的 `user_id` 不能模拟另一个账号。不同普通 Agent 的隔离对照通过；错误服务凭据返回 401。现有 SDK 每请求身份隔离另由版本依赖的集成回归覆盖。

团队隔离联调使用独立测试目录、正式 Swarm builder、真实 Memory HTTP 服务和真实 LLM 写入，未修改正式渠道的成员关系。飞书配置经正式 `channel.feishu.set_conf` 接口变更并读取确认；当前 Gateway 使用独立 `config-gateway.yaml`，仅修改 Swarm `config.yaml` 不会改变运行中的频道配置。

### 模型热更新及失败恢复

通过正式 `models.replace_all` 将宿主默认模型从 Qwen3.8-Flash 切换至 glm-5.2，接口报告无需重启，Memory 配置的有效模型随即更新；再切回后有效模型恢复为 Qwen3.8-Flash。

通过 Memory 配置接口临时使用不可用模型，经 TUI WebSocket 调用的 `agent_memory_conclude` 返回明确失败（上游返回 HTTP 403），没有把验收内容落入记忆文档，也未回退旧记忆。恢复继承配置后，再次调用相同工具成功，USER.md、普通记忆及日记出现对应内容。测试结束后恢复原模型和频道配置。

### 完整终端补测与修复

- 模式菜单的 `agent/team` 组头原本补全为 `agent.work/team.work`，导致编码场景的裸角色命令被跨环境校验拒绝。组头现保留裸别名，由统一解析保留环境与计划状态。
- `/persist` 的 CommandContext 是旧模式快照。创建新环境会话后，首条消息现显式使用创建参数中的模式，避免 code → work 的第一轮仍携带 code；回归覆盖双向环境切换。
- `/mem` 现与 `/memory` 使用同一个页签入口，无参数及四个子页签均一致；带文件路径或开关键的命令仍走原分派。

补测通过实际 TUI、Vim 保存和新会话检索验证编辑链路，并检查重绑写入文件及另一个项目的查询结果。一次模型查询跳过延迟工具的 `tool_search` 前置步骤而被拒绝；明确先执行工具发现后，实际查询命中项目 B 的记忆；这属于现有工具发现约束，未修改该约束。计划请求的发送、响应及退出与持久会话首轮消息均分别核对服务端记录。

### 自动化回归

可复现入口：

```bash
python -m pytest tests/unit_tests/agentserver/memory/ tests/unit_tests/runtime/ tests/unit_tests/server/test_session_metadata.py tests/unit_tests/process_cli/ -q
npm run build --prefix jiuwenswarm/channels/tui/frontend
npm test --prefix jiuwenswarm/channels/tui/frontend
```

实际执行采用受影响测试组合，并补跑 Web 模式、国际化、团队归属和真实版本依赖集成测试，不将示例命令解释为全仓测试已通过。此前组合回归为 1007 通过、1 跳过、1 失败；既有服务关闭用例因连接异常类型的时序差异失败，对应整文件重跑为 33 通过、1 跳过。群聊修复后组合回归为 462 通过、1 跳过、4 失败；4 项为旧 Rail 具体类名断言，改为公开基类契约后对应文件 50 项通过。补测后三处入口修复的当前构建已通过完整 TUI 测试，专项文件共 16 个用例通过。权限用例以普通用户执行，避免 root 绕过 chmod 造成错误判定。最后一轮针对群聊权限、模型继承、团队运行时、Gateway 分派及 Runtime 请求的定向回归为 **174 通过**，无失败、无跳过。

## 验收结论与边界

此前标为部分验证或待补的八项已补齐本轮约定范围的证据，V01～V27 均有对应验证。正常 TUI 交互已补充完整 PTY 路径；失败注入、权限边界及部分组合继续使用行为测试，不将其表述为全部真人操作或全平台认证。最初“逐项完整通过”的结论缺少终端证据，本次真实交互发现并修复了三处入口问题，应以补测后的构建和本表限定的验证方式为准。

不包含 IM 项目管理、跨机器直接编辑、依赖发布、后台可靠投递专项或企业多租户验收；不改变现有全局记忆开关和服务生命周期。文档编辑使用当前 Local 或宿主托管服务的本地根目录，企业远端文件管理不在本次范围。保留独立测试数据以便复核，未提交代码。
