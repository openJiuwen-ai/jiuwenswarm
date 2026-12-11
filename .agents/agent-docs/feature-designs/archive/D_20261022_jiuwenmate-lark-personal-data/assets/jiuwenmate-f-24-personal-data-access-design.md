---
title: JiuwenMate F_24 历史设计输入
type: reference
author: yan_zj
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_24_personal-data-access
---

# JiuwenMate F_24 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 个人资料与 Lark CLI 用户身份。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_24_personal-data-access](../../../../implementation-records/F_20261022_jiuwenmate-workspace-and-knowledge_auth-and-calendar.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

JM-24 曾按“每个提问者单独 OAuth、群内私聊确认、再通过专用日历工具查询”的方向实现。这与 JiuwenSwarm 现有的 Agent 级 Lark CLI / Skill 使用方式不同，也让普通日历查询额外经过 Gateway OAuth、E2A 往返和确认卡片。


### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| Feishu Agent 查询个人日历 | 专用工具按当前提问者 OAuth 授权 | 由已有 `lark-calendar` Skill 指导现有 Bash / `lark-cli`，以该 Agent 登录的用户身份只读查询 |
| Agent 尚未完成用户登录 | 专用 OAuth 流程并通过 Gateway 回调保存用户 Token | CLI 使用非阻塞登录流程生成验证链接；Agent 将链接发给用户，用户完成后再继续，不阻塞当前执行轮次 |
| 群成员在群中请求日历 | 先向提问者私聊发送确认卡片 | 不做额外确认，使用同一 Agent 的 Lark CLI 用户登录态查询，并在原群回复 |
| 同一 Agent 在不同会话使用日历 | 按请求者分别授权 | 私聊、群聊和该 Agent 获授权的其他群共用同一 CLI 用户登录态 |

### 2.3 本次范围与非目标

- 本次包含：放开 Agent 专属 Lark CLI profile 的用户身份登录；保留 Bot 作为默认身份；使用已有 Feishu Skills 与 Bash 读取个人日历；移除 JM-24 专用 `query_my_calendar` 工具、Gateway OAuth / 用户 Token 服务、群确认卡片和对应 E2A 请求响应链。
- 本次不包含：按当前提问者绑定身份、提问者本人确认、日历写操作、通用个人资料查询 API、授权管理页面、其他 IM 平台适配或 agent-core 改动。
- JM-11 仍归档正常投递到群里的公开结果；JM-21 仍只允许 Agent 在既有群授权范围内跨群搜索。本次不扩大 Agent 对群记录的访问授权。

## 4. 总体方案与设计取舍

### 4.1 方案概览

JM-14 已有的 `FeishuCliRuntime` 为每个 Agent 设置独立 `LARKSUITE_CLI_CONFIG_DIR`。JM-24 在该目录中保留同一个 Feishu 应用的 Bot 配置和 CLI 登录的用户身份：默认 `bot` 不变，但不再通过 `strictMode=bot` 禁止 `--as user`。现有 Feishu Skills 说明如何完成用户登录和调用日历命令；没有新增日历 Provider 或 Gateway API。

```mermaid
sequenceDiagram
    participant U as 群成员 / 私聊用户
    participant G as Feishu Gateway
    participant A as JiuwenMate Agent
    participant B as 现有 Bash 工具
    participant L as 当前 Agent 的 Lark CLI profile
    participant F as Feishu API
    U->>G: 发送日历查询
    G->>A: 按 JM-08 绑定并进入当前会话
    A->>B: 读取 lark-shared / lark-calendar Skill
    alt Agent profile 尚无用户登录态
        B->>L: auth login 非阻塞授权
        L-->>A: 验证链接和待完成状态
        A-->>U: 回复验证链接，请完成授权后继续
        U->>F: 完成一次用户授权
        U->>G: 再次提出查询或确认已完成
    else 已有用户登录态
        B->>F: 日历读取命令 --as user
        F-->>B: 日历结果
        B-->>A: 命令结果
        A-->>G: 当前会话的普通回复
        G-->>U: 私聊或群内投递；群结果对群成员可见
    end
```

非阻塞登录的具体参数和恢复步骤以当前安装的 CLI Skill 为准。用户完成授权后，Agent 再检查登录状态；如果临时设备码或执行上下文已失效，则重新发起登录，而不是假报成功。

### 4.2 关键决策

#### D-01 使用 Agent 级 Lark CLI 用户登录态

- 选择与依据：复用 JM-14 已有的 per-Agent CLI profile 和 Feishu Skills；不为每次日历读取单独建设 Gateway OAuth 体系。
- 代价与成立条件：同一 Agent 的所有私聊和群聊共用同一已登录用户；需要由使用者明确知道并接受该账号及群内结果可见性。
- 实现体现：`FeishuCliRuntime._matches()` 接受 CLI 写入的用户登录记录；命令默认身份仍为 Bot，日历 Skill 显式切换到用户身份。

#### D-02 群聊不增加提问者身份隔离或确认卡片


### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 关键差异 | 拒绝或暂缓原因 |
| --- | --- | --- |
| Gateway 为每位提问者单独管理 OAuth Token | 身份按 `app_id + open_id` 隔离，并由宿主管理 Token 和确认流程 | 用户当前明确选择简化为 Agent 级 CLI 登录；此方案增加持久化、刷新、回调及群确认链路 |
| 每次群聊查询前私聊确认 | 查询前要求原提问者单独确认 | 用户明确要求按旧版流程直接查、直接在群内回复 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 责任 | 本次不承担的责任 |
| --- | --- | --- |
| `FeishuCliRuntime` | 为每个 Agent 准备固定 CLI 和独立配置目录；应用凭据仍由宿主写入私有文件；保留 CLI 后续写入的用户登录资料 | 不获取提问者身份、不向 Gateway 注册 OAuth callback、不判断查询者是谁 |
| `resource_assembly.apply_feishu_skills` | 装配 `lark-shared` 和领域 Skill 的使用说明，提示 Bot 默认身份与个人资源使用 `--as user` | 不创建日历工具，不保存 Token |
| `bash_runtime` | 继续通过已存在的 Bash 调用 `lark-cli`；命令环境指向当前 Agent 的 CLI profile | 不注册个人日历 Provider，不做用户级访问控制 |
| Feishu Gateway / JM-08、JM-09 | 保持既有消息入口和当前会话结果投递 | 不参与个人日历 OAuth 和用户 Token 转发 |
| JM-11 / JM-21 | 按既有规则归档及搜索公开群消息 | 不因消息来自日历查询而扩大群授权 |

必须保持：

1. 每个 Agent 的 `LARKSUITE_CLI_CONFIG_DIR` 仍独立；一个 Agent 的登录态不被另一个 Agent 复用。
2. Lark CLI 配置 `defaultAs` 仍为 `bot`；生成配置不带 root 或 app 级 `strictMode: bot`，否则显式 `--as user` 会被拒绝。
3. CLI 登录后 `apps[0].users` 可以非空；运行时检查不得把这当成配置变化或清除该登录态。
4. 日历读取使用 Skill 指引的只读授权范围和 `--as user`；未授权或权限不足时如实说明，不伪称“没有日程”。
5. 查询响应遵循当前会话：私聊只在私聊回复；群聊直接在当前群回复，群成员可见。不提供“仅提问者可见”的承诺。

### 5.2 配置与资源生命周期

- profile 路径：`<JiuwenMate 数据目录>/runtime/<namespace_id>/<agent_id>/lark-cli/config/`；Feishu app 绑定和 Secret 变化检测沿用 JM-14。
- `config.json` 中仍包含当前 app 和 `defaultAs: bot`。`strictMode` 不生成；`users` 初始为空列表，成功执行 CLI 用户登录后由 CLI 自己维护。
- 登录凭据由 Lark CLI 按其自身实现保存在此 Agent 的配置 / 数据上下文；不得复制到 Agent workspace、Session 草稿、日志或模型输出。
- Agent 解绑、删除或应用 Secret 变化时，已有 JM-14 清理和 profile 重建规则会使该 Agent 的 CLI 登录态失效；其他 Agent profile 不受影响。

### 5.3 登录和查询流程

## 6. 影响面与实施设计

1. 修改 `jiuwenswarm/server/jiuwenmate/lark_cli_runtime.py`：取消 Bot-only 的严格模式校验和写入；允许 CLI 在同一 app 配置下维护用户登录状态；保留 `defaultAs=bot`、Agent 隔离路径及 Secret 保护。
2. 修改 `bash_runtime.py` 与 `resource_assembly.py`：移除 `query_my_calendar` Provider；更新工具提示和 Feishu Skill 说明，允许按 Skill 使用 Agent CLI profile 的用户身份读取日历。
3. 移除 JM-24 Gateway OAuth vault、私聊确认卡片、Web OAuth callback、personal-data E2A push/response 和 execution context 注入。普通消息/卡片、个人版和 JM-08/JM-09 的既有路由不变。
4. 同步本 feature、S_02 和 JM-24 开发计划；不改变 agent-core 公共接口或个人版上下文引擎。

## 7. 兼容与迁移

当前 JM-24 专用 Gateway 用户 Token、OAuth state 和待确认状态尚未作为已交付数据承诺；本次不迁移它们。若本地已有此实验实现生成的用户 Token vault，应先备份或清理该实验数据；它不再被新版调用。JM-14 已有 Bot CLI profile 保持原路径，删除 `strictMode` 仅扩大 CLI 可显式选择的身份，不改变默认 Bot 行为。

已发布配置可能仍包含 `jiuwenmate.personal_calendar`，直接移除 Provider 会使整个 Agent 构造失败。飞书能力刷新须清理顶层和 Bash 子工具中的该声明，并把宿主生成的“命令使用约定”段替换为当前 CLI 登录约定；其他工具、用户提示段和技能保留。清理后沿用 `save_capability_version` 创建新版本并切换当前版本，保留历史快照及未发布草稿；重复刷新不生成重复版本。其他未知工具仍按现有规则报错。已经失败的请求保持原状态，升级后需重新发送消息。

### 8.1 验证设计与通过条件

| ID | 验证场景 | 通过条件 |
| --- | --- | --- |
| JM-24-V-01 | Agent CLI profile 准备与登录后重载 | 配置默认 Bot、没有 Bot-only strictMode；模拟 CLI 写入 users 后状态仍为 ready，Skill 仍可用 |
| JM-24-V-02 | 工具注册与旧配置刷新 | 新发布和旧版本刷新均不包含 `query_my_calendar` 专用 Provider；旧宿主命令约定同步更新，历史版本及用户草稿保留；个人版 Shell Allowlist 不变 |
| JM-24-V-03 | 身份使用指引 | 已装配 Feishu Skill 的 Agent 生成提示允许按 Skill 对个人日历显式使用 `--as user`，且不含按提问者确认流程 |
| JM-24-V-04 | JM-08/JM-09 回归 | 普通 Feishu 消息分发和结果投递接线保持；无 personal-data E2A 消息或 OAuth callback 依赖 |
| JM-24-V-05 | 真实 Feishu | 一次完成 CLI 用户授权后，Agent 私聊和群聊均能查询同一登录用户的日历；群内结果直接可见；应用或用户 scope 不足时明确失败 |
| JM-24-V-06 | 个人版回归 | 普通 Bot CLI 行为、个人版 Feishu 路由和卡片处理不变 |

