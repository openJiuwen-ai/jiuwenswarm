---
title: JiuwenMate F_27 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_27_employee-dingtalk-cli
---

# JiuwenMate F_27 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 钉钉 CLI、用户身份与群文档能力。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_27_employee-dingtalk-cli](../../../../implementation-records/F_20261029_jiuwenmate-dingtalk-cli-access_employee-tools.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

> 2026-11-06 适用范围核对：初期应用 Token 方案不覆盖后续员工 OAuth 与在线文档等扩展；当前范围及各修订的主责专题见所属 D 第 5.5 节。群响应、回执与分享修复的真实记录继续保留在原 F，不复制到本附件。

## 1. 背景、目标与范围

JiuwenMate 的钉钉渠道已保存默认应用 `client_id` 与 `client_secret`。员工不需要在员工管理页单独登录。App Token 用于应用级 OpenAPI 和群成员查询首选路径；若钉钉拒绝群成员接口，后端复用服务主机上已有的共享 DWS 用户登录态查询名单，不启动登录流程。成员 `unionId` 映射和日历写入仍使用当前钉钉应用身份。

本次实现提供 DWS CLI 的应用级 Raw API (`dws api`)，并提供一个组合操作，将 DOCX 文件创建到当前群的文件空间；若群空间响应含根目录 dentry UUID，则使用新版存储 API 请求转换为在线 DOC。应用凭证自动取自钉钉渠道配置；员工不需要管理页配置或单独登录。常规 DWS 产品命令、用户数据和用户事件仍依赖 DWS 用户 OAuth；不提供 `dws auth login` 授权入口，也不宣称机器人身份可替代用户身份。

钉钉日程创建通过独立的 `create_calendar_event` 组合操作实现：发送者身份只来自可信钉钉私聊或群聊回调，后端以应用 Token 将其映射为 `unionId`，再调用日程创建 OpenAPI 写入发送者的主日历。此操作不要求员工单独登录；必须先在应用权限中开通 `Calendar.Event.Write`（日历应用中日程写权限）和用户映射所需的 `qyapi_get_member`。缺少权限时工具报告实际失败接口和权限标识，不再返回无来源的通用错误。

## 2. 设计约束与假设

- 钉钉官方 DWS CLI 的 `dws api` 支持以完整的 `DWS_CLIENT_ID` / `DWS_CLIENT_SECRET` 凭证对调用受支持的企业内部应用 OpenAPI；App Token 由 CLI 获取与缓存。该模式不需要 `dws auth login`。
- DWS 常规业务命令通过用户 OAuth 身份执行；`dws api` 仅能调用应用已开通权限的接口，且目标仅允许官方 `api.dingtalk.com` 与 `oapi.dingtalk.com` 的 HTTPS/443 地址。不能让模型提供另一应用凭证、Token 或任意主机。
- 应用身份优先来自服务端当前 `channels.dingtalk.apps` 配置中唯一的默认应用，所有员工共用该身份；若未配置默认应用，则只为明确绑定了唯一钉钉应用的员工使用其绑定身份，不回退到其他员工的机器人。凭证不得写入提示词、工具参数、命令行参数或日志，只注入后端启动的 CLI 子进程环境。
- 保留员工现有权限模式和 Bash 审批行为；DWS CLI 不是绕过执行权限的独立高权限入口。

## 3. 总体方案与取舍

实现本地 DWS CLI 运行时，优先复用运行时目录中与固定版本匹配的官方 CLI 二进制；二进制缺失时通过固定版本 `npx` 按需运行，不做 OS 全局安装。按员工和默认应用凭证版本设置私有 `DWS_CONFIG_DIR`，隔离 App Token 缓存；npm fallback 使用按版本隔离并加锁的缓存。运行时在每次工具调用时从默认应用配置动态取得凭证，只注入后端启动的 DWS CLI 子进程环境；不在员工管理页增加登录、授权、断开或启用开关。

选择应用身份 Raw API 是因为钉钉官方 CLI 支持 App Token 模式；排除全功能 DWS 用户命令，是因为它们仍需要用户 OAuth。排除复用主机 `~/.dws` 登录态，以免静默引入不透明的个人身份和共享用户权限。

## 4. 详细设计

### 4.1 绑定与运行环境

绑定解析优先匹配唯一启用的默认钉钉应用及完整凭证对；无默认应用时，只匹配唯一绑定到当前员工的钉钉应用。应用 ID 重复、绑定不唯一、凭证不完整或 Node/npm 不可用时，不向员工工具执行环境注入 DWS 应用凭证。配置变更后重新解析应用；应用 ID 或 Secret 变化会切换到新的私有 DWS 配置目录，不再选择旧 App Token 缓存。

官方 CLI 以固定版本通过 `npx --package` 按需运行，npm 缓存放在 JiuwenSwarm 私有数据目录中，不做 OS 全局安装。每名员工和凭证版本有独立 `DWS_CONFIG_DIR` 与 Home；CLI 的 App Token 缓存只在该目录中使用，应用 Secret 仅作为本次后端 CLI 子进程的环境变量。工具仅接受 `api` 命令，并拒绝非 HTTPS 钉钉域名、用户登录命令和凭证覆盖参数。

### 4.2 群文档创建

