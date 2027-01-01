# 跨节点 Swarm Organization 使用指南

当主团和专家团安装在不同的服务器上时，可以让各团在自己的节点执行任务，共用组织任务记录和交付文件。如果所有团队都在同一节点，沿用[单节点配置](SwarmOrganization使用指南.md)即可。如果要把同一个 Team 的成员分到不同节点，参见[分布式 Team](分布式Team.md)。

English: [Cross-node Swarm Organization](../en/CrossNodeSwarmOrganization.md)

## 一、准备三台节点

以下示例使用三台 Linux 服务器。请将示例 IP 和专家团标识替换为实际值。

| 节点 | 内网地址 | 用途 |
|---|---|---|
| A | `10.0.0.11` | 运行主团和 Gateway，初始化组织表，转发 ZeroMQ 通知 |
| B | `10.0.0.12` | 安装并运行代码架构设计专家团 |
| C | `10.0.0.13` | 安装并运行技术洞察专家团 |

在三台节点的仓库根目录执行以下命令。已有工作区只需执行第一条。按[快速开始](Quickstart.md)配置各节点使用的模型，确认专家团能在所在节点独立运行。

```bash
uv sync --locked --extra distribute
uv run --no-sync jiuwenswarm-init
```

准备以下共享资源。端口仅向需要访问的内网节点开放。

- **PostgreSQL**。三台节点连接同一个数据库。A 使用的账号需要建表权限。通过环境变量 `ORG_PG_DSN` 提供连接串，格式为 `postgresql+asyncpg://用户名:密码@数据库地址:5432/jiuwen_org`。密码中的特殊字符需进行 URL 编码。
- **ZeroMQ**。A 上预留两个不同的 TCP 端口，示例使用 19556 和 19557。B、C 需要能连接这两个端口。应用在 A 启动通知代理，无需另装代理服务。
- **共享工作区**。将同一个 NFS 目录挂载到三台机器的 `/srv/jiuwen/org`，确认运行账号可以读写。在 A 写入一个测试文件，在 B、C 验证能读取相同内容。仅创建同名目录无法共享文件。
- **节点身份**。每台机器使用同一 CA 签发的独立证书，证书需包含本机内网 IP，支持客户端和服务端认证。各节点仅保存自己的私钥。为 A、B、C 分别生成一个不同的随机令牌，长度至少 24 个字符。向每个进程注入同一组 `JIUWEN_ORG_TOKEN_A`、`JIUWEN_ORG_TOKEN_B`、`JIUWEN_ORG_TOKEN_C`。不要把密码、令牌或私钥提交到仓库。

## 二、配置组织

将下面的字段合并到每台节点的 `~/.jiuwenswarm/config/config.yaml`。保留已有的模型配置，同一个顶层键只写一次。三台节点共用同一份节点表和专家团分配表，仅将 `node_id` 分别设为 `a`、`b`、`c`。各节点证书目录不同时，按实际路径调整 `tls`。

```yaml
experimental:
  team_organization_ui_enabled: true

organization:
  mode: distributed
  node_id: a
  storage:
    schema_node_id: a
    connection_string: "${ORG_PG_DSN}"
  transport:
    broker_node_id: a
    broker_bind_host: "10.0.0.11"
    pubsub_publish_addr: "tcp://10.0.0.11:19556"
    pubsub_subscribe_addr: "tcp://10.0.0.11:19557"
  workspace:
    root_path: /srv/jiuwen/org
  tls:
    ca_file: /etc/jiuwen-org/ca.pem
    cert_file: /etc/jiuwen-org/node.pem
    key_file: /etc/jiuwen-org/node.key
  nodes:
    a: {endpoint: "https://10.0.0.11:8443", auth_token_env: JIUWEN_ORG_TOKEN_A}
    b: {endpoint: "https://10.0.0.12:8443", auth_token_env: JIUWEN_ORG_TOKEN_B}
    c: {endpoint: "https://10.0.0.13:8443", auth_token_env: JIUWEN_ORG_TOKEN_C}
  expert_group_nodes:
    software-architecture-design: b
    technology-insight: c
```

`expert_group_nodes` 使用已安装的专家包标识。示例中的 8443 用于节点间 HTTPS 请求。`broker_bind_host` 是 A 的网卡地址，B、C 也保留这个值。

## 三、检查配置

在注入环境变量后，分别在三台节点的仓库根目录执行以下命令。此步骤只读取配置，不会启动服务。

```bash
uv run --no-sync python - <<'PY'
from jiuwenswarm.common.config import get_config
from jiuwenswarm.server.runtime.distributed_organization import OrganizationSettings

settings = OrganizationSettings.from_config(get_config())
if not settings or settings.mode != "distributed":
    raise SystemExit("Check organization.mode")
print(settings.node_id, settings.configuration_id)
PY
```

第一列应分别为 `a`、`b`、`c`，第二列的配置标识应完全一致。如果不一致，先核对数据库地址、通知端口、挂载路径、节点表和专家团分配表。配置标识相同只表示配置匹配，还需单独验证数据库连接、证书和共享目录。

> 本阶段提供共享资源配置和会话记录。实际邀请远端团队还需要节点服务和 Gateway 直连支持。只包含配置模块的版本可执行上述检查，不能据此判断三机协作已经可用。

## 四、切回单节点

完成正在执行的任务并处理待回答的问题后，将 `organization.mode` 改为 `inprocess`，重启并新建会话。已有会话沿用创建时的运行模式。若还要访问旧的跨节点会话，需保留原有共享资源和节点配置。确认不再使用后，可将整个 `organization` 段精简为 `organization: {mode: inprocess}`。
