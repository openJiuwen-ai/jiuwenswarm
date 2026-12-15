# MindAgent 桌面构建示例 / MindAgent desktop example

用 Swarm 的原生前端和 Electron 桌面壳构建本地测试包。此示例使用 [mindagent.workbench 1.0.0](https://gitcode.com/xiaoyao42/jiuwenclaw-extensions/tree/6cbc330e53bf0c063927f82a59aab8232fc6cfe5/plugins/mindagent.workbench/1.0.0)。插件提供应用图标、启动画面、主题、登录、快捷任务及会话来源选择。它随应用交付，用户无需导入 ZIP。

Build a local test package using the Swarm frontend and Electron. The bundled WebUI product provides the icons, launch artwork, sign-in, theme, shortcuts and conversation location selector. The user does not install a separate ZIP.

## 构建 / Build

在 Swarm 仓库根目录运行。先按[桌面构建说明](../../docs/zh/desktop-electron-packaging.md)准备对应平台的工具。扩展仓只提供构建输入，输出目录必须尚不存在。以下示例使用相邻的扩展仓检出。

Run from the Swarm checkout with the platform build tools installed. The output directory must be new. The extension repository is only needed at build time.

1. 获取固定的产品版本 / Fetch the pinned product

```sh
git clone https://gitcode.com/xiaoyao42/jiuwenclaw-extensions.git ../mindagent-inputs
git -C ../mindagent-inputs checkout --detach 6cbc330e53bf0c063927f82a59aab8232fc6cfe5
```

2. 选择构建平台 / Select the build platform

```bash
bash scripts/mindagent/build-macos.sh ../mindagent-inputs ../mindagent-macos
```

```powershell
.\scripts\mindagent\build-windows.ps1 -ExtensionsDirectory ..\mindagent-inputs -DeliveryDirectory ..\mindagent-windows
```

## 产品与数据 / Product and data

[产品清单](desktop-release.json)指定独立安装标识、插件 ID、版本及 SHA-256。两个脚本均调用[通用构建器](../desktop_release.py)。更换产品版本时同步更新清单及输入仓库提交，重新打包。示例使用本地测试签名或无签名，产品方需另行完成正式签名与发布。

The release manifest pins the installation identity and WebUI archive. Update the version, digest and input revision together. These examples create test builds only. Production signing and distribution belong to the product pipeline.

首次打开可以跳过登录，仅使用本机。登录一体机后，插件请求导入可调用模型，默认使用一体机创建会话。用户可在新会话中切换运行位置，已有会话仍归原端。应用与 WorkSwarm 默认共用本机数据根，切换应用前请完全退出另一款。内置插件只在本产品生效。隔离测试时可指定独立的 `JIUWENSWARM_DATA_DIR`。

Skip sign-in to use the local workspace. After sign-in the plugin requests model import and defaults to the appliance. Switching the location for a new chat does not move existing sessions. Fully quit one app before switching to the other. WorkSwarm shares the default local data root but does not load this bundled product.
