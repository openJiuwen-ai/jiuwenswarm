# 沙箱后端插件示例：E2B 形态

演示如何实现一个沙箱后端：一个配置类（`E2BConfig`，对应 `sandbox.e2b.*`，字段、类型、默认值都在这里）
加一个直接实现 agent-core `SandboxLauncher` 的类（`E2BLauncher`），不需要继承任何平台基类。
**不是生产实现**：创建微虚机和建目录是 TODO 占位，真实载体创建归下游。
设计说明见 [F_04 §12.6](../../../jiuwenswarm/server/docs/features/F_04_session-scoped-sandbox-isolation.md)。

| 后端写的 | 平台据此做什么 |
|---|---|
| `config = E2BConfig` | 按它构造配置对象，只读取 `sandbox_workspace`，不代为检查配置 |
| `remote_workspace = True` | 不写宿主挂载；agent 的工作目录是 `sandbox_workspace`，技能目录是其下的 `skills` |
| `session_isolated = True` | 每个会话一台载体：隔离键按会话区分 |

## `launch()` 三段式

```python
async def launch(self, config, timeout_seconds, isolation_key=None):
    cfg = self.config.model_validate(config.extra_params or {})   # 按配置模型校验一次，不合法即报错
    base_url = await create_vm(cfg.template)                      # 1. 创建微虚机（TODO，由下游实现）
    session_dir = f"{cfg.host_workspace}/{isolation_key}"         # 每个会话一个数据目录
    await self._mkdir_in_vm(base_url, session_dir)                # 2. 先在虚机里建好要挂载的目录
    mounts = [{"host_path": session_dir, "sandbox_path": cfg.sandbox_workspace, "mode": "rw"}]
    self._apply_mounts(config, mounts)                            # 3. 把挂载写进 agent-core 的 policy
    return LaunchedSandbox(base_url=base_url)
```

- `launch()` 只返回带 `base_url` 的 `LaunchedSandbox`。真正的 bwrap 沙箱由内置 jiuwenbox provider 在
  载体内创建，`policy` / 文件上传 / idle TTL 才会生效。
- 同一份配置会被多个会话复用，每次用本会话的挂载**覆盖整个列表**，不要追加。挂载的源目录必须先在虚机
  里建出来，沙箱不会代为创建，缺失时沙箱启动失败。
- **已知限制**：agent-core 在创建沙箱时才读取这份共享配置里的挂载，并发会话可能挂上别的会话的目录。
  在 agent-core 按隔离键保存策略之前，示例的按会话挂载不构成文件隔离，见 F_04 §12.6 的已知遗留。
- 配置由后端自己校验：`launch` 开头按配置模型校验并报错；后端被选中时，`register()` 在注册入口再校验
  一次并把结果记进日志。

## 目录

```
sandbox_local_launcher/
├── extension.yaml   # 扩展清单（ExtensionLoader 发现用）
├── extension.py     # E2BLauncher + register() / register_extensions()
└── README.md
```

## 下游落地要点

- 实现 `launch` 里的两处 TODO：用 E2B SDK 按 `template` 创建微虚机并起 jiuwenbox，再建好要挂载的目录；
- 载体创建 / 销毁 / 健康检查 / 工作区同步 / 鉴权归下游，能力清单见 F_01「下游实现清单」；
- 观测钩子：`extension.stats()` 返回 `{"create_calls": [...]}`，外部脚本可用它验证"每会话一次"；
- 平台读取声明、组卡与配置错误时的行为见 `tests/unit_tests/agentserver/test_sandbox_backend_resolution.py`；
  示例后端本身不带单测。

## 加载

扩展搜索规则：**父目录下的每个子目录都是一个扩展**。把本目录复制到独立目录：

```bash
mkdir -p ~/jws-dev/exts && cp -r examples/extensions/sandbox_local_launcher ~/jws-dev/exts/
```

配置（或 `EXTENSION_DIRS` 环境变量）：

```yaml
extensions:
  extension_dirs: "/home/<you>/jws-dev/exts"
```

> 直接指向仓库的 `examples/extensions` 会连带加载同级的 `mcp_http_auth` 示例。

## 运行前置

- 仓库当前代码与可用 venv；`jiuwenbox` 已安装：`pip install -e ./jiuwenbox`；
- Linux / WSL 需要 `bwrap`（`apt install bubblewrap`），先验证 `bwrap --dev-bind / / true`；
- 仓库放 WSL 文件系统（`~/...`）而不是 `/mnt/d/...`：bwrap 挂载更快，权限更干净。

## 用户可以配置什么

`sandbox.launcher_type` 设为 `e2b`，各字段在 `sandbox.e2b.*` 下配置，不配置时取配置类里的默认值：

| 字段 | 默认值 | 含义 |
|---|---|---|
| `template` | 空 | 创建虚机使用的模板 |
| `sandbox_workspace` | `/workspace` | 沙箱内的工作区路径，也就是 agent 的工作目录，由部署使用的镜像决定 |
| `host_workspace` | `/data/sandbox` | 虚机内存放工作区数据的目录；每个会话使用 `<host_workspace>/<隔离键>` 一个子目录；所在的盘由虚机镜像或部署方挂到每台虚机上的同一路径 |
| `skills_host` | 空 | 可选。技能数据在**虚机内**的目录（不是运行 AgentServer 的宿主机路径），配置后只读挂到沙箱内工作区下的 `skills` |

## 其他约定

- **接入其他 E2B 类后端**：另写一个扩展，给出自己的配置类和 `SandboxLauncher` 子类，用
  `SandboxRegistry.register_launcher("aliyun", AliyunLauncher)` 注册；用户把 `sandbox.launcher_type`
  设为 `aliyun` 即可。一个进程同一时间只能使用一种后端（`sandbox.launcher_type` 是全局单值）。
- **`check_status`**：对 `base_url` 做健康探测，连接被拒返回 `KILLED`，超时等瞬时错误抛出。
  不覆写时 agent-core 的默认实现恒返回 `RUNNING`，无法感知虚机挂掉。
- **`delete`**：只删该隔离键对应的沙箱，不销毁共享的 jiuwenbox server。
