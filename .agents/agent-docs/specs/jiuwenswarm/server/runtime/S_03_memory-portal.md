---
id: S_03_memory-portal
title: 记忆 Portal 页面开关契约
type: S
author: Wang Tao
author_email: zzyyww0808@gmail.com
modules: [jiuwenswarm/server/runtime, jiuwenswarm/agents/harness/common/memory, jiuwenswarm/common/config_panel, jiuwenswarm/channels/web/frontend, jiuwenswarm/channels/web, agent-gateway/agent_gateway/channel_manager/web]
files: [jiuwenswarm/channels/web/memory_portal_proxy.py, jiuwenswarm/common/memory_portal_endpoint.py, jiuwenswarm/server/runtime/memory_portal.py, jiuwenswarm/agents/harness/common/memory/portal_registry.py, jiuwenswarm/common/config_panel/memory_config.py]
---

# 记忆 Portal 页面开关契约

最近一次修订日期：2026-12-21

## 边界与请求

Swarm 提供 Portal 页面开关、独立记忆页面并获取授权链接。连接与身份沿用宿主配置。Memory 提供 Portal 页面、记忆业务、鉴权和模型配置管理。
Gateway 转发 Web 的 `memory.portal.open` 到目标 AgentServer；不开 Memory Runtime，不代理 iframe 内部 CRUD。
请求不接受前端自报的记忆身份覆盖；AgentServer 依据自身当前配置初始化和绑定 Provider。

响应为 `{status, mode, agent?, code?, url?}`：

- `ready`：返回本次签发的 URL；个人版托管连接为同源 `/portal/` 路径，其他 Provider 为 HTTP(S) URL，仅供当前页面使用。
- `disabled`：Portal 页面开关关闭或未选择 JiuwenMemory。
- `unavailable`：依赖缺失、超时或链接获取失败；不返回异常正文或凭据。

后端打开请求统一使用 30 秒超时预算，包含等待锁、配置切换、Provider 初始化和链接签发；超时取消后执行必要的资源清理。
前端请求等待上限 45 秒。重连重新签发链接。
URL 不持久化到配置，不进入日志；HTTP 服务 API Key 不返回前端，设置页仅读写 Portal 页面开关。

## 个人版托管 Portal 的同源代理

个人版默认连接使用 Swarm 自带的 Web HTTP 服务转发 Portal，本地桌面和远程浏览器使用相同路径。
`memory.portal.open` 仍经 Gateway 到 AgentServer 签发链接；托管路径返回 `/portal/#access=...`，
由浏览器相对于当前 Swarm 站点打开。显式配置的独立 HTTP Provider 及企业版仍返回原 HTTP(S) 地址。

Swarm Web 只转发 `/portal/`、`/portal/` 下的单层静态文件与 `assets/` 文件、
`POST /portal/api/bootstrap`、单层 `/v1/<verb>` 请求，以及下面明确列出的视频资源路由。
`/portal/api/launch` 不对浏览器开放，Web 不接受请求指定目标 URL，也不添加服务 API Key。
浏览器会话令牌和 Memory 自身的浏览器操作白名单、身份校验继续生效。
Swarm 登录凭据和调用方自报的 Memory 身份头不转发；先校验外部同源请求，
再将 Host/Origin 改成 Memory 监听器要求的回环地址，并强制标记为浏览器请求。

视频资源前缀为 `/v1/portal-videos`，允许的方法与 Memory HTTP 契约一致：

| 相对路径 | 方法 |
|---|---|
| `/capabilities` | GET |
| `/settings`、`/resources` | GET、POST |
| `/resources/<id>` | GET |
| `/resources/<id>/content` | PUT |
| `/resources/<id>/{category,ingest,forget,preview,sprite-preview,storyboard}` | POST |
| `/resources/<id>/media/{original,poster}` | GET |
| `/resources/<id>/media/{sprite,frame}/<version>` | GET |

资源 ID、媒体版本仅允许有界的字母、数字、连字符和下划线，不将整个 `/v1/` 子树开放为通用代理。
列表查询字符串原样交给 Memory 校验；未知路径、错误方法、点路径及跨源请求在转发前拒绝。
能力接口成功且 `available=true` 时，Portal 才展示视频记忆入口；Swarm 不伪造能力，也不改变上游身份和资源权限。

