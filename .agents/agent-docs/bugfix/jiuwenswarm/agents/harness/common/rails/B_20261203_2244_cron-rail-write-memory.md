---
id: B_20261203_2244_cron-rail-write-memory
title: 定时任务沙箱会话不再误拦截 write_memory 与 write_file
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/rails
files:
  - jiuwenswarm/agents/harness/common/rails/cron_storage_rail.py
  - tests/unit_tests/agentserver/test_cron_storage_rail.py
designs: []
design_note: 纠正 CronStorageRail 的工具名匹配，不改变 Gateway 定时任务存储保护的既有约定。
---

# 定时任务沙箱会话不再误拦截 write_memory 与 write_file

## 现象

定时任务执行会话不在 LOCAL 模式时（SANDBOX，或没有 SysOperation card），模型调用 `write_memory` 一律被拦截，返回
`Cron execution sessions require a protected sandbox for this tool.`。即使 jiuwenbox 已经把 Gateway cron 目录只读挂载，也同样被拦。
同族的 `edit_memory`、`read_memory` 不受影响。

同一原因下，会话 SysOperation 的内建工具 `write_file` 在受保护沙箱（jiuwenbox 已把 cron 目录只读挂载）中也被拦截；同为 SysOperation 工具的 `edit_file`、`bash` 在该条件下放行。

## 根因

`cron_storage_rail.py` 的 `_matches_tool` 采用前缀匹配：名称等于某个工具名，或以“工具名 + `_`”开头，就算命中。
`_EXTERNAL_TOOLS` 中包含通用短名 `write`，于是 `write_memory` 和 `write_file` 都被归为客户端外部写。外部写只在 LOCAL 模式下放行，所以两者都被拒；`write_file` 虽然列在 `_SYSOP_TOOLS` 中，但外部写判定先生效，这一项实际失效。
`write_file` 是会话 SysOperation 的文件工具：ACP 会话启用客户端文件能力时，它会被移除并换成客户端的 `write_text_file`（`interface_deep.py` 的 `_ACP_LOCAL_FILE_TOOLS`），所以留在智能体上的 `write_file` 始终经 SysOperation 执行，与 `edit_file` 同类。
`write_memory` 是智能体自己的记忆工具：实际注册的是 SDK 的 `WriteMemoryTool`（`harness/rails/memory/memory_rail.py` 注册），经 SDK `validate_memory_path` 限定为 memory 目录下的单个文件名（拒绝 `..` 与绝对路径），并通过会话 SysOperation 的 `fs().write_file` 写入，与 `edit_memory` 同类，并不是客户端文件写。

## 修复

- 先判定 SysOperation 工具：名称命中 `_SYSOP_TOOLS` 的不再归为外部写。`write_file` 因此和 `edit_file` 一样，只在受保护沙箱或 LOCAL 下放行；沙箱未受保护或没有 card 时仍被拦截。
- 新增 `_MEMORY_TOOLS = {"write_memory"}`。判定外部工具时，再排除这个精确名称。
- 其余分类不变：
  - `write`、`write_text_file`、`search_replace`、`apply_patch`、`create_terminal` 等外部写工具，以及 `write_memory_extra` 这类其他 `write_*` 前缀变体，仍按原规则拦截。
  - 只豁免精确名 `write_memory`，不改为对 `write` 精确匹配。这样不会顺带放开其他 `write_*` 名称；唯一变化是 `write_file` 及其 `write_file_*` 变体回到 `_SYSOP_TOOLS` 原本声明的 SysOperation 分类。
- 只是调整已有字符串判断的先后，并多做一次 frozenset 查找。不改提示词，不加锁，不做 I/O。

## 验证

- `tests/unit_tests/agentserver/test_cron_storage_rail.py`：
  - 补充 SANDBOX 下的参数行：受保护的沙箱、未保护的策略、大写名称三种情况下 `write_memory` 都放行；`edit_memory` 放行。外部写工具与 `write_memory_extra` 仍被拦截。
  - `write_file` 在受保护沙箱放行、在未保护策略下拦截；`edit_file` 在受保护沙箱放行。
  - 新增 card 为 None 时的用例：`write_memory` 放行，`write`、`write_text_file` 与 `write_file` 仍被拦截。
- 在 develop（07d8338ec 与 ab2c9dc9f，两者 rail 相同）原版 rail 上，4 个 `write_memory` 用例和受保护沙箱下的 `write_file` 用例失败，外部写对照用例通过。修复后 31 个用例全部通过。
- C03 spike 脚本修复后 exit=0。
- 只驱动了 rail 的 `before_tool_call`，没有在真实定时任务中做端到端运行。
