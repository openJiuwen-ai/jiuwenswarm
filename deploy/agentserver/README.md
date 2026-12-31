# AgentServer HTTP / SSE

## 企业版部署

使用包含本次修复的 Gateway、AgentServer、Runtime 镜像和配套的 agent-runtime/deploy/jiuwenswarm-ee 部署工具。正常执行 `./deploy.sh up -n <namespace>`。不需要在 .env 中填写 Token 或提供 CA。

- 首次部署自动创建两个单键 Secret，后续部署复用并核对。Gateway 从 `jiuwenswarm-agent-rpc` 读取 `JIUWENSWARM_AGENT_RPC_TOKEN`。AgentServer 只从 `jiuwenswarm-agent-rpc-verifier` 读取 `JIUWENSWARM_AGENT_RPC_TOKEN_SHA256`（原始 Token 的 SHA-256 十六进制摘要，不含换行）。企业版 HTTP 缺少摘要、摘要格式无效或混入明文凭据时拒绝启动。限制 AgentServer 对明文 Secret 的读取权限。不要将它写入公共 ConfigMap、日志或镜像。
- 默认 HTTP 下，Gateway 在业务请求和 SSE 订阅中发送 `X-Agent-RPC-Token`。仅 GET /api/v1/health 免认证。缺少、重复或错误的凭据返回 401。企业版或非回环地址缺少有效配置时拒绝启动 HTTP 监听。非企业版允许回环 IP（含 127.0.0.2、::1）和 localhost（固定为 127.0.0.1）免配置。非企业版自管非回环部署可在 Gateway 和 AgentServer 注入相同的 JIUWENSWARM_AGENT_RPC_TOKEN。必须认证时若凭据缺失或无效，企业版中止启动。非企业版仅在 WebSocket 已就绪时继续提供 WebSocket 服务，此时 HTTP 不监听，依赖 HTTP 的部署仍须配置凭据。
- 已启用 link mTLS enforce 时维持证书和绑定校验，不接受 Token 替代证书。明文 HTTP 无法防止窃听与重放。仅允许可信服务访问，Gateway 必须使用经验证的用户身份。共享凭据无法区分各个持有者。
- 集群部署首次安装保持依赖顺序。存量 HTTP 部署同时更新两端时，部署工具先更新 Gateway，等待 Deployment 完成滚动并检查 GATEWAY_IMAGE、凭据引用与 /api/v1/health/agent-rpc 就绪探针，再更新 Runtime（full）或 AgentServer（routing/off）。单独升级后端时若已有 Gateway 尚未就绪或缺少引用，预检会中止。请使用包含对应代码的新镜像标签，环境变量存在不能证明旧镜像已经支持认证。
- 官方动态模板的凭据引用参与 Pod 版本计算。下次配置同步时旧 Pod 按原有机制排空。发布前核对管理面已保存模板的镜像版本，确认旧实例已退出。部署工具不覆盖已有管理面镜像。自定义模板、跨命名空间或仅离线渲染时须分别配置匹配的 Token 和摘要。手动配置须至少 32 位可见 ASCII 字符，推荐 32 随机字节的十六进制编码。从曾下发明文的版本升级时会自动补建摘要，不会自动轮换。旧凭据可能已泄露，迁移后应协调更新两个 Secret 并重启两端。摘要隔离仅防止从环境获取明文，失陷的接收进程仍可能截获请求头。
- Lite 两个运行面入口每次启动时生成一份临时凭据，仅 Gateway 接收明文。Runtime 和标准 AgentServer 子进程仅接收摘要。通过运行面脚本成对重启两个服务。
- full 模式部署后会核对在役 Pod 的镜像和凭据引用。镜像或凭据引用不匹配时等待排空，超过 WAIT_TIMEOUT_SECS（默认 300 秒）或无法核验 Pod 清单时，部署返回非零退出码及 failed 摘要，不会自动回滚已应用的资源。没有在役 Pod 时仅提示。管理面保存的历史模板差异仅告警，不改写模板。核实当前实例绑定并更新旧镜像，配置同步后确认旧 Pod 已排空。