普通 JSON 请求继续保留 4 MiB 请求体上限。视频内容 PUT 必须有唯一的非负 Content-Length，
禁止 Transfer-Encoding，并以至多 64 KiB 的块转发恰好声明的字节数；资源大小与上传限制由 Memory 验证。
视频媒体响应按块转发，保留 Range 请求和 Content-Range、Accept-Ranges、Retry-After 响应头，
不整段缓存原视频。响应开始后的传输错误只关闭连接，不向媒体数据后追加错误状态或 JSON。
Portal CSP 仅为图片补充 `blob:`，支持鉴权获取后通过临时 blob 显示视频封面、雪碧图及片段图；
脚本、连接、来源及会话隔离规则保持不变。

监听器启动后在 `<数据根>/run/memory-portal.json` 原子登记端口、进程及其启动标识和登记代次。
该文件仅用于同机 AgentServer/Web 进程发现，不存密钥，不进入共享用户数据目录。
每次请求重新读取，失效进程或畸形记录拒绝使用；停止时仅撤销属于本监听器代次的登记。
不同 Swarm 数据根互相隔离。新监听器更换端口后重新连接签发新链接，不复用旧授权令牌。
重复打开同一监听器时复用现有登记；端口变化或登记失效时先原子发布新登记，再清理旧代次，
不得先撤销仍有效的转发路径。

登记文件替换失败最多尝试 5 次，重试间隔依次为 20、40、60、80 毫秒；仅重试登记文件操作，
不重试记忆业务写入。登记的文件或锁异常仅使 Portal 不可用，不关闭正常运行的 Memory 服务。
首次登记失败后，打开或重新连接 Portal 在工作线程中补登记，成功后才签发链接；仍失败返回
`unavailable/portal_unavailable`。补登记与停止使用同一生命周期锁，并核对监听地址和实例密钥，
拒绝已停止或已替换实例的延迟请求，日志不记录凭据或异常正文。

只对受信任的 Portal 文档设置允许同源脚本和下载的 CSP，并限制 `frame-ancestors 'self'`、
`connect-src 'self'`；其他代理文档继续使用原有隔离策略。
HTTPS 入口由可信的同机前置代理传递协议；远程明文 HTTP 不保证原生剪贴板 API 可用。
同源 Portal 文档加载后安装写入兼容层：优先调用原生 API，缺失或拒绝时复用 Swarm 文本选择复制。
降级操作在 Portal 自己的文档和当前弹窗内执行，清理临时文本并恢复焦点；复制失败仍以拒绝结果交给 Portal 展示。
兼容层不操作主页面的 navigator，不读取剪贴板，不注入跨域或非 Portal 页面；重新加载时按新文档重新安装。

代理连接等待 5 秒，页面、静态资源和 bootstrap 网络等待 30 秒，Portal 业务 API 网络等待 300 秒。
这些是网络 I/O 等待限制，不是端到端总时限；`memory.portal.open` 的后端 30 秒、前端 45 秒保持不变。
无登记返回 503，连接失败返回 502，等待超时返回 504；Memory 业务状态和响应正文原样传递。
不自动重试写入；超时不意味着服务端操作回滚，应先刷新核实结果。
独立 HTTP/SDK Provider、记忆工具调用和 `sync_turn` 的超时与生命周期不受本代理改变。

## 身份与实例

当前版本依赖发行包 `JiuwenMemory==0.2.2`，个人版恢复托管 HTTP Portal。使用支持 Local 的版本并显式选择 Local 时连接已运行的服务。含 HTTP 地址的遗留配置仍使用 HTTP。

个人版默认托管路径共用内置 Memory HTTP 服务；以下 Provider 选择规则适用于显式独立连接及企业版。

身份沿用 get_jiuwen_memory_scope，运行 Agent 名称不覆盖配置 agent_id，session_id 原样透传。
普通 Provider 仅在构建时启用 Portal、初始化成功且绑定身份匹配时登记。
按配置指纹和配置 Agent 身份选择最早注册且仍有效的普通 Provider，绑定在有效期间保持稳定。
Team 成员 Provider 不参与管理页的自动候选选择。无匹配者则创建记忆专用 Provider。
初始关闭、后来首次开启时可走专用 Provider 路径；符合共享条件的 SDK Provider 仍复用 holder 中的底层 Runtime。
SDK 使用现有 document_runtime_holder，页面不分配聊天会话级 instance_id，不指定固定端口。
跨循环调用回到 Provider 初始化时的事件循环；服务只关闭自己创建的 Provider，不关闭借用的会话 Provider。
连接、身份或模型配置改变时丢弃旧页面绑定并释放自有 Provider；页面开关不改变实例绑定。
Swarm 退出时释放自有 Provider；共享 Runtime 的存活由 holder 引用计数决定。

