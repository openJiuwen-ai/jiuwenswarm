# 产物后处理后编辑工具误判“外部修改”

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_17 / artifact-postprocess-read-state-sync |
| 日期 | 2026-12-03 |
| 关联 | [任务执行 rail](../specs/S_02_task-execution-rail.md) · [Flash 文件工具](../../../flash/tools/flash_edit_tool.py) |

## 现象与根因

OfficeAce 1.10.0（`oa-flash`）横评中，模型用 `write_file` 写出 `_work/*.py` 后立刻调用 `edit_file` 或再次 `write_file`，会被工具以“文件已被外部修改”拒绝：

- `'{path}' has been modified externally since it was last read. Re-read the file before editing.`
- `File has been modified since read, either by the user or by a linter.`

失败集中在模型自己刚写的中间脚本。16 题轨迹中可复现 4 次 `edit_file` + 6 次 `write_file` 同源失败；另有 1 次 `write_file` 的 `File has not been read yet` 是前一次拒绝执行 `_FILE_READ_REGISTRY.pop()` 后的级联，不是独立并发问题。

根因是两个 OfficeAce 自有组件在同一窗口内先后改写同一文件：

1. `write_file` / `edit_file` 成功后把文件内容、`mtime_ns`、`size_bytes` 登记进 agent-core 的 `_FILE_READ_REGISTRY`；
2. `TaskExecutionRail` / `CodingArtifactPostProcessRail` / `SkillTurboArtifactRail` 在 `after_tool_call` 触发 `fire_artifact_hook`，向 `IMAGE_ARTIFACT_POST_PROCESS` 与 `ARTIFACT_POST_PROCESS` 两个事件派发产物路径；
3. 水印扩展（`relay-claw/extensions/image_watermark`）给 `.py/.txt` 等文件首行插入 `# AI生成`；jiuwenswarm 自带的 `code_source_unicode` 扩展还会把 `.py` 字符串里的 `\u` 转义展开为可读字符；
4. 文件被原地改写，`mtime/size` 变化，但工具层读登记仍是改写前的快照；
5. 下一次 `edit_file` / `write_file` 的外部修改守卫比对登记与磁盘，把内部后处理误判为用户修改并拒绝；拒绝时多会 `pop` 登记（stock write/edit 与 flash edit 均如此），导致后续调用出现“未读先改”的级联。

## 修复

- 新增 `jiuwenswarm/agents/harness/common/rails/artifact_state_sync.py`：`resync_artifact_read_state(paths)` 按 `normcase(abspath)` 对齐产物路径与 registry key，仅在登记快照的 `mtime_ns/size_bytes` 与磁盘不一致时重读并刷新 `_FILE_READ_REGISTRY`。
- `fire_artifact_hook` 用 `try/finally` 收口：两个事件触发完成、或 `registry.trigger` 抛错返回 `False` 时，都执行一次再观测。因此水印、`.py` unicode 归一化以及未来任何经该收口改写文件的扩展都被覆盖，不需要扩展逐个配合。code 档署名头在 `fire_artifact_hook` 之前由 rail 原地写入：rail 在写入**前**取 `collect_synced_paths` 快照并通过 `pre_synced` 传入，使署名头与后续 hook 改写一起落入刷新窗口。
- **只在 write/edit 类工具的产物通道刷新**（`tool_name in WRITE_TOOL_NAMES`）。这两类工具在 invoke 结束时刚刷新过登记，hook 前后的差异只可能来自后处理改写；`bash` / `send_file_to_user` 等通道可能在 artifact 检测之前就已经改了文件，刷新它们会把模型没看过的内容变成新基线、绕过“先读后写”守卫，因此保持原守卫。
- 完整覆盖（`read_ranges` 并集覆盖 `[1,total_lines]`）的本地文本文件重读内容并刷新登记；**部分读只同步 `mtime_ns/size_bytes`，`content` 置 None，保留 `read_ranges`/`total_lines`/`is_partial`**，让 `edit_file` 通过外部修改校验，同时 `write_file` 仍因覆盖不全被拒。超过 8 MiB 的完整覆盖文件同样只同步 stat，避免额外全量读；后续 `edit_file`/`write_file` 自身会按需读盘。UNC、Office 文档、`mtime_ns==0` 的沙箱/未知 stat、非 UTF-8 二进制保持原守卫。
- 未被子处理改写的文件只多一次 `os.stat`，不重读；读盘等待期间若 registry 已被更晚的登记替换则放弃本次刷新；刷新失败只记 warning，不阻断产物投递，最坏退化为修复前的误报。
- 进入 hook 前先快照“登记与磁盘仍一致”的路径（`collect_synced_paths`），只刷新这份白名单：工具被 veto/失败、或用户在 hook 前已改过文件时，不把外部内容登记为新基线；同时把残余窗口从“工具返回→resync”缩小到“快照→hook 写回”。rail 侧在 `fire_artifact_hook` 之前自行改写产物（如 code 档署名头）时，必须先取快照并通过 `pre_synced` 传入，否则该改写会被误判为外部修改。

## 验证

- 新增 `tests/unit_tests/agentserver/rails/test_artifact_state_sync.py` 17 个用例：水印后刷新、多段读覆盖（`is_partial=True` 但区间全覆盖）、部分读只同步 stat（保留 `content`/`read_ranges`）、Office/沙箱/二进制跳过、`fire_artifact_hook` 只刷新被改写路径、`bash` 通道不刷新、Flash `edit_file` 与 stock `write_file` 修复后成功、部分读后 `edit_file` 通过而 `write_file` 仍拒绝、pre-hook 已失配不刷新、以及“再观测之后发生的外部修改仍被拒绝”的安全边界负向用例。
- 相邻回归 110 个用例通过：`test_task_execution_artifact_paths.py`、`test_task_execution_baseline.py`、`test_coding_artifact_post_process_rail.py`、`test_flash_artifact_post_process.py`、`test_flash_edit_tool.py`、`test_code_source_unicode.py`、`test_code_adapter_coding_artifact_post_process_rail.py`。
- 本机运行时 `~/.jiuwenswarm/agent/workspace/.pytest_cache` 存在不可访问目录，测试通过 `JIUWENSWARM_DATA_DIR` 指向临时数据根规避；该环境问题与本次修复无关，原始 HEAD 的既有 rail 测试同样复现。

## 未纳入本次修复

- Office 文档（docx/xlsx/pdf）后处理的读登记刷新：抽取文本口径与 raw bytes 不同，第一版保持原守卫，避免写错 registry；后续如需覆盖，应单独按 `_read_office_plain_text_async` 口径设计。
- `bash` / `send_file_to_user` 等非 write/edit 通道不做刷新：这类文件可能在 artifact 检测前就被工具改写，刷新会绕过先读后写守卫。若后续确认某条通道只做后处理改写，可在该 rail 的 `after_tool_call` 起点先记录“进入 hook 前已失配”的路径集合，再对未被失配的路径刷新；当前不引入这份跨 rail 状态。
- 工具登记到 hook 完成之间仍有窗口（artifact 检测超时上限 2s + hook 处理时间），窗口内的外部用户修改会被视为后处理结果；pre-hook 快照已把该窗口缩小到“快照之后、hook 写回之前”，窗口之后的外部修改仍被原守卫拒绝。
