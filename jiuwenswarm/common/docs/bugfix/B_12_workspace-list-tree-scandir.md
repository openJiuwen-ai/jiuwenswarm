# B_12 工作空间列目录每条目三次元数据访问

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 归档日期 | 2026-12-02 |
| 模块 | common/workspace |
| 关联 issue | GitCode #7611 |
| 影响范围 | `WorkspaceService.list_tree` 全部调用方（`workspace.tree` Web RPC / AgentServer handler） |
| 状态 | 已修复，113 验证通过 |

## 现象

客户企业环境（工作空间 NFS）反馈 `workspace/tree` 接口慢，耗时随目录条目数线性
增长；113 验证环境实测 11,799 条目目录单次列目录 865ms（warm 中位）。

## 定位证据

- 代码层（修复前行号）：`service.py` `list_tree` 每条目三次独立 stat——排序键
  `p.is_dir()`（L84-87）、循环体 `child.stat()`（L96）、循环体 `child.is_dir()`
  （L99）；pathlib 不缓存 stat 结果，三次调用即三次 `os.stat`。
- 113 实测环境：agentserver 工作区挂 NFS v4.2（172.16.1.63:/jiuwenclaw），
  379 个 `workspace_*` 租户根，最大 `agent/sessions` 目录 11,799 条目。
- 地板参照：同目录裸 `os.scandir` + `is_dir` 判别（不取 stat）仅 14ms（热）。

## 根因

NFS 上每次 stat 是一次网络往返，接口耗时 ≈ 条目数 × 3 × 元数据 RTT；
`agent/sessions/` 每会话一目录、无界累积，持续放大条目数。本地盘 stat 便宜，
问题只在网络文件系统上显性化。

## 修复决策

`list_tree` 改用 `os.scandir`：`DirEntry.is_dir()` 用 readdir 自带类型信息判别
（零额外元数据往返），`entry.stat()` 只调一次且结果缓存在 `DirEntry` 上——每条目
三次 stat 降为一次。

- 排序与输出语义零变化：目录在前/文件在后、组内 `name.lower()`、字段集
  全部保持；无法访问文件系统的条目（如成环符号链接、NFS 上句柄失效）由
  排序键容错为按文件参与排序，循环体 `stat` 失败时跳过，与原实现一致。
- 拒绝的替代方案：monkeypatch pathlib 做 stat 缓存（侵入全局行为）；
  只做前端缓存（不减少服务端访问次数）。

## 验证

- 单测：`tests/unit_tests/common/test_workspace_list_tree.py`（排序/字段/zone/
  错误路径/失效符号链接跳过）。
- 错误容忍：Linux 实证 `DirEntry.is_dir()` 对成环符号链接抛 `OSError(ELOOP)`
  （`Path.is_dir()` 吞错返回 False）；排序键经 `_scandir_is_dir` 容错后与原
  实现行为一致，`test_list_tree_skips_unstattable_entry_and_keeps_rest` 固化。
- 113 真实 NFS 数据：8 个 sessions 目录 + 2 个根级 listing 新旧输出全量相等；
  11,800 / 5,491 / 3,696 条目三目录 warm 配对中位提速 2.03× / 1.78× / 1.70×，
  冷缓存（首次触碰）理论收益上限 3×。