### 按需启用 NetworkPolicy

在企业版部署工具的 .env.custom 设置 `AGENTSERVER_NETWORK_POLICY_ENABLED=true`，再执行常规 up。默认 false。full 随 Runtime 下发，routing/off 随 AgentServer 下发。策略只选中 AgentServer Pod。Gateway 自身监听的 8775 不受该策略管理。

| AgentServer 入站 TCP 端口 | 同命名空间允许来源 |
| --- | --- |
| 8766 | Gateway 和 Runtime（健康检查） |
| 18092 | Gateway（保留 WS 和文件桥接） |
| 8775 / 8321 | 分别带有 workswarm.io/agentserver-client=8775 或 8321 的 Pod |

同节点 kubelet 探针依赖节点流量规则。若探针经过额外代理，启用前核对实际来源。确认 CNI 支持、标签权限、其他入站依赖和叠加策略。部署后检查就绪状态、Gateway 业务及文件传输、非白名单来源阻断。将开关改回 false 只停止下发，不自动撤销现有隔离。若需回退，核对命名空间及策略所有权后按已渲染的 conf/agentserver-network-policy.yaml 删除相应策略。

## Enterprise deployment

Use matching Gateway, AgentServer and Runtime images with the updated enterprise deployment tool. Run `./deploy.sh up -n <namespace>`. It provisions and checks two namespace Secrets. Gateway reads `JIUWENSWARM_AGENT_RPC_TOKEN` from `jiuwenswarm-agent-rpc`. AgentServer receives only its SHA-256 hex digest, `JIUWENSWARM_AGENT_RPC_TOKEN_SHA256`, from `jiuwenswarm-agent-rpc-verifier`. No manual token or CA is needed for HTTP. Restrict access to the bearer Secret. A compromised receiver can still capture incoming headers. Upgrades reuse the existing token. Rotate both Secrets together after migrating from plaintext injection. Keep credentials out of logs, images and shared ConfigMaps.

HTTP requests and SSE subscriptions require exactly one matching `X-Agent-RPC-Token` except GET /api/v1/health. Invalid requests receive 401. Enterprise and non-loopback listeners require authentication. Only non-enterprise loopback IPs and localhost (pinned to 127.0.0.1) may run without credentials. Missing or invalid required credentials abort enterprise startup. Other editions can continue with an already available WebSocket listener while HTTP remains disabled. Enforced mTLS retains certificate and binding checks. Plain HTTP permits interception and replay. Restrict network access and trust only verified identities from service callers.

Use matching, versioned images in all three repositories and check saved Manager image references. Existing HTTP installations roll Gateway first and wait for its Secret reference and rollout before updating Runtime (full) or AgentServer (routing/off). Check that old dynamic Pods drain after configuration sync. The deployment tool does not replace stored Manager images. Lite generates one ephemeral credential each time the runtime plane starts. Restart Gateway and Runtime together. Custom or cross-namespace deployments and offline renders must provision matching credentials of at least 32 visible ASCII characters. Use 32 random bytes encoded as hex. Coordinate restarts for rotation.

The upgrade checks the Gateway image, Secret reference and /api/v1/health/agent-rpc readiness. In full mode, active Pod image or Secret reference mismatches must clear within WAIT_TIMEOUT_SECS (default 300 seconds). A timeout or unreadable Pod inventory fails deployment without rolling back applied resources. Historical templates and an empty inventory remain advisory.

Set AGENTSERVER_NETWORK_POLICY_ENABLED=true in .env.custom to deploy ingress rules with Runtime (full) or AgentServer (routing/off). The default is false. Gateway can access TCP 8766 and 18092, Runtime can probe 8766, and ports 8775 and 8321 require matching workswarm.io/agentserver-client labels. These rules select AgentServer Pods only. Verify node-local kubelet access, probe proxies, CNI enforcement, source labels, file transfers and denial of untrusted traffic. Turning off rendering retains deployed policies. Review ownership before removing them using the rendered manifest.

[Kubernetes NetworkPolicy](https://kubernetes.io/docs/concepts/services-networking/network-policies/)
