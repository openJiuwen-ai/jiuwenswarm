---
id: B_20261203_2245_memory-plugin-root-data-dir
title: 自定义记忆插件目录忽略 JIUWENSWARM_DATA_DIR / JIUWENSWARM_HOME
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules: [jiuwenswarm/agents/harness/common/memory]
files: [jiuwenswarm/agents/harness/common/memory/plugin_discovery.py, jiuwenswarm/agents/harness/common/memory/external_memory_builder.py, docs/zh/记忆.md, docs/en/Memory.md, tests/unit_tests/agentserver/memory/test_plugin_discovery.py]
designs: []
design_note: 无独立设计文档；沿用 d906500cd 记录的自定义记忆插件装载契约，仅把发现目录改为经数据根取值函数解析。
---

# 自定义记忆插件目录忽略 JIUWENSWARM_DATA_DIR / JIUWENSWARM_HOME

## 现象与根因

设置 `JIUWENSWARM_DATA_DIR`（多实例、ADX 部署）或 `JIUWENSWARM_HOME` 后，`memory.external.provider: <name>` 仍只在当前系统用户的 `~/.jiuwenswarm/plugins/memory/<name>/` 下查找插件。插件装在实例数据根下时只记一条 `entry not found` warning，外部记忆被静默关闭；同机多实例还会加载同一份家目录插件，破坏实例隔离。

根因是 `plugin_discovery.py` 在 import 时把发现目录固定为 `Path.home() / ".jiuwenswarm" / "plugins" / "memory"`，没有经过数据根取值函数 `get_user_workspace_dir()`（`JIUWENSWARM_DATA_DIR` → `<JIUWENSWARM_HOME 或 ~>/.jiuwenswarm`）。生产调用方 `_load_plugin_provider` 不传 `plugin_root`，因此总是落到这个写死的路径。

## 修复

- 新增 `get_plugin_root()`，每次调用时返回 `get_user_workspace_dir() / "plugins" / "memory"`；`load_memory_plugin` 在未传 `plugin_root` 时使用它。
- 插件是本机安装的代码，属于系统数据，留在数据根原位，不放进 `profile/`。未设置环境变量时路径仍是 `~/.jiuwenswarm/plugins/memory/`，已安装的插件不受影响。
- 原模块常量 `PLUGIN_ROOT` 改为模块级 `__getattr__` 按需解析的兼容属性，外部读取方得到当前数据根下的目录。该属性只读兼容：给模块赋值 `PLUGIN_ROOT` 不再能重定向插件目录（仓库内无此用法），需要改目录时传 `plugin_root` 或设置数据根。
- 同步更新模块 docstring、`external_memory_builder.py` 头注释，以及中英文记忆文档中的插件装载契约。

## 回归证据

- `test_plugin_discovery.py` 新增：`JIUWENSWARM_DATA_DIR` 与 `JIUWENSWARM_HOME` 下按数据根发现插件；无环境变量时插件根等于 `Path.home()/.jiuwenswarm/plugins/memory`；设置数据根后不回落加载家目录下其它实例的插件；未知模块属性仍抛 `AttributeError`。原 `plugin_root` 覆盖用例改为通过数据根注入默认根。
- 修复前（yuan/develop 的 `plugin_discovery.py`）上述用例 5 项失败，修复后 12 项全部通过；`tests/unit_tests/agentserver/memory/` 共 367 项通过、5 项跳过。
- 问题 spike `C06_memory_plugin_root_ignores_data_dir.py` 三种场景（数据根、JIUWENSWARM_HOME、默认家目录）均返回 `demo-provider`，退出码 0。
