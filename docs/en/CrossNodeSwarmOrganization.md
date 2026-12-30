# Cross-node Swarm Organization

Use this setup when the Owner and its expert teams run on different servers. Teams execute tasks on their own nodes and share organization records and deliverables. For teams on one node, follow the [Swarm Organization guide](SwarmOrganization.md). To distribute members of a single team across nodes, see [Distributed Team](DistributedTeam.md).

中文：[跨节点 Swarm Organization 使用指南](../zh/跨节点SwarmOrganization.md)

## 1. Prepare the nodes

This example uses three Linux servers. Replace the private IP addresses and expert package IDs with your own.

| Node | Private IP | Role |
|---|---|---|
| A | `10.0.0.11` | Host the Owner and Gateway, initialize the schema and run the ZeroMQ broker |
| B | `10.0.0.12` | Host the software architecture design team |
| C | `10.0.0.13` | Host the technology insight team |

Run these commands from the repository root on each node. Skip the second command for an existing workspace. Follow the [quickstart](Quickstart.md) to configure a model on each node and verify that each team works locally.

```bash
uv sync --locked --extra distribute
uv run --no-sync jiuwenswarm-init
```

Limit network access to the nodes that need it.

- **PostgreSQL**. All three nodes use one database. A needs permission to create tables. Set `ORG_PG_DSN` to `postgresql+asyncpg://user:password@db-host:5432/jiuwen_org`. URL-encode special characters in the password.
- **ZeroMQ**. Reserve two separate TCP ports on A, here 19556 and 19557. Allow B and C to reach both. The application runs the broker on A.
- **Shared workspace**. Mount the same writable NFS export at `/srv/jiuwen/org` on all nodes. As the service account, write a test file on A and read its contents on B and C. Identical directory names alone do not share files.
- **Node identity**. Give each node a certificate from the same CA, with its private IP in the subject alternative name and both server and client authentication enabled. Keep each private key on its own node. Generate a distinct random token of at least 24 characters per node. Supply the same set of `JIUWEN_ORG_TOKEN_A`, `JIUWEN_ORG_TOKEN_B` and `JIUWEN_ORG_TOKEN_C` to each process. Keep passwords, tokens and private keys out of Git.

## 2. Configure the organization

Merge these settings into `~/.jiuwenswarm/config/config.yaml` on each node. Preserve existing model settings and avoid duplicate top-level keys. Keep the node list and team assignments identical. Set `node_id` to `a`, `b` or `c` respectively and adjust `tls` paths for each host.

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

Use installed package IDs in `expert_group_nodes`. Port 8443 serves HTTPS requests between nodes. Keep A's interface address in `broker_bind_host` on all three nodes.

## 3. Check the configuration

After setting the environment variables, run this from the repository root on each node. It reads the configuration without starting the services.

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

The first column should be `a`, `b` and `c` respectively. The second column should match across all nodes. If it differs, compare database addresses, broker endpoints, mount paths, node lists and expert assignments. Test database connectivity, certificates and the shared mount separately.

> This stage covers resource configuration and session settings. Inviting remote teams also requires the node service and direct Gateway connections. A successful configuration check alone does not verify cross-node collaboration.

## 4. Return to a single node

Finish running tasks and answer pending questions. Set `organization.mode` to `inprocess`, restart and create a new session. Older sessions keep their original mode. Retain shared resources and node settings while you still need distributed sessions. Once they are no longer needed, you can reduce the section to `organization: {mode: inprocess}`.
