# 接入 Agentic Hub

JiuwenSwarm 默认连接官方 Hub `https://agentichub.openjiuwen.com`，不需要额外配置。浏览、搜索和安装公开资产不要求登录，发布和删除资产需要登录 Hub。本文说明各配置项的作用，以及如何改为连接自建 Hub。

## 配置项

| 配置项 | 作用 | 默认值 |
|---|---|---|
| `AGENTIC_HUB_BASE_URL` | Hub 根地址 | `https://agentichub.openjiuwen.com` |
| `AGENTIC_HUB_USER_TOKEN` | 访问需要身份的 Hub 接口（发布、删除、推荐）时使用的用户令牌 | 空 |
| `AGENTIC_HUB_SYSTEM_TOKEN` | 系统令牌，与用户令牌只能配置一种 | 空 |
| `AGENTIC_HUB_ALLOWED_DOWNLOAD_HOSTS` | 允许下载资产包的主机，多个用逗号分隔 | 华为云 OBS 通配域名、`127.0.0.1`、`localhost` |
| `AGENTIC_HUB_TIMEOUT` | 请求超时时间（秒） | `60` |
| `AGENTIC_HUB_ALLOW_INSECURE_HTTP` | 是否允许连接使用明文 HTTP 的 Hub | `false` |
| `AGENTIC_HUB_VERIFY_SSL` | 下载专家、专家团资产包时是否校验 Hub 的 TLS 证书 | 校验 |

旧变量名 `TEAM_SKILLS_HUB_*` 仍然可用。`AGENTIC_HUB_*` 的值非空时优先，为空时读取旧变量名。

## 设置方式

以下三种方式写入的是同一组变量：

- **环境变量或 `.env` 文件**：直接填写上表中的变量名。
- **设置面板**：在「配置信息」的 Agentic Hub 分组填写「Agentic Hub 地址」「Agentic Hub 用户Token」「Agentic Hub 系统Token」「Agentic Hub 下载白名单Hosts(逗号分隔)」。
- **TUI 命令**：执行 `/teamskills config --market-url <Hub 地址> --token <令牌>`，也可用 `--system-token` 和 `--allowed-download-hosts`。

修改后重启 JiuwenSwarm，让所有进程读取到新配置。

TUI 的 `/teamskills publish` 和 `/teamskills delete` 需要通过 `--token` 或 `--system-token` 提供令牌，也可以用 `/teamskills config` 或上表中的变量预先配置。单次命令可以用 `--market-url` 临时指定 Hub 地址。

## 登录 Hub

在发布面板点击「使用 GitHub」或「使用 GitCode」，浏览器会打开 Hub 的登录页。授权完成后返回 JiuwenSwarm，即可提交发布。

- 登录由 Hub 完成，JiuwenSwarm 不保存 GitHub 或 GitCode 的应用密钥。
- 目前支持 GitCode 和 GitHub 两种登录方式。Hub 开通的其他登录方式（例如 Keycloak）不能在 JiuwenSwarm 内发起登录。
- 登录状态只在当前浏览器会话中有效，关闭页面后再次发布需要重新登录。

## 连接自建 Hub

1. **填写 Hub 地址**：把 `AGENTIC_HUB_BASE_URL` 设为 Hub 的根地址，例如 `https://hub.example.com`。
   - 必须使用 `https`，且不能带路径前缀。部署在子路径下（例如 `https://example.com/hub`）的 Hub 可以浏览，但无法登录和发布。
   - 只有本机回环地址 `http://127.0.0.1:<端口>` 可以直接使用 HTTP。其他 HTTP 地址需要在受信的联调环境中设置 `AGENTIC_HUB_ALLOW_INSECURE_HTTP=true`，生产环境保持 `false`。
2. **在 Hub 侧配置登录**：按 Hub 文档中的 [OAuth 登录配置](https://github.com/openJiuwen-ai/skillhub/blob/develop/docs/zh/6.%20%E8%BF%90%E7%BB%B4%E6%8C%87%E5%8D%97/%E5%9F%BA%E7%A1%80%E9%83%A8%E7%BD%B2/OAuth%E7%99%BB%E5%BD%95%E9%85%8D%E7%BD%AE.md) 开启 GitCode 或 GitHub 登录，JiuwenSwarm 内的登录才能使用。
3. **确认下载白名单**：安装时 JiuwenSwarm 从资产包的下载地址获取文件。下载地址的主机不在默认白名单内时（例如自建的对象存储），把这些主机加入 `AGENTIC_HUB_ALLOWED_DOWNLOAD_HOSTS`，例如 `hub.example.com,minio.example.com`。设置该项后会取代默认列表。
4. **确认网络可达**：运行 JiuwenSwarm 的机器必须能访问 Hub。执行 `curl <Hub 地址>/api/v1/site/config`，返回 JSON 说明可以访问。

## 企业版

`AGENTIC_HUB_AUTH_MODE` 决定发布时如何确认身份：

- `gitcode`（默认）：在 JiuwenSwarm 内通过 GitCode 或 GitHub 登录 Hub。
- `keycloak`：使用网关登录后传入的身份，不在 JiuwenSwarm 内登录 Hub。此时 Hub 地址必须是自建 Hub，不能是官方 Hub。

企业版的 Skill 发布存储要求使用 `keycloak`，未设置时发布不可用。

## 验证

1. 重启后打开「技能 → 技能广场 → SwarmSkills在线搜索」，搜索一个关键词。能返回结果，说明 Hub 地址可达且允许匿名访问。
2. 打开一个技能的「发布」面板，确认面板中显示的目标 Hub 地址正确，再登录并提交。

出现问题时按现象排查：

| 现象 | 检查项 |
|---|---|
| 搜索或安装提示无法连接 Hub | Hub 地址是否正确，运行 JiuwenSwarm 的机器能否访问 Hub |
| 点击登录后提示发起登录失败 | Hub 地址是否为 `https` 且不带路径前缀，是否使用了未被允许的 HTTP 地址 |
| 登录后仍无法提交 | Hub 是否开启了 GitCode 或 GitHub 登录 |
| 安装时提示下载主机不在白名单 | 下载地址的主机是否已加入 `AGENTIC_HUB_ALLOWED_DOWNLOAD_HOSTS` |
