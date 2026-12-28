# 查阅宿主接口

从要实现的功能出发，优先复用目标版本已核实的结论。继续开发时先看实现清单，按需补查缺少或已变化的部分。已有方案满足需求时，无需继续比较其他实现。

## 确认宿主版本

以运行插件的 Swarm 服务为准。已连接目标实例时，优先使用 `config.get` 返回的 `app_version`。也可查看个人版更新面板的“当前版本”或企业版的“设置 → 通用”。已有可靠版本信息时无需重复查询。

| 运行方式 | 如何核对 |
| --- | --- |
| 源码 | 在实际启动目录和 Python 环境中调用 `jiuwenswarm.common.version.get_runtime_version()`。用 `git rev-parse HEAD` 定位提交，涉及的本地改动也要查看 |
| Wheel | 在对应虚拟环境运行 `jiuwenswarm --version`。安装包名为 `workswarm`，保留版本中的构建后缀 |
| Windows EXE、macOS DMG 安装的桌面版 | 使用实例返回的版本。终端提供 `JIUWENSWARM_EXECUTABLE` 时，也可用它运行下方脚本，读取随应用发布的后端版本 |
| HarmonyOS | 宿主进程的 `JIUWENSWARM_RUNTIME_PLATFORM=harmony` 可用于识别运行环境。沙箱内无法读取服务版本时，请用户提供 Swarm 的版本信息。不要用设备系统版本代替 |

源码环境可用宿主 Python 执行以下代码。桌面版将代码保存为临时 `.py` 文件，PowerShell 用 `& $env:JIUWENSWARM_EXECUTABLE "<脚本路径>"`，Bash 用 `"$JIUWENSWARM_EXECUTABLE" "<脚本路径>"`。

```python
from jiuwenswarm.common.version import get_runtime_version

print(get_runtime_version())
```

## 选择源码版本

优先读取目标实例使用的源码、已安装模块或相同提交的缓存。可用 `python -c "import jiuwenswarm; print(jiuwenswarm.__file__)"` 定位当前环境。需要下载时，先找与发行版对应的提交或标签，再从该版本 Swarm 的 `pyproject.toml`、`uv.lock` 确定 Core 和 Gateway 的提交。

找不到匹配版本时，可参考下表链接中的 `develop` 分支。记录参考提交，标明尚未在目标版本确认的接口。只在新分支中找到的能力，不能直接认定当前实例支持。

| 需要核对的内容 | 源码入口 |
| --- | --- |
| 包声明、加载和事件链 | [agent-core](https://gitcode.com/openJiuwen/agent-core/tree/develop) 的 `openjiuwen/core/extension/manifest.py`、`bundle.py`、`runtime.py`、`versions.py` 和 `openjiuwen/core/events/` |
| 会话、工具与插件管理 | [jiuwenswarm](https://gitcode.com/openJiuwen/jiuwenswarm/tree/develop) 的 `jiuwenswarm/extensions_v2/`。`event_types/` 定义输入输出和匹配字段，`handler_ops/` 提供可调用接口，`management/containers.py` 处理独立包和组合包 |
| 请求、连接与应用外观 | [agent-gateway](https://gitcode.com/openJiuwen/agent-gateway/tree/develop) 的 `agent_gateway/extensions_v2/` 下的 `event_types/`、`models.py` 和 `handler_ops/` |
| 团队与任务 | Core 的 `openjiuwen/agent_teams/extensions/` 和 `openjiuwen/extensions/ops_build_handlers/` |
| 斜杠命令 | 个人版 Web 单 Agent 的插件候选来自 `extensions.v2.query` 的 `commands_only` 查询，查 `jiuwenswarm/extensions_v2/assembly.py` 和 `management/catalog.py`。候选和提交查前端 `src/components/ChatPanel/InputArea.tsx`，文本执行查 `jiuwenswarm/server/runtime/commands/adapter_commands.py` |
| 页面运行环境、槽位和组件 | [界面开发](frontend-development.md)中列出的前端目录和包校验入口 |

## 核对实际可用的接口

上表提供源码入口。根据当前功能选择要看的代码，按需核对以下问题。

- **事件何时触发。** 核对宿主实际发送事件的条件、输入和作用范围。
- **插件能调用什么。** 以目标宿主实际注册和启用的公开接口为准。可从 `ops.build` 的注册代码核对可用方法、参数限制和默认行为。
- **返回值表示什么。** 核对数据来源、范围、粒度和更新时间。区分有效值（包括零）、暂无数据和调用失败。缺少所需明细时，说明可获取的范围，不用估算结果冒充实测值。

## 按需获取目录

在独立缓存中只检出需要的目录。以下命令适用于分支或标签。已锁定提交时按提交取源码。

```text
git clone --filter=blob:none --depth 1 --no-checkout --single-branch --branch "<分支或标签>" "<URL>" "<缓存>"
git -C "<缓存>" sparse-checkout set --cone "<目录>"
git -C "<缓存>" checkout --detach HEAD
```

缓存缺目录时，用 `git -C "<缓存>" ls-tree -r --name-only HEAD -- "<父目录>"` 确认路径，再用 `sparse-checkout add` 一次补齐。不要改变用户仓库的分支或稀疏设置。

下载失败时，改查同版本的单个文件、镜像或已安装模块。仍缺少影响实现的依据时，说明缺少哪个接口及其影响，请用户提供对应源码或地址。
