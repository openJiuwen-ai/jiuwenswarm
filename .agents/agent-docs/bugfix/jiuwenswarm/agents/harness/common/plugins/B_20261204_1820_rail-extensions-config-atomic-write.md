---
id: B_20261204_1820_rail-extensions-config-atomic-write
title: Rail 扩展配置单条损坏清空整表且写入非原子
type: B
author: openjiuwen_ai
author_email: openjiuwen_ai@163.com
modules: [jiuwenswarm/agents/harness/common/plugins]
files:
  - jiuwenswarm/agents/harness/common/plugins/rail_manager.py
  - tests/unit_tests/test_rail_manager_session_scope.py
designs: []
design_note: 局部修复沿用仓库既有的唯一临时文件 + os.replace 原子写约定，并把加载改为逐条容错，无独立设计。
---

# Rail 扩展配置单条损坏清空整表且写入非原子

## 现象与根因

`RailManager` 的扩展开关、导入、删除都依赖 `extensions_config.json`。该文件存在两处叠加的缺陷：

1. 加载是全有或全无。`_load_config` 在推导式里对每条记录调用 `RailExtension.from_dict`，只要有一条记录缺 `name`、不是 JSON 对象或类型异常，异常会冒泡到外层 `except`，`self._extensions` 被整体置为 `{}`。
2. 保存直接覆盖。`_save_config` 用 `open(path, "w")` 原地截断写入，既没有临时文件也没有原子替换；进程在写入中途退出会留下半截 JSON。

两者叠加后数据会被永久丢弃：配置中一条记录损坏 → 内存中扩展表为空 → 用户下一次切换/导入任意扩展触发保存 → 磁盘上原本完好的其余记录被 `{}` 覆盖。

本地在 Windows + Python 3.11 复现：写入 `{"good_ext": {...}, "bad_ext": {"class_name": "BadRail"}}` 后构造 `RailManager`，`list_extensions()` 返回空，再执行一次保存，文件内容变为 `{}`，`good_ext` 一并丢失。截断文件（模拟写入中断）同样在下次保存时被覆盖。

## 修复与决策

- 加载逐条容错：遍历配置项时单条解析失败只记录 warning 并跳过，不再影响其他记录；缺少 `name` 的记录用配置键名兜底，因为键名与记录名在既有写入路径中始终一致。
- 整份配置无法解析（JSON 语法错误、Unicode 解码失败、顶层不是对象）时，先把原文件改名为 `extensions_config.json.broken` 留存，再按空配置继续，避免后续保存静默覆盖可人工恢复的内容；读取阶段抛 `OSError`（文件被占用、ACL 拒读等）时只记录错误并按空配置继续，磁盘文件保持不动，留待下次读取。
- 保存改为同目录唯一临时文件 `.<name>.<uuid>.tmp` + `os.replace` 原子替换，最后在 `finally` 中清理临时文件，替换失败时旧文件保持完整。
- 未引入 `PermissionError` 重试：写入失败时原因子为「保留旧配置 + 向调用方报错」，不会损坏数据；重试策略留待与实例 PID 文件等既有场景统一收敛。

## 回归证据

在 Windows、Python 3.11 上运行 `tests/unit_tests/test_rail_manager_session_scope.py`：新增 3 个用例全部通过——单条损坏只跳过该条且其余记录在保存后仍在、保存中途失败后原文件逐字节不变且无 `.tmp` 残留、整份配置不可解析时原文留存到 `.broken`。

同文件另有 4 个既有用例失败，均为 `ImportError: cannot import name 'TodoWriteTool' from 'openjiuwen.harness.tools.todo'`，是本地已安装 `openjiuwen` 版本与仓库期望不一致导致的环境问题，与本次改动无关。
