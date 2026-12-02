# 系统插件安装与状态核对

开发前可以查询插件和依赖状态；install、reload、uninstall 等写操作按用户意愿执行。
命令连接当前 Swarm 实例，不扫描端口、不读取浏览器凭据，也不自行拼接认证参数。

## 1. 选择入口

| 运行方式 | 终端入口 |
| --- | --- |
| 源码、Wheel | 当前环境已有的 `jiuwenswarm extension` |
| EXE、DMG | `JIUWENSWARM_EXECUTABLE` 指向的现有后端程序，后接 `extension` |

Windows 使用 PowerShell 时直接调用程序路径，不再嵌套一层 `powershell -Command`。已知入口时先 query；
只有命令或参数不识别时才查看 `extension --help`。

## 2. 开发前查询

按目标 ID 查询当前状态；已知 domain 时一并指定：

```text
jiuwenswarm extension query "<package_id>" --domain agentserver --json
```

- 从 `state.active` 取得当前活动版本和根目录；没有活动版本时查看 `state.installed_packages`。
- 修改已有插件时，只使用查询返回的安装目录，不拼接用户家目录或扫描历史工作区。
- 查询成功且没有记录，才能按首次版本处理；查询失败不能当作没有安装。
- 对 `requires.packages` 中的每个硬依赖，核对目标 ID、活动版本和版本约束。
- 可选插件集成、MCP、HTTP 服务和语言包不属于 `requires.packages`，分别检查其实际状态。

CLI 或连接暂时不可用时，已有源码和执行环境仍可开发、测试和打包，但要说明尚未核对版本与安装冲突。

## 3. 安装最终 ZIP

先用最终验证脚本通过同一份 ZIP，再执行一次安装：

```text
jiuwenswarm extension install "<最终 ZIP 路径>" --json
```

检查退出码、总体状态、原始 Report、package ID、目标版本、domain、generation、活动记录和实际安装目录。
安装成功报告已经包含查询状态时直接使用，不为同一结果重复 query；结果缺失、失败或用户要求时再补查。

注意：

- ZIP 必须位于运行服务可读取的路径；终端命令不上传本机文件到远程宿主。
- 同 ID 新版本按宿主多版本机制安装，旧版本保留；同版本不能靠卸载重装绕过冲突。
- 超时、断连或结果未知时只查询状态，不重复发送 install。
- `ui_notified` 只证明宿主发出了页面更新通知，不证明浏览器已经显示正确效果。
- 安装命令不自动启动外部服务；需要的运行依赖按第 5 节在业务验证前准备完成。

## 4. 查询、重载和卸载

```text
jiuwenswarm extension query "<package_id>" --json
jiuwenswarm extension reload "<package_id>" --json
jiuwenswarm extension uninstall "<package_id>" --json
```

Gateway 插件增加 `--domain gateway`。

- **query：** 核对 installed 和 active，不能只看目录中的最大版本。
- **reload：** 读取活动安装副本。修改来源目录或原 ZIP 不会自动改变安装副本。
- **正式升级：** 验收结束后的新需求复制源码、递增版本、重新测试并 install 新 ZIP。
- **验收内调整：** 保持当前版本，把已测试修改同步到活动安装副本后 reload；不 uninstall，也不重复 install 同版本。
- **uninstall：** 只在用户明确删除时执行，并核对依赖方、Handler、UI 和资源清理。

写操作失败时先阅读 Report 并检查旧活动版本是否保留；不能用后续 query 成功补写原操作成功。

## 5. 准备运行依赖

| 层 | 处理方式 |
| --- | --- |
| 系统插件 ZIP | 只包含插件源码、manifest、必要资源、说明和测试 |
| 可自动准备的依赖 | 使用固定版本、锁文件和项目已有包管理器，在依赖自己的目录安装或构建 |
| 用户控制的条件 | 凭据、付费许可、人工登录和外部部署权限需要用户处理 |

用户要求“安装并生效”时，可自动化且已授权的 npm／Python 依赖、MCP 或本地服务准备属于本轮工作，
不能在最后简单要求用户自行安装。

准备顺序：

1. 从固定版本 manifest、锁文件和 README 确认依赖、启动命令、地址、健康检查和停止方式。
2. 静态检查未知生命周期脚本和二进制；不升级无关包，不做无必要的全局安装。
3. 在依赖自己的目录执行安装和构建，不修改宿主依赖，也不把产物写入 Skill 目录。
4. 启动服务并验证真实协议、版本和一次无副作用调用，再验证插件链路。
5. 记录进程由谁管理、reload／uninstall 是否停止，以及应用重启后是否能恢复；没有托管机制时不作自动恢复承诺。

端口监听只证明进程存在；健康检查、MCP 工具清单、HTTP 响应和真实业务调用分别验证。
浏览器和后端的 `localhost` 可能不是同一环境，页面还要核对浏览器可达地址及嵌入响应头。

## 6. 安装后的业务验证

使用主流程确定的真实业务入口验证需求。依赖事件的 Handler 等下一次正常操作触发；带界面的插件检查当前页面更新链路，
再请用户确认实际效果。没有用户确认、只收到渲染回执或服务端 curl 成功，都不能写成页面已经可用。

README 和最终答复中的普通用户维护命令使用 `/extension`，终端 CLI 只用于智能体执行。已安装时最终提供：

```text
/extension query <package_id>
/extension reload <package_id>
/extension uninstall <package_id>
```