## 开关和配置

`memory.builtin.jiuwen.portal.enabled` 默认 false（缺省配置同样关闭），仅控制 Portal 页面入口和新链接签发。
设置页展示「记忆管理」，通过 `memory_portal_enabled` 字段读写；连接与身份选项保留在配置文件。
默认 provider=jiuwen、连接方式 sdk，模型、文档根和身份使用现有装配规则。
Work/Code 的模式开关、mode/engine 限制及 Team 的 provider 选择保持原有语义。
旧的顶层 `memory.enabled` 不再作为新增总开关消费，不影响记忆读写。

关闭页面不拦截 Rail/Provider 创建、成员登记、预取、回写、工具调用或会话结束抽取。
已创建的 Portal 实例在页面关闭期间保留，重新开启时复用服务并签发新链接，避免反复销毁监听端口。
仅保存页面开关时更新前端可见性和新链接签发许可，不重载 Agent、不回收暂停团队。
页面开关不计入记忆 Rail 或 Portal 连接配置指纹；与模型等配置一起保存时，其他字段仍按原规则生效。
Portal 配置同步异常仅记录异常类型，不阻断 Agent 配置重载；Agent 自身重载失败仍按原接口报告。
连接配置指纹未变化时，配置同步直接返回，不等待正在初始化的 Portal。
连接配置改变时等待服务锁最多 1 秒；等待超时不取消正在进行的初始化，下次打开按最新配置重新绑定。
获取锁后的资源释放仍沿用原有清理流程，1 秒限制仅针对锁等待。
HTTP API Key 优先使用非空配置值，尝试凭据解密，解密失败沿用原值以兼容历史明文配置。
配置值缺失或为空时直接使用 `JIUWEN_MEMORY_API_KEY` 明文值，不调用解密器；不记录凭据或解密异常正文。
Provider 签发新链接时读取宿主当前页面开关，不使用构建时快照，以响应关闭和重新开启。
关闭不删除已有记忆；已经签发给浏览器的授权会话仍遵循 Memory 原有有效期，本开关不代替权限撤销。

左侧导航及菜单的「记忆」入口读取同一页面开关，关闭时隐藏并卸载 iframe；
正在页面中时回到聊天，设置页入口保留。刷新从后端恢复；失败保存不发布新的导航状态。
前端丢弃旧请求和过期配置快照，不将授权 URL 保存到配置或浏览器存储。
保存成功后通过同源 storage 事件同步页面开关，使同一浏览器其他已打开页面及时隐藏入口、卸载 iframe；
通知只携带开关与时间戳，同时触发现有配置刷新事件，使已打开的设置表单重新读取服务端状态。
刷新不再次保存配置；无效通知不触发刷新。存储不可用时保持当前页正常生效。

Portal 独立于 Settings 上下文，首次进入或重连调用 `memory.portal.open`。
JiuwenMate 的记忆菜单复用同一 MemoryPage 和页面开关，不回退到设置页面。
SDK 不传 `allowed_frame_origins`，HTTP 不要求 `http.portal_frame_origins`；
嵌入不再需要来源白名单，但仍通过 Memory 签发的链接建立浏览器授权会话。
保留 iframe sandbox 和 no-referrer。仅为 Portal iframe 授予 `clipboard-write`，并在 sandbox 中允许 `allow-downloads`，
支持复制内容及导出 Markdown/JSON；不授予剪贴板读取、弹窗或顶层导航权限。
这些设置不等价于服务端的抗点击劫持保护，授权链接也不得复制分享。
需要限制嵌入来源的 HTTP 部署，应由 Memory 服务端或反向代理配置 CSP `frame-ancestors`，仅允许可信 Swarm 来源；
Swarm 不重新透传已取消的来源白名单参数，也不承诺替代服务端的嵌入控制。
HTTP 部署仍由配置文件指定，Swarm 不启动远程服务。

Portal 的模型配置属于 Memory，Swarm 不另存一套。只读状态、应用范围及持久化由 Memory 返回。

## 回归入口

