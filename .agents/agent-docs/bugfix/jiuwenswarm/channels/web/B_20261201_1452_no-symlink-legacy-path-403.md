---
id: B_20261201_1452_no-symlink-legacy-path-403
title: Windows 无软链权限时 Web 文件 API 老布局路径全 403
type: B
author: CharlesWang2030
author_email: 93426525@qq.com
modules:
  - jiuwenswarm/channels/web
  - jiuwenswarm/common
files:
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/common/paths.py
  - tests/unit_tests/channels/web/test_app_web_legacy_agent_paths.py
  - tests/unit_tests/common/test_compat_link_junction.py
designs: []
design_note: 修复既有 profile 迁移兼容链与 Web 文件 API 路径契约，不新增接口、配置或存储格式，无独立设计。
---

# Windows 无软链权限时 Web 文件 API 老布局路径全 403

## 现象与影响

[Issue #7394](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7394) 报告 Windows 普通用户升级后，会话文件、工作区、Agent 数据、
日志四个面板全部加载失败；[PR #11230](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/11230) 为修复分支。

触发条件为 Windows 默认配置：普通用户令牌 + 未开启开发者模式。此时进程没有
`SeCreateSymbolicLinkPrivilege`；`fba1df034` 引入的 profile 迁移把业务数据从 `<数据根>/agent` 搬到
`<数据根>/profile/agent`，在老位置创建兼容软链失败，`<数据根>/agent` 直接不存在。当前版本 Web 前端仍按老路径
`agent/...` 请求文件 API，路径解析与白名单都只覆盖 `profile/`，于是：

| 前端请求 | 修复前结果 |
|---|---|
| `GET /file-api/list-files?dir=agent/sessions/<sid>` | `403 forbidden_dir` |
| `GET /file-api/list-files?dir=agent/workspace/todo/<sid>` | `403 forbidden_dir` |
| `GET /file-api/list-files?dir=agent/workspace` | `403 forbidden_dir` |
| `GET /file-api/file-content?path=agent/workspace/agent-data.json` | `403 forbidden_path` |
| `GET /file-api/file-content?path=agent/.logs/ws-dev.log` | `403 forbidden_path` |

受影响面恰好是会话文件、工作区、Agent 与日志四个排障入口，用户无法自查；旧实现只在 debug 日志留一行建链失败，
界面没有任何提示。补充触发路径：`<数据根>/agent` 已是真实目录（新旧版本并存、迁移中断残留或老版本进程重建）时，
"真实路径绝不覆盖"分支同样不建链，即使有建链权限也会 403。

## 关联设计与当前契约

本次是对既有 profile 布局、迁移兼容链和 Web 文件 API 白名单的修复，没有独立设计；依据的当前契约为：

- 个人版数据根收敛 `<数据根>/profile/`，老位置（`workspace`、`agent`、`application_plugins`、`.agent_teams`、
  `.agent_history`、散落 sqlite/json 状态项等）保留兼容链，服务回滚后的老版本；
- Windows 迁移前置语义（develop `f277fbb10`）：搬动数据前释放数据根占用进程并预检符号链接权限，
  缺失时尝试一次 UAC 授权，授权失败即抛 `WorkspaceMigrationError` 中止启动，不允许带病迁移；
- Web 文件 API 只允许访问 `workspace_root`、`agent_teams_root`、日志根以及注册过的项目目录，
  日志根按启动期快照与候选落点共同放行；
- `JIUWENSWARM_DATA_LAYOUT=legacy`（develop `b1670d495`）表示不迁移、不建兼容链，数据保持数据根平铺布局，
  老路径就是最终路径。

## 根因与修复决策

### 1. 兼容链：失败可见、junction 回退与迁移前置约束

根因是 `_ensure_compat_symlink` 只尝试 `symlink_to`，Windows 无权限时仅写 debug 日志并返回；
迁移已经把真实 `agent/` 树搬走，老路径随之消失。

修复（`jiuwenswarm/common/paths.py`）：

- `_is_compat_link_info` / `_is_migration_link` / `is_compat_link` 统一识别 POSIX 软链与 Windows junction
  （`IO_REPARSE_TAG_MOUNT_POINT`）。迁移内部只吞 `FileNotFoundError`，其余 `OSError` 中止迁移；
  Web 侧 `is_compat_link` 对任意 `OSError` 按"不是链"保守处理。
- `_link_matches` 先比较 `resolve()`，再比较 `samefile()`，兼容 8.3 短名、subst 盘符与 UNC 大小写差异，
  避免每次启动误判链失效后重建。
- `_create_windows_junction` 使用 `cmd /d /c mklink /J` 创建目录联接，不需要符号链接特权。
  命令在 `link.parent` 下执行，命令行只出现链接名与相对目标；相对目标按 `link.parent.resolve()` 与目标
  `resolve()` 计算，避免 8.3 短名或链拼写混用得到越界路径，也避免数据根中的 `&`、`^`、空格进入命令行。
- `_create_compat_link` 按目标实际类型创建：目录目标先试 symlink，失败回退 junction；文件目标（sqlite/json）
  不能用 junction，symlink 失败即失败。失败用 `_warn_compat_link_once` 告警一次，并返回 False。
- `_ensure_compat_symlink` 对建链、临时名清理、旧链替换、换入失败均抛 `WorkspaceMigrationError`，
  与 develop `f277fbb10` 的"迁移失败即中止启动"语义合并；老位置是真实目录/文件时不覆盖，仅告警一次。
  已存在的 junction 视为兼容链做幂等校正，不再按真实目录跳过。

需要明确的边界：develop `f277fbb10` 的迁移前置检查 `_win32_ensure_symlink_capability` 在搬数据前执行。
无符号链接权限时，它会先请求 UAC 授权，失败即中止；junction 回退不能绕过该前置检查，只在预检通过后建链失败、
或未触发预检的建链路径上生效。文件型兼容链仍要求符号链接权限。

### 2. Web 文件 API：服务端老布局路径改写

即使兼容链建不出来，当前版本 Web 也不应依赖它。修复在 `jiuwenswarm/common/paths.py` 增加
`LEGACY_PATH_REWRITES` 表，`jiuwenswarm/channels/web/app_web.py` 的 `_match_legacy_prefix` /
`_canonicalize_legacy_path` 在服务端把老布局前缀映射到迁移后的新布局：

- `workspace`、`agent`、`application_plugins`、`.agent_teams`、`.agent_history` 等映射到 `profile/...`；
- `logs/logs` 映射到 `logs/core`；
- `agent/.logs` 必须排在 `agent` 之前，映射到实际日志桶；改写落点优先使用启动期固化的 `logs_root`
  （与文件 API 白名单同源），快照目录被日志吸收迁移搬空时回退请求期 `_effective_logs_dir()`；
  `_log_allowed_roots` 同时放行启动期快照与两个候选落点，覆盖"Web 先于 agent 主进程迁移启动"的时序窗口；
- 绝对路径（`C:\...`、UNC、`/...`）、含 `..` 的路径原样返回，由调用方按原路径解析，不改变越界语义；
- 老布局根在数据根上仍是真实目录/文件时，`_legacy_root_exists` 保持原路径不改写，避免读错树。

`_resolve_project_path` 的顺序是：拒绝 NUL → legacy 布局短路 → 规范化改写 → 真实老根保护 → `resolve()`。
服务端改写只影响当前版本 Web，兼容链继续只服务回滚后的老版本。

### 3. `JIUWENSWARM_DATA_LAYOUT=legacy`：跳过改写

legacy 开关下没有 profile 迁移，数据保持数据根平铺，`workspace_root` 就是 `<root>/agent`。
若继续走改写表，`agent/...` 会被映射到 `<root>/profile/agent/...`；在 `<root>/agent` 尚未创建的启动窗口内，
改写落点跳出 legacy 模式的白名单，文件 API 会从 develop 原行为的 404 变成 403。
修复在 `_resolve_project_path` 开头按 `_legacy_data_layout_enabled()` 短路，直接按数据根解析原路径。

### 备选与拒绝原因

- 只依赖 UAC 授权/开发者模式：Windows 默认配置即失败，不能覆盖目标用户。
- 把 Web 根与前端请求全部改成 `profile/...`：跨端改动大，老版本、老客户端与外部脚本仍按老路径读写。
- 只在 `_resolve_project_path` 改写、不修兼容链：回滚老版本仍读写不到新数据，数据分叉。
- 建链失败继续静默：回滚数据零丢失无法保证，develop 已改为中止启动。
- 覆盖老位置的真实目录：会遮蔽真实数据，保留"真实路径绝不覆盖"。

## 回归证据与适用范围

候选环境为 Windows 11、Python 3.12，仓库 `.venv`；代码验证基于合并 develop `2a1299a1d` 的提交 `057279f4c`，
后续合并 `9d80dc50e` 未触及 `paths.py` / `app_web.py`。
端到端脚本（归档 `repro_jw87_nosymlink_web_file_api_403.py`，未提交）使用真实迁移函数与真实
`app_web._SpaStaticHandler`；A 组允许建链，B 组 monkeypatch `Path.symlink_to` 抛
`PermissionError(1314)` 模拟无特权。修复前后关键结果：

| 验证 | 结果 |
|---|---|
| 修复前端到端，A 组（可建链） | `<root>/agent` 为软链，5 条请求全 200 |
| 修复前端到端，B 组（禁止建链） | `<root>/agent` 不存在，5 条请求全 403 |
| 分支修复版端到端，B 组（2026-11-28，合并 develop 前置预检前） | junction + 服务端改写后 5 条请求全 200 |
| `tests/unit_tests/common/test_compat_link_junction.py` | 9 passed（含 junction 回退、幂等、错链替换、特殊字符数据根、相对目标解析拼写、失败告警并抛异常） |
| `tests/unit_tests/channels/web/test_app_web_legacy_agent_paths.py` | 26 passed（含无兼容链文件 API 200、`..` 不越界、真实老目录不改写、日志迁移时序、legacy 布局跳过改写） |
| Web 定向回归 5 个文件 | 102 passed |
| common 相邻回归 5 个文件 | 115 passed、1 failed（`test_global_copy_corruption_is_rejected_against_original_digest`，GBK 解码环境问题，与本次改动无关） |

合并 develop `2a1299a1d` 后，无特权 B 组会在迁移前置预检阶段被 UAC 授权流程拦截；上表"分支修复版 B 组 200"
代表合并前行为，不能视为当前合并基线上的无特权端到端结果。junction 与 Web 改写的定向用例在合并后均通过。

未验证范围：Linux/macOS 的真实 junction 路径不适用（Windows-only 用例跳过）；企业版部署、真实桌面升级与
远端 CI 结果需按各自环境确认。重验条件：Windows 权限模型、`mklink /J` 行为、迁移前置预检或日志根布局变化后，
重新执行上述端到端脚本与定向用例。

## 防错模式与资料同步

- 用户可见的文件 API 不得依赖兼容链创建成功；路径兼容应在服务端统一收口，兼容链只承担回滚兼容。
- 路径解析规则必须同时约束白名单根与改写落点，并以启动期快照为准；请求期重算会制造时序分叉。
- Windows 兼容链的创建、识别、删除必须区分 symlink 与 junction；相对目标计算两端都使用解析后拼写。
- 建链失败不能静默；失败可见性与迁移失败即中止的契约保持一致。
- 本次已同步 `paths.py` / `app_web.py` 的 docstring 与上述回归测试，未新增模块 AGENTS 或 spec 契约。

## 遗留与后续

- develop `f277fbb10` 的前置预检仍以符号链接权限为准。若产品要求 Windows 普通用户在不开启开发者模式、
  不进行 UAC 授权时也能完成迁移，需要让预检识别 junction：缺失链仅涉及目录目标时允许 junction，
  文件目标仍要求符号链接权限并保持 fail-fast。该决策影响上游迁移零丢失语义，未在本次修复中改变。
- `agent/.logs` 的启动期快照与请求期落点分叉仍有极小窗口；当前由 `_log_allowed_roots` 双候选与快照失效回退覆盖，
  若后续日志桶布局调整需同步复核。
- 无独立设计；历史复核与复现输出保存在本地归档，不随代码提交。
