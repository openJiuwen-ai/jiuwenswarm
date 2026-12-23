---
id: F_20261205_1142_openjiuwen-security-jiuwenbox
title: Swarm 本机 JiuwenBox 切换至 openjiuwen-security
type: F
author: NickFuryXXX
author_email: huhuanran2@huawei.com
designs: []
design_note: 本次按已确认的本地启动和调用范围迁移，沿用 sandbox 配置契约。
modules:
  - jiuwenswarm/server/sandbox
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - pyproject.toml
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/utils.py
  - jiuwenswarm/server/handlers/sandbox.py
  - jiuwenswarm/server/management/sandbox.py
  - jiuwenswarm/server/sandbox/jiuwenbox_runner.py
  - jiuwenswarm/server/sandbox/jiuwenbox_server.py
  - jiuwenswarm/server/worker/execution_host.py
  - jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
path_time: '11:42'
path_time_note: 保留原文件名中的分钟精度。
legacy_type: feature
path_date_note: 原稿 .agents/agent-docs/features/F_20261205_1142_openjiuwen-security-jiuwenbox.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: openjiuwen-security-jiuwenbox
path_date: '2026-12-05'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261205_1142_openjiuwen-security-jiuwenbox.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: d91d7f729e411da290dc4fd22ba15dab1d45cb50
  migration_sha256: b3150ae68eb9f051f30a3728d859ca29ce603da9be94aed1b60a9de64910fb36
- migration_source: .agents/agent-docs/features/F_20261205_1142_openjiuwen-security-jiuwenbox.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: d91d7f729e411da290dc4fd22ba15dab1d45cb50
  migration_sha256: b3150ae68eb9f051f30a3728d859ca29ce603da9be94aed1b60a9de64910fb36
migration_source: .agents/agent-docs/features/F_20261205_1142_openjiuwen-security-jiuwenbox.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: d91d7f729e411da290dc4fd22ba15dab1d45cb50
migration_sha256: b3150ae68eb9f051f30a3728d859ca29ce603da9be94aed1b60a9de64910fb36
---

# Swarm 本机 JiuwenBox 切换至 openjiuwen-security

Swarm 自管的 JiuwenBox 最初使用官方提交 `713ebc842c0e61745dd7478d4bbf083b87b0f353` 完成联调。Swarm wheel 只打包本项目代码，JiuwenBox 模块、命令和策略模板由依赖安装。自管子进程使用隔离导入，避免工作目录和继承的 `PYTHONPATH` 影响来源。仓内源码保留供后续迁移，外部服务仍由部署方管理。

本地开发改用同级 `E:/project/workswarm/agent-security` 的 `develop`。Swarm 保留 `openjiuwen-security>=0.0.2,<0.2` 的发布依赖约束，启动 PS1 在同步时跳过该包，再从相邻仓构建安装，保留 JiuwenBox 策略和原生库的 wheel 布局。

Windows 与 Linux 共用 `sandbox.startup_mode: internal` 的启动流程。Windows 默认选择已安装包内的 `windows-policy.yaml`，沿用 Bearer 认证与官方 Windows 安装检查。Windows 默认给 Swarm 管理的工作区设置 ACL，额外项目目录由会话或显式环境配置选择。Windows 子进程接收独立进程组的退出信号，以便在停止时执行 JiuwenBox 的清理流程。

启动自管 Windows JiuwenBox 时，Swarm 后端用生效的策略调用官方 `win_setup ensure`。配置启用和 `/sandbox enable` 复用此流程。官方命令按缺项决定是否请求管理员授权，Swarm 等准备完成后再启动服务并检查健康状态。

主配置模板初始化到实例数据目录的 `config/config.yaml`，预置自管沙箱字段和 `enabled: false`。设置为 `true` 并重启后，内部启动和聊天启动屏障同时生效。迁移保留已有沙箱的启动模式、地址和显式认证设置。旧 Windows 自管配置缺少 token 相关字段时，迁移补上随机 token 开关。

首次复制实例配置后立即刷新路径缓存，使配置模块首次导入时使用实例 `config/config.yaml`。沙箱设置复用模型和权限配置的 `update_config()`，在同一文件锁内读取、修改并原子替换 YAML，保留现有注释。

固定版本的 Windows ACL 初始化引用了已移除的策略读取函数，公共沙箱管理器与 Windows 后端的创建参数及 PID 返回值也不一致。兼容代码限定在 Swarm 自管的 Windows 子进程。它使用同一份 UTF-8 策略、转接创建参数和 PID，并拒绝 Windows 后端不支持的宿主重定向。Core 的 `bash -lc` 交给 JiuwenBox 的 Windows 原生 Shell 解析，避免 Windows 把名称解析到 WSL 启动器。

无显式项目的 Windows 自管沙箱使用会话级隔离键，并挂载任务的 `work` 和 `outputs`。旧策略只挂载 Agent 的内部工作区，命令却使用会话 `work` 作为当前目录，触发 `CreateProcessAsUserW` 返回 126。