模型在钉钉群消息中选择 `operation=create_group_document` 并提供标题和可选纯文本正文。工具只使用已核验路由快照中的当前 `openConversationId`，以及该群事件来源中的 `senderStaffId`；后端通过钉钉通讯录 API 换取发送者 `unionId`，查询群文件空间并上传 DOCX。若群空间响应提供根目录 dentry UUID，则走新版存储 API 并请求以 `convertToOnlineDocTargetDocumentType=DOC` 转换为在线文档；否则走按 `spaceId` 上传的兼容流程，结果是群文件区里的 DOCX 文件。响应通过 `documentType` 明确区分 `online_doc` 和 `docx_file`，不把普通文件描述成在线文档。提交成功后再调用文件预览接口获取打开链接；若链接读取失败仍返回 `created=true` 和 `linkUnavailable=true`，避免模型重试并创建重复文件。结果同时提供群内文件 `dentryId` 与 UUID，后续更新使用 `dentryId` 定位文件。

模型更新群内文件时选择 `operation=edit_group_document` 并提供该文件的 `dentryId` 和完整正文。后端重新解析当前群空间，在该空间查询目标 dentry 并核对空间 ID、文件类型、UUID 和版本。普通 DOCX 使用原文件的父目录和文件名重新上传二进制内容，再以 `conflictStrategy=OVERWRITE` 提交为同一文件的新版本。DOCX 更新会替换全文，不提供块级或局部编辑；在线 DOC 和其他文件类型明确拒绝。提交前复查 dentry 版本；若上传期间文件版本已变化，则停止提交，避免覆盖并发编辑。签名 URL 与上传头仅在后端组合调用中使用，不返回给模型。只有提交响应仍指向原 dentry 时才报告更新成功。

### 4.3 日历日程创建

模型在钉钉私聊或群聊中选择 `operation=create_calendar_event`，提供标题、带 UTC 偏移的开始与结束时间及 IANA 时区。标题、开始时间、结束时间、时区缺失时不调用 API；结束不晚于开始、时区无效或时间与时区不一致时在本地拒绝。描述、提醒分钟数、参与者员工 ID 和钉钉视频会议链接为可选字段。参与者身份通过同一通讯录接口映射，最终只把 unionId 传给钉钉；创建者固定为当前可信消息发送者，日历固定为 `primary`。

组合流程先以 App Token 调用通讯录用户详情接口解析发送者 unionId，再 POST `/v1.0/calendar/users/{userId}/calendars/primary/events`。钉钉返回的事件 ID 是报告创建成功的必要条件；请求超时、无有效事件 ID 或调用结果不确定时停止自动重试，避免重复创建。缺少 `Calendar.Event.Write` 时，错误明确标出 `POST` 目标路径、权限标识和可读权限名称；缺少 `qyapi_get_member` 时，错误标出身份映射接口及所需通讯录权限。此特性不调用 `dws calendar` 用户 OAuth 命令，也不会要求员工授权页面。



### 4.4 执行权限和失败行为

DWS CLI 通过员工专属 `dingtalk_cli` 工具启动，argv 不经过 shell 拼接。应用凭证只进入该子进程环境，不进入 LLM 可见输入。命令错误时对模型返回去敏后的错误，不暴露环境变量、Secret 或 CLI 诊断原文；对于 DWS CLI JSON 错误，提取接口权限标识、受限的上游错误码和 HTTP 状态，以及经过域名校验的钉钉申请入口。未分类错误不得推断为权限不足或接口不支持。调用结果仅证明钉钉 API 响应，不推断应用拥有未开通的权限。

使用 `npx` 时，服务端按 CLI 版本使用独立 npm 缓存，并通过跨进程锁串行化共享缓存上的 CLI 调用；等待锁最多 5 秒，超时返回 `DINGTALK_CLI_CACHE_BUSY`。若找到相同固定版本的 CLI 二进制，则直接启动该二进制，避免每个 API 调用都经过 `npx`。版本隔离避免复用旧版本遗留的半成品包目录。npm 包目录重命名冲突（`ENOTEMPTY`）发生时，运行时在锁内清理本版本缓存中的损坏 CLI 包目录并重试一次；重试仍失败时才返回 `DINGTALK_CLI_CACHE_BUSY`。HTTP 403 映射为 `DINGTALK_CLI_API_FORBIDDEN`，其他结构化上游错误映射为 `DINGTALK_CLI_API_ERROR` 并只返回安全的错误码/HTTP 状态，不向模型暴露 CLI 原始输出。每次 DWS CLI API 子进程最多运行 30 秒；超时返回 `DINGTALK_CLI_TIMEOUT`。同一执行中首次出现 `DINGTALK_CLI_CACHE_BUSY`、`DINGTALK_CLI_API_FORBIDDEN`、`DINGTALK_CLI_API_ERROR`、`DINGTALK_CLI_EXECUTION_ERROR` 或 `DINGTALK_CLI_TIMEOUT` 后，工具返回 `stop_retrying: true`，且该停止状态在同次执行重建工具实例时仍有效；模型应直接说明错误，不改用 Bash 或其他工具探测网络。独立执行重新尝试，不共享失败状态。

### 4.5 页面与 RPC

不增加员工管理页 DWS 登录授权页面或相应的 `jiuwenmate.dingtalk_cli.auth.*` RPC。钉钉应用绑定仍是 DWS 应用身份的唯一配置入口；解绑、删除员工后清理对应 CLI 配置目录。

