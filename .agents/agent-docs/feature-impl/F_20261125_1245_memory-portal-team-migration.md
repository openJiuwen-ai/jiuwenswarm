---
id: F_20261125_1245_memory-portal-team-migration
title: 共享文档 Runtime 下的记忆 Portal 接入迁移
type: F
author: Wang Tao
author_email: zzyyww0808@gmail.com
modules: [jiuwenswarm/agents/harness/common/memory, jiuwenswarm/server/runtime, jiuwenswarm/common/config_panel, jiuwenswarm/channels/web/frontend, jiuwenswarm/channels/web, agent-gateway/agent_gateway/channel_manager/web]
files: [jiuwenswarm/channels/web/memory_portal_proxy.py, jiuwenswarm/common/memory_portal_endpoint.py, jiuwenswarm/agents/harness/common/memory/portal_registry.py, jiuwenswarm/server/runtime/memory_portal.py, jiuwenswarm/common/config_panel/memory_config.py, jiuwenswarm/channels/web/frontend/src/features/memory/MemoryPage.tsx]
designs: []
design_note: 无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。
path_time: '12:45'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261125_1245_memory-portal-team-migration.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: memory-portal-team-migration
path_date: '2026-11-25'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261125_1245_memory-portal-team-migration.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: a7cae1276cbed110596c332bdb285ab3b4fc2a9e
  migration_sha256: cb67321a2c30464589a966960074f28a489718f73662f4c307bcd0ed81cd78ff
- migration_source: .agents/agent-docs/features/F_20261125_1245_memory-portal-team-migration.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: a7cae1276cbed110596c332bdb285ab3b4fc2a9e
  migration_sha256: cb67321a2c30464589a966960074f28a489718f73662f4c307bcd0ed81cd78ff
migration_source: .agents/agent-docs/features/F_20261125_1245_memory-portal-team-migration.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: a7cae1276cbed110596c332bdb285ab3b4fc2a9e
migration_sha256: cb67321a2c30464589a966960074f28a489718f73662f4c307bcd0ed81cd78ff
---

# 共享文档 Runtime 下的记忆 Portal 接入

## 功能边界

Swarm 提供「设置 → 记忆 → 记忆管理」页面开关、左侧导航和菜单入口、Portal 授权链接获取及实例绑定。
Memory 提供内嵌页面、记忆业务、权限校验和模型配置管理；Gateway 仅转发 memory.portal.open。
当前接口、配置和生命周期约束见 [S_03_memory-portal](../specs/jiuwenswarm/server/runtime/S_03_memory-portal.md)。

页面开关复用 memory.builtin.jiuwen.portal.enabled，默认关闭，仅控制管理入口和新链接签发。
侧栏与设置菜单共用脑形记忆图标，区别于智能体和知识入口。
Work/Code 的模式开关和 Team 的 Provider 选择保持既有语义；关闭管理页不停止记忆读写，也不删除数据。
不采用统一记忆总开关，避免页面操作改变会话记忆行为或重建运行中的 Agent/团队。

## 同源页面访问

个人版默认托管 Portal 统一经 Swarm Web 转发，使远程浏览器只需访问 Swarm 端口。
Gateway 保持链接签发的消息转发职责，Portal 业务接口继续由 Memory 定义和鉴权。
采用私有实例运行目录登记动态端口，避免 Web 进程依赖 AgentServer 的进程内单例或固定 Memory 端口。
不通过修改 Memory HTML、公开服务密钥或按本地/远程区分链接来解决访问问题。
页面和 API 分别采用 30 秒、300 秒网络等待，连接等待 5 秒；写入超时不自动重试。
明确部署边界为 Web 与托管 Memory 同机，显式独立 Provider 和企业版保持原连接方式。

端口登记属于管理页发现能力，文件占用、权限或登记锁异常不应扩大为记忆服务启动失败。
登记失败保留监听器，由打开或重新连接页面补登记；在工作线程中执行有界等待，
用生命周期锁和实例凭据校验避免旧请求在停机或实例替换后重新发布端口。
文件原子替换沿用恢复页面的有限重试方式，不为每次代理读取增加文件锁，也不重试记忆业务操作。

## 实例和身份

个人版默认路径复用托管 HTTP 服务；下列 SDK Provider 规则适用于旧入口和显式独立连接。

- 构建时启用 Portal 且绑定身份匹配的普通 Work/Code Provider 初始化成功后登记；按宿主配置指纹和配置 Agent 身份选择并保持稳定绑定。
- Team 成员 Provider 不参与页面自动选择，保留团队成员的原有身份和访问边界。
- 无匹配 Provider 时仅创建记忆 Provider，不创建聊天 Agent；通过 document_runtime_holder 共享底层 Runtime。初始关闭后首次开启也可走此路径，不承诺复用同一个 Provider 对象。
- SDK 由 Memory 分配端口，不设置聊天会话级 instance_id；HTTP 连接已启动的 Memory 服务。
- 跨循环调用回到 Provider 初始化时的事件循环；Portal 只关闭自己创建的 Provider，不关闭借用实例。

## 页面交互与故障处理

保存页面开关后，同源标签页同步导航状态，并通过配置刷新事件更新已打开的设置表单。
刷新仅从服务端读取，不再次写入配置；过期快照和无效通知不能覆盖已确认状态。
关闭隐藏入口并卸载 iframe，保留已创建的 Portal 实例；重新进入或重连时申请新授权链接。
页面开关不参与连接配置指纹，避免开关页面导致服务重建及本地端口转发短暂不可用。
实例占用的资源保留到连接配置改变或 Swarm 退出；链接不持久化、不写入日志。

