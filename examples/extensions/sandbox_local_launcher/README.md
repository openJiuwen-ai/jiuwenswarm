# Sandbox 后端插件示例：E2B 形态 launcher 模板

演示 sandbox 后端插件通道（`SandboxLauncher` / `launcher_type`）的参考模板，设计见
`jiuwenswarm/server/docs/features/F_01_sandbox-backend-plugin.md`。**不是生产实现**：
`_create_carrier` 是 TODO 占位，真实载体创建归下游。

## 演示的契约

| 契约 | 做法 |
|---|---|
| **契约 A**：`launch()` 只返回 `base_url`，`sandbox_id` 留空 | 真正的 bwrap 沙箱由内置 jiuwenbox provider 在载体内部创建，`policy` / 文件上传 / idle TTL 才会生效 |
| **载体地址是动态产出** | `base_url` 是 launch 时建载体（E2B 微虚机）的返回值，不是配置输入；`launcher_params`（`sandbox_workspace` / `host_workspace` / `template` 等）经 `sandbox.<launcher_type>` 整块透传 |
| **host_path 由插件自定** | launch 时插件自己定 host_path（本例用 `host_workspace` 派生，可换任意规则）并写进 `extra_params.policy` 的 bind_mounts；框架不参与 |
| **delete 边界** | 只删该 key 对应的沙箱（`delete_jiuwenbox_sandbox`），不销毁共享 jiuwenbox server |
| **check_status / pause / resume** | 保持基类默认：探活恒 `RUNNING`，pause / resume 为空操作 |

## `launch()` 三段式

1. 建载体：用 E2B SDK 建微虚机 + 起 jiuwenbox，返回其 `base_url`（本例为 TODO 占位，
   返回固定地址模拟"远程载体已就绪"）；
2. 定 host_path：数据目录在载体上的真实位置，由插件自定（`_choose_host_path` 可替换）；
3. 写 bind_mounts：把 host_path bind mount 到沙箱内 `sandbox_workspace`，再返回 `base_url`。

## 目录

```
sandbox_local_launcher/
├── extension.yaml   # 扩展清单（ExtensionLoader 发现用）
├── extension.py     # E2BLauncher + register() / register_extensions()
└── README.md
```

## 下游落地要点

- 实现 `_create_carrier`：用 E2B SDK 按 `template` 等参数建微虚机并起 jiuwenbox（代码内已标 TODO）；
- 载体创建 / 销毁 / 健康检查 / 工作区同步 / 鉴权归下游，能力清单见 F_01「下游实现清单」；
- 观测钩子：`extension.stats()` 返回 `{"launch_calls": [...]}`，外部脚本可用它验证"每 key 一次 launch"；
- 插件通道（launcher 选择 / fail-closed / 清理）的框架行为由单测覆盖，见 F_01「验证」。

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
