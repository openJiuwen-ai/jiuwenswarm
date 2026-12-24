---
id: F_20261223_1658_ptc-wheel-obs-distribution
title: WorkSwarm 通用 WHL 与 PTC V8 独立分发实施
type: F
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - ptc-runtime
files:
  - jiuwenswarm/common/ptc_native_manifest.py
  - jiuwenswarm/common/ptc_native.py
  - jiuwenswarm/agents/harness/ptc/runtime/inprocess_v8_runtime.py
  - jiuwenswarm/agents/harness/ptc/manager.py
  - jiuwenswarm/runtime/request.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/worker/execution_host.py
  - scripts/ptc_v8_release.py
  - scripts/build.ps1
  - scripts/build.sh
  - setup.py
designs:
  - D-20261202-1105-ptc-mode
---

# WorkSwarm 通用 WHL 与 PTC V8 独立分发实施

## 关联依据与范围

- 已确认的分发方案见历史交接所引用的 `D:/wiki/jiuwenswarm/ptc-mode/package/PTC WHL 打包与 OBS 无感分发流程.md`。
- 既有 PTC 运行时设计 `D-20261202-1105-ptc-mode`；契约 [S_01_ptc-runtime-contract](../specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md)。本次扩展原生组件分发与准备行为，沿用惰性加载和权限闸门。
- 候选工作树基线 `origin/develop` 的 `d1ac5f597ed6bba3f405c237af9a134ae10e33b5`，独立分支 `build/swarm-package-ptc`，未涉及外仓改动。

## 实现与决策

- 发布流水线按平台调用 `scripts/ptc_v8_release.py build`，Rust/Cargo 锁定版本构建，隔离安装并执行 JS 与 Python 异步工具回调冒烟。通过 `manifest` 汇总固定版本制品大小、SHA-256 和下载地址；`verify-remote` 从已批准 HTTPS 地址回读校验。
- `JIUWENSWARM_PTC_V8_MANIFEST` 由发布方指定，Setuptools 将该清单写入 Wheel 构建产物。现有冻结桌面入口仍收集已安装的 V8，未内置清单的开发构建保留旧行为。普通主包保持通用平台标签。
- Worker 最小就绪后按 PTC 开关与权限后台预热；首次 PTC 创建、聊天回合及实际执行共享准备结果。缓存使用系统数据根，采用版本 / SHA-256 / 安装 generation 隔离，跨进程文件锁及原子 ready 记录。下载与安装有界重试，安装仅使用已校验本地 WHL，导入检查在隔离解释器完成，宿主仅首次真正执行时加载扩展。
- 离线预置由交付流水线调用 `preseed`，复用同一清单与缓存流程；无需运行时用户自行安装。为兼顾 Windows 文件锁与回滚，旧 generation 暂保留，后续可结合 Worker 使用状态引入清理策略。
- 构建发布及离线运维用法见 [中文指南](../../../docs/zh/ptc-wheel-distribution.md) 和 [英文指南](../../../docs/en/ptc-wheel-distribution.md)。

## 实际验证

- Windows Python 3.11 定向缓存/清单测试，13 个通过。覆盖非法清单、平台不匹配、离线复用与恢复、损坏下载切镜像、安装失败后重试、并发锁、等待取消和指定目录加载。
- 复用历史已构建 Windows x64 `0.1.0 cp311-abi3` Wheel（只读），在 CPython 3.12 实际 uv 安装、缓存重用、隔离进程导入与 V8 platform 初始化通过；原生 JS 异步工具冒烟返回 42。此结果证明当前 Windows 制品的部署链路，不作为本次重新构建或其他平台验收证据。
- 使用 Setuptools `python setup.py bdist_wheel` 构建 `workswarm-0.2.10-py3-none-any.whl`，检查包内清单与根据真实 Windows Wheel 生成的数据一致，主包不含原生二进制。构建验证使用测试 URL，未发布。现有深工作树路径超过 Windows MAX_PATH 的资源复制限制，使用临时盘符映射完成验证并撤销映射。
- 发布/桌面/构建回归测试 35 个通过；运行时与国际化验证结果见本次交付记录。

## Apple Silicon 构建验证

- `build --target` 支持 macOS ARM64、Linux ARM64/x64 和 Windows x64。复用原有元数据检查，增加目标标签校验。原生构建仍在隔离安装并通过异步工具调用后交付。交叉编译产物需在目标机上对相同 SHA-256 的文件运行 `smoke --wheel`。
- 本机使用 CPython 3.11、Rust 1.100.1、Maturin 1.17.0 生成四个 0.1.0 cp311-abi3 副包。两个 Linux ELF 的最高 GLIBC 符号版本为 2.28，作为本次 Zig 交叉构建默认基线。Windows PE x64 导入 python3.dll，链接器报告缺少 CRT 调试符号。仅 Windows 命令设置 PYO3_CROSS_LIB_DIR，避免 PyO3 在其他目标上查找 Windows 导入库。
- macOS ARM64 隔离安装、离线预置、缓存复用、延迟加载和真实异步工具返回 42 通过。发布脚本与缓存用例共 28 项通过。离线预览主包内四项摘要与原始副包一致，无下载地址，未构建 Web 前端。

## 配合事项与遗留

| 事项 | 当前状态与后续条件 |
| --- | --- |
| OBS 实际归档地址及权限 | 待制品平台确认 Bucket、固定版本前缀、用户网络可访问 HTTPS 域名或制品代理、镜像及上传权限。代码仅接受清单中的 HTTPS 地址；发布流水线生成清单并执行 `verify-remote`。不得在客户端嵌入 AK/SK。 |
| CI 发布集成 | 独立构建、清单、远端核验和预置命令就绪。待各平台 runner、现有日构建 ZIP/镜像流水线编排，由发布方确认不可变版本策略与外层交付件布局。 |
| 真实跨平台验收 | 新构建的 Windows x64 和 Linux x64/ARM64 副包待目标机实测。仍需核对系统基线、所有承诺 Python ABI 和 PTC 行为，完成用户网络环境首次在线与离线安装验证。 |
| 外部 Gateway | 本仓实现 Worker 准入等待及 Web 同 token 重试；网关实际 RPC 超时、取消和错误透传需在正式环境联合验证。 |
| 公共 PyPI 发布约束 | 主包通用 Wheel 已验证；Core/Gateway 等发布依赖的公共包元数据由既存发布工作处理。 |
| 缓存清理 | 旧版本和失效 generation 保留，避免破坏正在加载的 V8 或回滚。后续需结合实际运行占用引入安全回收。 |

未实际上传 OBS、修改外仓、发布主包或确认跨平台验收。
