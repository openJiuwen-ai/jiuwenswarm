---
title: JiuwenMate F_25 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_25_agent-mail
---

# JiuwenMate F_25 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 员工 Agent Mail 授权与邮件工具。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_25_agent-mail](../../../../implementation-records/F_20261023_jiuwenmate-agent-mail_local-integration.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 背景与范围

原方案要求部署 Docker Engine 和专用镜像，导致本地开发环境无法进入 OAuth 测试。现改为直接调用腾讯官方 `@tencent-qqmail/agently-cli@1.0.18`。每位员工使用独立运行目录，支持邮箱授权、状态查询、断开、删除清理，以及已连接员工的邮件读写操作。

## 方案

每位员工的 `(namespace_id, agent_id)` 经 SHA-256 派生为服务数据目录下的私有目录。每次 CLI 调用固定使用该目录的 `HOME`、`XDG_CONFIG_HOME`、`XDG_DATA_HOME`、`XDG_CACHE_HOME` 和 npm cache，因此不同员工不会复用配置文件或 npm 缓存路径。员工缓存中已有固定版本 CLI 时直接用 Node 启动缓存脚本，避免每次命令访问 npm；缓存缺失时回退至：

```text
npx --yes --package=@tencent-qqmail/agently-cli@1.0.18 agently-cli <command>
```

运行，不执行全局 `npm install`。授权时后端后台启动 `auth login`、从原始输出中提取腾讯授权 URL；macOS/Linux 下通过员工私有 PATH shim 阻止 CLI 自行开浏览器，由前端在用户点击时打开并跟踪授权窗口。等待页显示准备提示；若用户在授权 URL 返回前关闭窗口，前端立即取消该员工的 CLI 授权进程且不再导航到腾讯页。窗口关闭且授权仍未完成时，前端立即取消授权并恢复未连接状态。完成授权后轮询 `auth status` 和 `+me`，只有两者均成功才将状态更新为 `connected`。

```mermaid
sequenceDiagram
  participant UI as 员工管理页
  participant API as JiuwenMate Web RPC
  participant Runtime as 员工本地目录
  participant CLI as 官方 Agent Mail CLI
  UI->>API: auth.begin(employee)
  API->>Runtime: 派生员工 HOME/XDG 目录
  Runtime->>CLI: auth login
  CLI-->>UI: 原始 OAuth URL
  UI->>CLI: 腾讯 OAuth 页面
  UI->>API: auth.poll(employee, operation)
  API->>CLI: auth status + +me
  CLI-->>API: 已授权邮箱
```

## 接口与状态

Web RPC 为 `jiuwenmate.agent_mail.status`、`auth.begin`、`auth.poll`、`auth.cancel`、`disconnect`。状态为 `not_connected`、`authorizing`、`connected`、`unavailable` 和 `error`。连接成功时状态还返回经 `+me` 核验的邮箱地址。Swarm 另用 `agent_mail_bindings` 保存员工与邮箱地址的唯一映射；同一命名空间内邮箱按去除首尾空白并忽略大小写后唯一，一个邮箱只能绑定一名员工，一名员工只登记一个邮箱。OAuth URL、token 和邮件正文不写入 JiuwenMate 数据库。

管理页邮箱说明只保留一句：为该员工单独连接腾讯邮箱，授权后即可在新对话中使用。状态为 `connected` 时，同一页标注已绑定地址。服务重新连上后，停留在邮箱页也会重新读取状态。同一邮箱再次授权给另一名员工时，先退出原员工的 CLI 登录，再把映射转到新员工，不拒绝本次连接，也不弹窗。取消授权、断开连接、确认未连接及删除员工时释放对应映射。

授权操作最多等待 5 分钟。macOS/Linux 前端检测到 OAuth 页面关闭会立即取消授权；旧版本遗留且未被前端接管的授权进程会在下一次状态查询时清理。若页面未能上报关闭或客户端不支持受控授权窗口，后端仍会在状态轮询发现超时后终止 CLI 进程、删除授权临时文件并返回 `not_connected`。

若授权轮询的操作 ID 已失效，管理页会重新查询邮箱状态并清除旧操作；轮询请求完成前若页面状态已更新，则忽略旧请求结果，防止过期错误把界面留在“取消授权”。

员工的后续 Execution 在状态为 `connected` 时注入 `agent_mail` 工具。支持 `mail.list`、`mail.search`、`mail.read`、`mail.attachment.read`、`mail.send`、`mail.reply`、`mail.forward` 和 `mail.delete`；参数经固定 allowlist 校验后转换为 CLI 参数，未知操作返回 `AGENT_MAIL_OPERATION_UNSUPPORTED`。发送、回复、转发与删除命令处理 CLI 返回的二次确认令牌；`mail.delete` 只将邮件移入废纸篓，不开放不可逆的永久删除。工具说明要求员工仅在用户明确要求时执行写操作。删除员工时删除其本地 CLI 目录和状态记录。