打开操作共用 30 秒超时预算，涵盖锁等待、配置切换、Provider 初始化和链接签发。
超时返回 unavailable/timeout，取消后清理必要资源；后续请求可以重试。
不存在可用依赖或链接签发失败时展示不可用状态，不在 Gateway 初始化替代 Runtime。
Portal 配置同步与 Agent 重载隔离，避免管理页实例关闭失败影响普通模型或权限配置生效。
连接配置未变时跳过服务锁，改变时仅等待锁 1 秒，超时后由下次打开按最新配置重试。
保留初始化与释放的串行保护，避免通过直接移出临界区引入重复初始化或释放竞争。
关闭失败的自有 Provider 保留引用供后续清理重试，不通过强制丢弃引用掩盖资源释放失败。
JiuwenMate 菜单复用 MemoryPage 和现有脑形图标、`nav.memory` 文案，导航列表和图标映射保持一致。
HTTP 空密钥直接回退明文环境变量；非空配置值尝试解密，失败保留原值，兼容历史明文配置。

## 部署与限制

安装依赖须包含 Memory 的 Portal 授权接口和 Gateway 的 memory.portal.open 转发能力。
Memory 已取消嵌入来源白名单；Swarm 保留 iframe sandbox 和 no-referrer，仍使用 Memory 签发的授权链接。
Portal iframe 单独授予剪贴板写入与文件下载权限，使复制和 Markdown/JSON 导出可用；不扩大其他 iframe 的权限。
这不等价于服务端抗点击劫持保护：不得分享授权链接；如需限制嵌入来源，HTTP 部署由 Memory 服务端或反向代理设置 CSP `frame-ancestors`。
不恢复已取消的透传字段，避免对部署方承诺无效的防护配置。
共享 Runtime 沿用首份启动配置，连接配置变化不保证存量租约立即重建。
Portal 模型配置是否可写及生效范围由 Memory 决定；已有浏览器授权会话沿用 Memory 的有效期，页面开关不代替权限撤销。

## 验证范围

- 同源代理：实际 Web HTTP 入口转发、浏览器凭据隔离、拒绝 launch 与跨站请求、上游业务状态透传、网络等待超时、动态端口替换和代次清理。
- 登记恢复：文件占用故障注入、有限重试与旧记录保留、登记异常下服务继续运行、重新打开补登记，以及补登记与停止和实例替换的交错执行；故障注入不替代 Windows 文件系统实机验证。

- 后端：配置读写、身份绑定、并发复用、跨循环调用、关闭清理，以及锁等待和配置切换超时后的恢复；HTTP 明文环境变量回退及解密失败兼容、初始化期间配置保存的响应与后续重绑定、Portal 异常下两个配置入口的重载结果。
- 前端：开关与导航联动、过期快照处理、跨标签页表单刷新、无效通知过滤、iframe 卸载和重新连接，以及 JiuwenMate 侧栏实际渲染、图标映射、记忆入口点击和 Portal 挂载与关闭。
- 集成：SDK/HTTP 授权链接获取、SDK 反复开关后监听地址复用和新链接授权；关闭页面不影响 Work/Code/Team 原有记忆装配与读写。
- Gateway：协议登记、目标 AgentServer 转发及可信连接身份透传。

真实浏览器验证覆盖仅允许访问 Swarm 端口时的页面、菜单、新增、查询、纠正、遗忘、配置保存与恢复、
剪贴板内容及 Markdown/JSON 下载文件。连续重新连接和页面开关后重新打开均需重新完成浏览器授权。
两个实例互相提交页面会话令牌返回 401，无令牌访问同样拒绝；31 秒上游响应不受普通代理 30 秒等待限制。

回归入口由接口规约统一列出；这些检查不替代各模式完整的真实 LLM 业务验收，也不代表 Windows EXE 原生窗口验收。

## 图片入口与独立图片理解配置

聊天复用现有加号上传，后端绑定可信会话文件引用；新增图片工具等待 Memory 原生写入结果。Portal 图片能力、上传、列表和二进制预览通过精确同源路由转发，不增加模态任务轮询或宿主文件读取权。
保留图片/视频两套视觉配置以对应现有 models.vision / models.video，允许使用相同模型但互不覆盖；Portal 提供四张独立卡片，图片保存后重启生效。宿主按来源指纹同步，保留 Portal 未被宿主改变项的单独覆盖。普通文档、经验记忆和图片 KV 共存，托管服务继续使用原 content.sqlite3。

真实网页验收使用隔离实例和真实 VLM/Embedding/本地 CLIP：Portal 上传交通标牌后生成图片、标签、正文卡片；聊天加号上传菜单后，图片工具返回一条真实 ID，记忆检索命中，并在同一 Portal 生成第二张卡片。图片正文文字筛选通过。真实 OCR 的模糊小字有误识别，不能把写入成功当作逐字识别准确。
联调发现 CLIP 返回契约在两个已安装版本间不同，适配修复位于 Memory 仓库；Swarm 仍严格传播向量校验失败。强制停止隔离实例后，持久锁到期前重启曾被拒绝，未绕过锁检查，锁释放后恢复。


## 音频上传与记忆卡片

聊天加号的 WAV/MP3/M4A 从当前会话持久上传目录派生可信 audio_memory_attachments，拒绝伪造提示、外部路径和硬链接。仅在用户明确要求记忆时调用 agent_memory_audio_submit，等待原生记忆 ID，超时或部分成功须核对。
Portal 通过精确 /v1/portal-audios/ 路由代理能力、列表、上传、原件与证据；原件响应流式转发。CSP 仅允许同源及 blob 媒体。卡片为播放器、两行摘要和三个标签加省略；详情包含完整标签编辑、正文和可定位的播放器。
音频工具由 Memory 的完整音频能力装配决定，未开放本机准入的远端连接不注册。图像、视频、经验与普通文本继续沿用既有接口；音频原件与附件持久化在 scoped KV。
