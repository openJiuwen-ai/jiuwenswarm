# 记忆 Portal

在「设置 → 记忆」中使用 **记忆管理** 开关，默认关闭，仅控制 Portal 页面入口。Work、Code、Team 的记忆功能沿用各自原有配置。
开启后点击左侧导航或菜单中的「记忆」，进入内嵌 Portal。关闭后入口隐藏，已打开的页面退出；已有记忆保留。

## 个人版默认连接

安装的 JiuwenMemory 支持 Portal 时，Portal 与记忆插件共用内置 HTTP 服务和存储，即使旧入口的模式仍配置为 `sdk`，也不会另起 SDK 实例。
仓库锁定的 PyPI 发行包 `JiuwenMemory==0.2.2` 支持基础 Portal，尚未提供托管 HTTP 模式的多模态模型配置接口，也不包含 Local 服务。桌面版可随包集成其他 Memory 构建，具体能力以实际安装的版本为准。
该模式下的 Hashing 配置回显和首次配置视频、音频模型后即时生效，需升级到支持相应接口的 Memory 版本。自动连接与采集授权见[编码记忆](编码记忆.md#启用与配置)。
旧 `0.2.1` 版本仅支持通过该服务读写记忆。
不需要另启服务、为 Portal 配置密钥或设置嵌入来源。Portal 页面、静态资源和业务请求统一经过 Swarm Web 同源代理；
浏览器只需能访问 Swarm 的 Web 地址，不需要访问或映射 Memory 的回环端口。此方式要求 Web 服务与托管 Memory 在同一台机器。
内置服务不可用时，Portal 不会回退到另一份 SDK 存储。页面只展示 Memory 允许查看的个人记忆，不绕过项目或团队权限。
个人版本地连接由 WorkSwarm 直接签发本机 Operator 会话，使 Portal 可以扫描并接入本机 Agent；
页面与其他个人版连接一样经过 Swarm Web 同源代理，首次进入默认显示记忆概览。该会话只用于浏览器
中的记忆页面，不授予聊天 Agent 本机管理权限。

以下配置显式开启管理页面：

```yaml
memory:
  builtin:
    provider: jiuwen
    jiuwen:
      portal:
        enabled: true
```

企业版继续使用其已配置的记忆 Provider。

### 视频记忆

当 Memory 服务报告视频资源能力可用时，记忆仓库会在「经验记忆」后显示「视频记忆」。
能力探测、资源列表、详情、封面和片段图片均经过相同的 Swarm Web 同源代理，无需另行暴露 Memory 端口。
视频内容上传和媒体读取按块转发，支持范围读取；可用操作、上传大小及解析条件以 Memory 返回的信息为准。
服务未启用视频资源能力时，入口仍会隐藏；Swarm 不通过强制显示入口绕过能力或权限检查。

Local 模式下，从聊天提交视频需要 Memory 支持本机服务发现和 Portal 视频上传。若提示缺少 Local 支持，请检查随包安装的 Memory 版本；若提示服务不可用，请检查本机服务及其数据目录。

在支持多模态配置的 Memory 版本中，打开「记忆 → 配置」可查看 Embedding，并分别设置视频理解和音频处理。服务支持热更新时，配齐并启用两项后即可上传视频。停用任一项会暂停新视频解析，已有记忆仍可查看。更换 Embedding 后按页面提示重启记忆服务，已有索引不会自动重建。

## 开关与页面

- 关闭后隐藏入口并卸载已打开的页面；记忆召回、自动回写和工具调用继续按原配置执行。
- 页面开关保存到 `memory.builtin.jiuwen.portal.enabled`，不修改模式开关、provider、连接和身份。
- 刷新恢复已保存状态，同一浏览器其他标签页同步入口和设置开关状态；保存不重载 Agent、不回收团队。
- 关闭页面不停止插件的内置服务；重新开启时复用服务并申请新授权链接。旧入口在连接配置变化或 Swarm 退出时释放自有 Provider，不关闭借用的会话 Provider。
- 重新进入或点击「重新连接」会申请新授权链接；链接不持久化。已有授权会话沿用 Memory 的有效期。
- 页面内的记忆管理、权限和模型设置由 Memory 提供。

排查 Swarm 托管的本地服务退出问题时，可查看记忆目录下的 `run/swarm-result.json`。
正常退出的回执为 `closed` 且 `pending` 为空。强制结束已就绪的实例后，Swarm 确认服务已退出，
取得服务锁并核对实例身份。若回执仍为 `ready`，Swarm 将其更新为 `failed` 并记录原因。
服务自己写出的 `closed`、`failed` 和未完成项会保留。Swarm 清理该实例的 `service.json` 和
`worker-session.json`，保留配置、记忆数据和安装记录。强退时可能仍有未完成的写入。

个人版「模型设置」修改的是内置记忆服务支持的 LLM，不会修改 Swarm 对话模型。保存后对后续模型调用生效，重启后保留。
覆盖值保存在 Memory 的本地配置数据库，不回写 Swarm 的 YAML；恢复字段默认值会移除覆盖，重新使用启动配置。

## 可选 HTTP 部署

配置文件仍支持连接独立服务：

以下配置显式开启管理页面：

```yaml
memory:
  builtin:
    provider: jiuwen
    jiuwen:
      mode: http
      portal:
        enabled: true
      base_url: http://127.0.0.1:8137
      api_key: "替换为服务密钥"
      identity_org: local
      identity_user: developer
```

密钥优先使用非空 `api_key`；配置值尝试解密，无法解密时保留原值以兼容历史明文配置。
未填写或留空时直接读取环境变量 `JIUWEN_MEMORY_API_KEY` 的明文值。

Swarm 后端和浏览器都须能访问该服务。此 Portal 连接不会改变个人版插件使用的存储。
不要求配置 `http.portal_frame_origins`。必须由后端获取授权链接，不能用裸 `/portal/` 替代。

Portal 授权链接不得复制分享。iframe 的 sandbox 和 no-referrer 不替代服务端抗点击劫持保护；
需要限制嵌入来源时，请在 Memory 服务端或反向代理设置 CSP `frame-ancestors`，仅允许可信 Swarm 来源。

Portal 初始化期间保存开关无需等待初始化；连接配置变化时等待服务锁最多 1 秒。
若锁等待超时，普通配置重载继续执行，下一次打开或重新连接 Portal 时按最新配置重新绑定。

## 页面网络等待与故障

Portal 端口登记失败不会停止正常运行的 Memory 服务。解除文件权限或占用问题后，
打开记忆页面或点击「重新连接」会重新尝试登记，无需为此重启记忆服务。

打开授权链接仍最多等待 45 秒。代理连接 Memory 最多等待 5 秒，页面及授权初始化网络等待 30 秒，
页面内业务接口网络等待 300 秒；这些不是整个操作的总耗时保证。服务未启动显示 503，连接失败为 502，等待超时为 504。
写入超时后先刷新查看结果，避免重复提交；Swarm 不自动重试。Memory 的权限或业务错误保留原状态。
同源内嵌 Portal 的复制优先使用浏览器 Clipboard API；API 不可用或拒绝时，复用 Swarm 的文本选择复制方式，
兼容普通 HTTP 访问及详情弹窗。两种方式均失败时提示手动复制，不显示复制成功。
该兼容仅用于同源 Portal，不向跨域独立服务注入代码，也不授予剪贴板读取权限。

单独使用 Vite 热更新开发前端时，需要保留一个使用相同 `JIUWENSWARM_DATA_DIR` 的 Python Web 服务，
并将 `JIUWENSWARM_PORTAL_WEB_TARGET` 设置为它的地址，例如 `http://127.0.0.1:6273`；Vite 使用另一个前端端口。
该目标是 Swarm Web 服务，不是 Memory 端口。正式 Web/桌面启动不需要此开发环境变量。

### 本地 Agent 接入初始化失败

若多个客户端同时提示「未能完成初始化或返回读写工具」，请检查记忆服务的数据目录，
Windows 默认是 `%LOCALAPPDATA%/jiuwen-memory`，其他系统默认是 `~/.jiuwen-memory`，
显式设置 `JIUWEN_MEMORY_HOME` 时使用该目录。`run/interpreter` 保存启动服务及客户端 MCP 桥接的程序。
源码启动 Swarm 不会自动替换已经运行的桌面版记忆服务，也不会覆盖这个程序路径。

若记录指向旧桌面包，并且该包缺少 `jiuwen_memory_adapter.continuity.mcp`，需要升级桌面包。
切换到源码环境时，保留记忆数据目录，并按以下顺序迁移需要更换解释器的客户端：

1. 备份 `run/interpreter` 和客户端接入配置，记录原项目、采集和 hook 设置，并关闭目标客户端。
2. 保持 `run/interpreter` 为原值，在记忆 Portal 中对目标客户端执行「断开连接」，确认其受管配置已清理。
   若提示用户修改或清理失败，先处理提示再继续。若已经改过解释器路径，先从备份恢复原值后完成断开。
3. 停止本地记忆服务，将 `run/interpreter` 改为已安装 JiuwenMemory 的虚拟环境 Python 绝对路径。
4. 重新启动记忆服务及 Swarm，重新打开记忆页面，按原设置接入目标客户端，再启动客户端加载新配置。

只修改路径不会替换已运行的服务。保留安装记录直接修改路径后重连，Codex、Hermes 的旧命令仍可能
触发「同名配置已存在或已被修改」；已移除安装的自动恢复不适用于仍存在的同一安装 ID。
已有记忆数据无需删除或重新初始化。

若客户端已接入但没有「导入历史记忆」按钮，请确认实际安装的 JiuwenMemory 包已包含本机 Operator
Portal 导入支持。源码启动仍会使用虚拟环境中已安装的包；仅拉取 `agent-memory` 源码不会更新它。
更新依赖后先在 Swarm 仓库运行 `uv sync`；若在本地使用相邻 `../agent-memory` 的 editable 覆盖，
还需同步更新该目录中的源码。然后重启记忆服务及 Swarm，并重新打开记忆页面。
导入入口还要求 Portal 绑定有效的 Swarm 安装；
直接打开未绑定目标安装的独立管理页不提供导入功能。
