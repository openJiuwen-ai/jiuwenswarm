# 相对 workspace 路径落到进程 cwd，未锚定数据目录

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_07 / skill-workspace-relative-path-anchor |
| 日期 | 2026-12-31 |
| 范围 | `jiuwenswarm/server/runtime/skill/workspace_provider.py` 及 `tests/unit_tests/agentserver/test_skill_workspace_provider.py`、`test_agentserver_modes.py` |
| 关联 spec | [S_01_overview-and-boundaries.md](../specs/S_01_overview-and-boundaries.md)、[S_02_skill-manager-and-ledger.md](../specs/S_02_skill-manager-and-ledger.md) |
| 关联 issue | #9357 |

## 现象与根因

`SkillWorkspaceProvider.ensure(workspace_dir)` 收到相对路径时直接交给 `Path(...).resolve()`，按进程当前
工作目录（cwd）落地，在仓库根目录下生成 `workspace/skills/skills_state.json`，污染代码区并绕过数据目录
隔离。`tests/unit_tests/agentserver/test_agentserver_modes.py` 中把工作区打桩为字符串 `"workspace"` 的用例
也依赖了这一旧行为。

## 决策

- 绝对路径保持 `expanduser()` + `resolve()` 行为不变；
- 相对路径只接受绝对数据目录锚点：优先 `JIUWENSWARM_DATA_DIR`，为空/纯空白时回退 relay 兼容别名
  `JIUWENCLAW_DATA_DIR`（两侧均先 `strip()` 再回退）；锚点缺失、为相对路径或仅空白时抛既有
  `SkillWorkspaceUnavailable`（fail-closed，不回退进程 cwd）；
- Windows 盘符相对路径（如 `C:foo`）不是绝对路径且可能脱离锚点，显式按 `SkillWorkspaceUnavailable`
  拒绝，不纳入支持范围；
- 错误文案同时列出两个数据目录变量，避免只配置 relay 别名时排障被误导。

## 拒绝的方案

- 保留相对路径按 cwd 解析：会持续在仓库根或进程 cwd 下生成技能状态目录，安全边界依赖调用方自觉；
- 只读 `JIUWENSWARM_DATA_DIR` 单变量：与仓内 `get_user_workspace_dir()` 的双变量口径分裂，只配
  `JIUWENCLAW_DATA_DIR` 的部署会被误拒；
- 把驱动/盘符相对路径当作绝对路径：可能绕过锚点解析，fail-closed 拒绝更安全。

## 验证

`tests/unit_tests/agentserver/test_skill_workspace_provider.py`（9 passed）：

- `test_relative_path_without_data_dir_is_rejected`：无锚点时相对路径被拒且不在 cwd 建目录；
- `test_relative_path_is_anchored_on_data_dir` / `test_relative_path_is_anchored_on_relay_data_dir`：
  两个数据目录变量分别可锚定相对路径；
- `test_primary_data_dir_takes_priority_over_relay`：两变量同时存在时主变量优先；
- `test_blank_primary_data_dir_falls_back_to_relay`：主变量仅空白时回退 relay 别名；
- `test_relative_data_dir_is_rejected`：锚点为相对路径时拒绝；
- `test_drive_relative_workspace_path_is_rejected`：Windows 盘符相对路径被拒。

同时将 `test_agentserver_modes.py` 中 3 处工作区打桩改为 `tmp_path` 下的绝对路径，不再依赖旧的
cwd 解析行为。
