# 智能体一体机工作台 / MindAgent Workbench

品牌版桌面应用及安装包使用品牌清单中的中文名称（`brand.title.zh`）。启动画面和工作台按界面语言显示名称。默认产品配套的品牌包是 `demo.brand`，连接页和登录页由 `demo.system` 提供。

打包时可以从指定版本的 WebUI 品牌 ZIP 取应用名称、系统图标和 Electron 启动画面。发布清单的 `brand` 记录包的 `id`、`version` 和 `sha256`。构建器从扩展仓的 `plugins/<id>/<version>/packages/` 读取 ZIP 并验证校验值。

```bash
bash scripts/mindagent/build-macos.sh /path/to/jiuwenclaw-extensions /path/to/new-delivery [清单]
```

```powershell
.\scripts\mindagent\build-windows.ps1 -ExtensionsDirectory C:\path\jiuwenclaw-extensions -DeliveryDirectory C:\path\new-delivery [-ReleaseManifest C:\path\desktop-release-plain.json]
```

| 发布清单 | 安装时看到的应用 | 首次进入工作台 |
| --- | --- | --- |
| `desktop-release.json`（默认） | 使用 `demo.brand` 的名称、图标和启动画面 | 使用当前工作区已安装、启用的插件 |
| `desktop-release-bird.json` | 使用 `bird.workbench` 的名称、图标和启动画面 | Bird 登录功能需要用户安装并启用 Bird ZIP |
| `desktop-release-plain.json` | 使用 WorkSwarm 原版素材 | 使用当前工作区已安装、启用的插件 |

品牌 ZIP 会单独放在安装包旁边，用户可以在「我的扩展」中导入。安装桌面应用和首次启动都不会往工作区写入该插件。工作区没有登录插件时直接进入工作台。产品清单不能预选登录入口。

品牌清单显式指定 `installationId` 为 `com.openjiuwen.mindagent.desktop`，用于独立安装和升级。Plain 清单省略该字段，Windows 沿用 WorkSwarm 原有的 Inno Setup AppId，macOS 沿用 `com.workswarm.desktop`。Windows 打包需要 Windows x64 构建环境。

## 本机数据 / Local data

用同一系统账号完全退出 WorkSwarm 后打开 MindAgent，两者沿用同一个 WorkSwarm 数据根，默认是 `~/.jiuwenswarm`。原有本机模型、项目、对话和已安装插件都保留。隔离测试可给启动进程设置 `JIUWENSWARM_DATA_DIR`。

The installer uses the brand archive only for the application name, platform icons and Electron launch artwork. To enable any workspace features from that archive, import the separate ZIP in **My Extensions**. A clean workspace opens without a sign-in extension. Both apps use the same WorkSwarm data root and should be run in turn.

## 打包机准备 / Build machine

打包机需要 Electron 运行时和 Bun、Node 22。`jiuwenswarm/channels/desktop/electron/node_modules/electron/dist/Electron.app` 缺失时，构建脚本会联网下载 Electron；网络不可达时可从同版本（`package.json` 中的 `electron`）的另一份检出用 `cp -cR` 克隆 `dist` 目录。

## 设备模型导入

MindAgent 的入口插件 demo.system 在登录后可选择导入当前设备的可调用模型。宿主通过该插件当前工作区已授权的连接读取设备目录，经本机 Gateway 保存配置。模型目录发给浏览器前由宿主裁剪，模型凭据保留在后端。退出并重新登录相同设备和账号时更新原导入条目。普通本机模型、默认项和会话归属沿用既有行为。

本机会话选用已导入模型时，本机执行工具并保存文件和历史。设备会话仍由设备选模、执行和保存。模型配置中的 `imported_model_source` 可用来核对导入条目的服务和设备地址。