Swarm：tests/unit_tests/agentserver/memory/test_memory_portal.py、tests/integration/test_memory_portal.py、
前端 tests/memoryPortal.test.mjs；同源代理与端点生命周期见 tests/unit_tests/channels/web/test_memory_portal_proxy.py。Gateway 复用协议登记与 Web handler 测试夹具。
设计取舍与边界见 [特性设计](../../../../feature-impl/F_20261125_1245_memory-portal-team-migration.md)。


## 内置服务的默认模型继承

默认值更新异步排队，不占用 Agent 配置重载的等待链路；同一监听器串行发布，合并尚未执行的连续更新。
发布成功才缓存同步状态，失败后保留原服务供后续重试。监听器停止后丢弃属于该实例的待处理更新。

个人版内置记忆 HTTP 服务未显式配置模型时，继承 `models.defaults` 中第一条
`is_default=true` 的配置；没有标记时取第一条。选择名称、地址、凭据与提供方作为一组。
显式 `sdk.llm`、`sdk.globals.llm_*` 连接配置或 `JIUWEN_MEMORY_*` 连接环境变量优先。

全局模型配置保存后，在 Runtime 的配置重载链路更新运行中的 Memory 默认值，不要求
重启或先创建会话；会话内选择模型不改变记忆默认值。调用在工作线程执行，保留服务
生命周期保护，失败只记录异常类型，不阻塞聊天模型配置更新。

显式 Local 连接在 provider 首次成功初始化后，以及全局模型配置重载时，异步通过当前安装凭证
调用 Local 服务的 `update_model_defaults`，更新 agent-memory 的默认模型配置。
Local `sync_turn` 不解析会话模型，不自动附加 `request_model`；会话与回合标识仍随写入传递。
重复初始化已就绪的 provider 不再次安排模型同步；记忆插件关闭时不因模型同步启动 Local 服务。
回归入口为 `test_default_model_sync.py` 与 `test_agent_reload_model_scope.py`。

Portal 保存的模型覆盖优先于宿主默认值；恢复整组连接后使用最新默认模型。保存覆盖、
凭据保护及客户端切换由 Memory 负责。独立远端服务仍使用自身的配置，不推送宿主密钥。

## 图片上传、模型同步与 Portal 卡片

个人版聊天加号上传的图片仅在服务端确认属于当前会话上传目录、为常规单链接文件时生成可信引用；剔除外部伪造的 image_memory_attachments。模型只有在用户明确要求保存时调用 agent_memory_image_submit。工具等待 /v1/add 的实际记忆 ID；超时和部分失败不自动重试。
图片写入按 SDK 能力或已认证的服务端能力和宿主上传目录授权执行。普通文本和经验记忆继续复用既有构建器，图片 KV 复用原 content.sqlite3，不更换普通持久数据位置。

同源代理允许 GET /v1/portal-images/capabilities、memories、preview/{64位ID}/{32位revision} 与 PUT uploads/{UUID}。页面静态资源允许 image.js；上传和预览仍经认证、Origin、大小和精确路由校验，不能扩大为任意文件代理。失败结果未知时先核对列表。

Portal 图片分类和原图预览、标签、正文由 Memory 提供，位于视频记忆之后。Swarm models.vision 的图片连接对应 Portal image，models.video 对应 vision，models.audio 对应 asr，Embedding 独立。来源指纹按项同步；宿主项改变才覆盖对应 Portal 配置，未改变时保留 Portal 独立覆盖，不反写 Swarm。图片理解重启后生效，不重解析历史图片；运行时仍保留 image_vision/video_vision 具名端口。


## 音频上传与记忆卡片

聊天加号的 WAV/MP3/M4A 从当前会话持久上传目录派生可信 audio_memory_attachments，拒绝伪造提示、外部路径和硬链接。仅在用户明确要求记忆时调用 agent_memory_audio_submit，等待原生记忆 ID，超时或部分成功须核对。
Portal 通过精确 /v1/portal-audios/ 路由代理能力、列表、上传、原件与证据；原件响应流式转发。CSP 仅允许同源及 blob 媒体。卡片为播放器、两行摘要和三个标签加省略；详情包含完整标签编辑、正文和可定位的播放器。
音频工具由 Memory 的完整音频能力装配决定，未开放本机准入的远端连接不注册。图像、视频、经验与普通文本继续沿用既有接口；音频原件与附件持久化在 scoped KV。