Windows 自管沙箱收到未指定 `PATH` 的执行请求时，Swarm 的服务适配层补入 Windows System32。调用方显式设置的 `PATH` 保持原值。

## 验证

- Windows 以本地 agent-core 和独立 `config.yaml` 启动完整 Swarm，Worker 与固定版 JiuwenBox 均达到就绪，启用状态写回配置。
- Windows 官方环境准备复核通过。Swarm 通过实际 SysOperation Shell 调用得到退出码 0，独立读取工作区文件确认内容为 `swarm-box-ok`。
- Windows 删除探针实例时，固定版本撤销沙箱账号所建文件的 ACL 遇到 `SetFileSecurity` 拒绝访问并返回 409。移除探针文件后重试返回 204，沙箱列表为空。Swarm 退出码为 130，自有进程均已结束。
- WSL Ubuntu 24.04 使用从同一提交打包安装的依赖和 bubblewrap，实际创建沙箱，执行命令并删除，HTTP 状态依次为 201、200、204。
- Swarm wheel 包含新的启动入口，无重复 JiuwenBox 模块或控制台命令。
- 后端回归 82 项通过，1 项跳过。打包依赖回归 52 项通过。
- Windows 上启动、配置和沙箱相关定向回归 91 项通过。空目录通过 App 初始化后，设置写回实例配置，资源模板内容保持原样。
- 后端环境准备相关定向回归 79 项通过。用模拟子进程验证准备成功后启动、失败时保留配置、取消时回收准备进程，以及复用现有服务时跳过准备。用官方实现和模拟系统状态验证环境已就绪时跳过安装、代理端口缺授权时调用补授权。未在新 Windows 主机上触发真实 UAC。
- Windows 会话挂载修复通过 79 项 Swarm 定向回归。Windows 服务适配层通过 6 项定向回归。用原官方固定版本和 Swarm 修复组合验证，裸 `whoami` 返回 `jbx-sandbox`。原生搜索在父目录不可读取时返回 409，切换到可读取的父目录后因缺少 `FILE_SEARCH` 审计枚举返回 500。
- 本地 `develop` 的 JiuwenBox 修复通过 13 项定向回归。使用脚本从本地工作区构建的包，在独立真实 Windows 沙箱执行裸 `whoami` 返回 `jbx-sandbox`，在 `Documents` 下搜索返回 HTTP 200 并找到测试文件，实例删除返回 HTTP 204。

### Windows 工具自检复验

会话自检复现两个独立问题。JiuwenBox 默认将沙箱标记为 `process`，实际选择 Windows runner。文件搜索按实际运行时分流，避免向 Windows runner 发送只适用于其他运行时的列表参数。内部 Windows 启动明确选择 `windows`，本地 Core 为该运行时转发 PowerShell，并在沙箱内用 `Select-String` 搜索，避免引用宿主用户的 WinGet 路径。

独立监听端口使用相同的 Swarm SysOperation 构造链路复验。默认 `process` 标记的沙箱支持精确文件名和 `*.txt`，返回 HTTP 200。实际 `glob` 找到 `toolcheck.txt`，`grep` 内容、匹配文件、计数三个模式通过，无匹配返回零条。裸 `whoami` 返回 `jbx-sandbox`。Swarm、Core、Security 定向回归分别通过 12、2、3 项。Core 另有两项依赖已有测试服务的测试跳过。

后续修正 Windows `grep` 回退策略。Core 保留两个环境变量、随包二进制和宿主 PATH 的候选顺序，并从沙箱 PATH 与系统级 PATH 查找 `rg.exe`。候选先在沙箱里执行版本探测，通过后才运行实际搜索。全部不可用时使用 `Select-String`。独立 Windows 沙箱实测第一配置路径不可访问时使用第二配置路径，沙箱 PATH 可用时运行 ripgrep，无可用 ripgrep 时回退。验证了类型、多行、无匹配和无效正则，Core 定向测试 37 项通过、6 项跳过。

### 检视修订

发布依赖恢复上界 `<0.2`，锁文件仍使用 PyPI 的 `0.0.2`，本地 PS1 继续安装同级工作区源码。Windows 环境准备的 180 秒预算覆盖官方命令中的管理员授权等待。超时终止 Swarm 直接启动的准备进程，本次启动返回失败。源码环境缺少已安装的 Swarm 模块时，隔离启动返回安装提示。

显式 Windows PowerShell 走沙箱执行，Bash 的排除命令规则继续按 Bash 语法处理。Core 的 `grep` 经公开的系统操作配置读取沙箱运行时。Windows 搜索遇到不可检查的父目录时继续要求路径与规范路径精确相同。

离线锁校验通过。真实 Windows 测试子进程在缩短的预算内被终止并回收，未触发 UAC。Swarm 定向测试 38 项通过，Core 定向测试 49 项通过、24 项跳过。另用独立真实 Windows 沙箱复测 `glob`、`grep` 和 `whoami`。

覆盖本地开发与 Python wheel。企业独立沙箱镜像和冻结桌面包需按其交付入口验证。
