# 系统插件开发与加载约束

本文只记录容易导致插件无法加载或依赖错误的结构约束。事件、Ops、UI 和业务行为必须按主流程从目标版本确认。

## 1. 最小目录

```text
package-root/
├── manifest.json
├── README.md
├── CAPABILITY_CHOICES.md
├── tests/
│   └── test_plugin.py
└── plugin/
    ├── __init__.py
    ├── extension.py
    └── helper.py
```

- ZIP 根目录直接包含 `manifest.json`，不能再多包一层目录。
- `extensions[].module` 是 ZIP 根目录下真实存在的 `.py` 相对路径，例如 `plugin/extension.py`。
- 入口不能是 `__init__.py`，路径不能绝对化、包含 `..` 或把文件路径写成点号模块名。
- 入口提供 `create_extension()`；返回对象提供同步 `register(registrar)`，异步工作放在 Handler 中。

manifest 字段、ID、版本、domain、入口和 UI 声明以目标 Core 解析器为准。`package.domain` 只能是当前宿主支持的单个域；
两个域都不可缺少时使用组合包，不把 domain 写成数组。

## 2. 包内导入

Core 会把每次加载放进新生成的临时包名，并通过 `spec_from_file_location` 执行入口。
系统插件源码目录不会以原目录名加入顶层 `sys.path`。

因此：

- 同目录模块使用相对导入，例如入口引用 `helper.py` 时写 `from .helper import ...`。
- 多级目录使用 `from ..shared import ...` 等真实相对关系。
- 不写 `from plugin.helper import ...`、`from context_monitor import ...` 这类依赖源码目录名的绝对导入。
- 不在代码或测试中修改 `sys.path`、`PYTHONPATH`，也不把开发目录安装成包来掩盖错误。
- `__init__.py` 如果存在会在加载父包时执行；保持轻量，不放启动服务、写文件或依赖开发目录的副作用。
- 第三方绝对导入必须真实存在于宿主执行环境；插件自己的 Python 模块则放入 ZIP 并使用相对导入。

测试必须从最终 ZIP 经过真实管理器加载。直接从源码目录 import 成功，不能证明安装后能够加载。

## 3. Handler 与状态

- 使用目标版本真实的 `ExtensionRegistrar.register_event_handler(...)`，通常登记 USER Handler。
- 事件必须已经由宿主登记并在真实业务中触发；普通 Python 函数名或 Ops 名称不能证明事件存在。
- 按事件契约决定是否调用 `next_handler(event)`；默认动作只能执行约定次数，返回类型必须合法。
- Ops 只在当前 Handler 调用中使用，不缓存 `ops` 或 `next_handler` 供后台任务复用。
- 状态明确到会话、用户、连接、插件或应用作用域，并处理 reload、uninstall 和会话结束时的清理。

## 4. 依赖

`requires.host` 约束宿主版本；`requires.packages` 声明其他系统插件的硬依赖，条目包含目标插件 ID 和版本约束。
宿主加载前会检查依赖是否已安装、激活且版本匹配。开发前用 `/extension query` 核对，不能只因目录存在就认为依赖可用。

只有功能无法脱离另一个系统插件时才声明硬依赖。以下内容不写入 `requires.packages`：

- pip、npm 或操作系统依赖。
- MCP、HTTP 服务或云 API。
- 只是可以增强体验、缺少时仍能正常运行的可选集成。

这些依赖按[安装与状态核对](package-installation.md#5-准备运行依赖)准备、启动、探活和清理。

## 5. UI 声明

manifest 只声明目标版本支持的 contribution、slot、scope、instance key 和 renderer。
Core manifest 校验通过不代表 UI 树合法；实现前还要按[前端开发说明](frontend-development.md)核对槽位允许的根组件、
后端树校验器、组件 props、事件和页面生命周期。

## 6. 测试和打包环境

测试、调试和打包使用启动当前 Swarm 的现有 Python 或桌面后端入口。阅读缓存不加入 `PYTHONPATH`，
也不对下载的仓库执行 `uv sync`、`pip install -e` 或创建新环境。

最终验证脚本：

```text
"<PYTHON_ENTRY>" "<SKILL_ROOT>/scripts/finalize_package.py" "<源码目录>" "<输出 ZIP>" "<测试路径>"
```

脚本校验 manifest、入口和 ZIP 布局，排除 `.git`、虚拟环境、`node_modules`、缓存和本地 `.env`，
再把临时 ZIP 路径通过 `JIUWEN_SYSTEM_PLUGIN_ZIP` 交给插件测试。测试通过后才发布同一份 ZIP。

测试失败时保留真实退出码。不要通过管道过滤 pytest 输出后只看管道命令成功，也不要修改断言来迎合错误实现。
