# 最小系统插件骨架

`assets/package_example/greeting_package/` 只用于查看一个可加载单域包的最小结构：

| 文件 | 用途 |
| --- | --- |
| `manifest.json` | 包身份、domain、入口和一个 UI contribution |
| `greeting/extension.py` | `create_extension()`、Registrar、Handler 和真实 Ops 调用 |
| `greeting/__init__.py` | 包目录；保持无副作用 |
| `README.md` | 安装、验证和维护说明的最小写法 |

不要把问候语、事件、槽位或 Handler 复制成其他插件的实现。开发前仍要按主流程确认用户需要的事件、Ops、UI、依赖和验收动作。

使用骨架时：

1. 重写 package ID、版本、显示信息、模块名和业务行为。
2. 只声明目标版本真实支持的事件、槽位、组件和依赖。
3. 插件内拆分模块时使用相对导入；不要把骨架目录名当作全局包名。
4. 在插件自己的 `tests/` 中编写与真实业务直接相关的测试，不复制一整套通用生命周期用例。
5. 通过 `finalize_package.py` 从最终 ZIP 真实加载并验证；源码目录直接 import 不能代替安装加载。

打包、管理器、WebUI 和组合包脚本本身由仓库单元测试维护，不需要复制进每一个生成的系统插件。
