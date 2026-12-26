# PTC WHL 发布与离线部署

WorkSwarm 主 WHL 保持 `py3-none-any`。支持 PTC 的发布版本把兼容的 V8 副包清单内置在主包里，原生 WHL 由 OBS 或制品服务按版本归档。用户正常安装并启动 WorkSwarm，在 PTC 配置及权限允许时选择对应模式即可。服务后台准备当前解释器的组件，首次 PTC 请求会等待组件就绪，普通模式无需等待。

## 发布流水线

不指定目标时在当前 runner 构建、隔离安装并冒烟测试，Linux 需在适用的 manylinux 环境验证实际标签和系统库兼容性。

```bash
python scripts/ptc_v8_release.py build --out-dir dist/ptc-v8-native
```

也可在 Apple Silicon Mac 上使用 Python 3.11、packaging、uv、Rust 和 Xcode 命令行工具构建四个平台。Linux 交叉编译通过 Maturin 使用 Zig，默认采用 `manylinux_2_28`，可用 `--compatibility` 覆盖。Windows 交叉编译使用 Maturin 的 xwin 支持和 Rust LLD，需将下方路径替换为 Windows x64 CPython 3.11 的 `python3.lib` 所在目录。

```bash
rustup target add aarch64-unknown-linux-gnu x86_64-unknown-linux-gnu x86_64-pc-windows-msvc
python scripts/ptc_v8_release.py build --target macos-arm64
python scripts/ptc_v8_release.py build --target linux-arm64
python scripts/ptc_v8_release.py build --target linux-x64
PYO3_CROSS_LIB_DIR=/path/to/windows/python311/libs python scripts/ptc_v8_release.py build --target windows-x64
```

默认输出目录为 `dist/ptc-v8-native`。本机构建自动在隔离环境中执行异步工具调用。交叉构建只校验制品元数据和目标标签，须将同一份可信制品传到对应目标机，核对 SHA-256 后运行 `python scripts/ptc_v8_release.py smoke --wheel <wheel路径>`。预期返回值为 42，校验通过时命令退出码为 0。

在发布节点收齐通过验收的 Windows x64、macOS ARM64、Linux x64/ARM64（以本次发布范围为准）制品。相同版本制品应保持不可变。将其上传至已批准的版本化 HTTPS 下载目录，并设置流水线变量 `PTC_V8_DOWNLOAD_URL` 为该目录。通过下述命令生成清单及从用户侧地址逐个验证内容。

```bash
python scripts/ptc_v8_release.py manifest --wheel-dir dist/ptc-v8-native --base-url "$PTC_V8_DOWNLOAD_URL" --output dist/ptc-v8-manifest.json
python scripts/ptc_v8_release.py verify-remote --manifest dist/ptc-v8-manifest.json
```

可重复传入 `--base-url` 添加镜像。正式发布必须完成远端验证，使用用户网络可访问的固定 HTTPS 地址。下载凭据由制品发布设施管理，客户端不需要 OBS 密钥。

构建主包时指定已验证清单。POSIX 使用：

```bash
export JIUWENSWARM_PTC_V8_MANIFEST="$PWD/dist/ptc-v8-manifest.json"
export JIUWENSWARM_PTC_ENABLED=true
bash scripts/build.sh
```

Windows PowerShell 使用：

```powershell
$env:JIUWENSWARM_PTC_V8_MANIFEST = (Resolve-Path dist/ptc-v8-manifest.json).Path
$env:JIUWENSWARM_PTC_ENABLED = 'true'
.\scripts\build.ps1
```

清单写入 Wheel 的 `jiuwenswarm/resources/ptc-v8-manifest.json`。内置清单的主包和包含 `packages/ptc-v8-native/Cargo.toml` 的源码工作区默认启用 PTC，优先级依次为环境变量、`ptc.enabled`、默认值。普通 Wheel 构建无需清单或 Rust 工具链。冻结桌面构建默认启用 PTC，可用 `JIUWENSWARM_PTC_ENABLED=0` 关闭。

## 离线交付

在原有 ZIP 或镜像中附带本次发布的 `ptc-v8-manifest.json` 与 `ptc-wheels/`。部署流水线使用目标解释器执行预置命令，并指定实际 WorkSwarm 数据根目录（如果没有指定则按运行配置解析）。

```bash
python scripts/ptc_v8_release.py preseed --manifest ptc-v8-manifest.json --wheel-dir ptc-wheels --data-root "$JIUWENSWARM_DATA_DIR"
```

预置制品位于本机 `cache/ptc-v8/wheels/`。Worker 启动及 PTC 准入走同一校验部署流程。已部署的缓存使用独立版本和哈希隔离，支持回滚，保留旧组件以保护正在运行的 Worker。持续下载失败或不支持的平台会在请求 PTC 时反馈暂不可用，其他模式仍可用。
