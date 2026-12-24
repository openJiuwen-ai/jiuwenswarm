# Windows shell 子进程缺少统一 UTF-8 编码环境

| 项 | 值 |
|---|---|
| 日期 | 2026-12-24 |
| 严重程度 | 中：中文 locale（cp936）Windows 宿主上，agent 命令执行通道（mcp_exec_command 同步/后台）中文回显乱码；Linux/macOS 不受影响 |
| 范围 | `agents/harness/common/tools/command_tools.py` 的 `_build_subprocess_env`（sync/background 共用环境收口，inject_utf8/shell_name 注入契约）与 flash `flash_bash_tool.py` 的注入边界（代码未改，测试钉住） |
| 关联 spec | 无（shell 工具 spawn 环境属未归档域；bugfix 不引入新 spec，注入契约随本记录留存） |
| 上游 issue | GitCode #8758（配对 GitHub #16588） |
| 归档编号说明 | 原编 B_36；dev-stable tip（17f5ed8）已合入 B_36_file-delivery-reminder.md，按检视意见改编为 B_37（检视当日目录空号） |

## 现象与影响

中文 Windows 宿主上执行含中文的 shell 命令时，子进程回显/落盘出现乱码。因果链：

1. `_build_subprocess_env` 只做 os.environ 拷贝 + Track B 过滤 + Windows PATH 前置，
   子进程编码环境完全继承父进程；父进程经 gateway/agentserver 独立进程启动时
   os.environ 通常不含 `PYTHONUTF8`/`PYTHONIOENCODING`（桌面 exe 入口
   `scripts/jiuwenswarm_exe_entry.py` 会设置，但仅覆盖冻结入口）。
2. Windows bash/sh 路径按 UTF-8 严格解码子进程输出（`_resolve_encoding` + `text=True,
   encoding="utf-8", errors="replace"`）；未开 UTF-8 模式的 Python 子进程在管道下按
   locale（cp936）编码 stdout → GBK 字节经 UTF-8 严格解码成 U+FFFD。
3. cmd/powershell 路径已有字节捕获 + `_decode_child_output` 多编码探测兜底，bash 路径
   无等价兜底；`_run_command_background` 连 `encoding` 参数都没有，子进程 locale 行为
   完全失控（后台起的服务写日志/读配置按 GBK）。

代码库内已散落多处点状 UTF-8 补丁（exe 入口 / harmony 入口 / CLI 入口 /
`memory_cli.py` / deepresearch `_build_deepresearch_child_env` / ACP `app_acp.py`），
恰好证明缺基座级统一策略。

## 根因与修复决策

根因：两条 spawn 路径共用的唯一环境收口 `_build_subprocess_env` 未提供任何编码默认值，
编码保障取决于"从哪个入口启动主进程"而非工具层契约；且注入若不与父侧解码假设绑定，
会沿共享构造器泄漏到解码假设相反的路径（初版实现即踩中，见备选一节）。

修复决策（检视收敛后的最终形态）：注入默认关闭，由 command_tools 两条 spawn 路径
显式开启，并按父侧解码假设绑定：

- `_build_subprocess_env(extra_env, *, inject_utf8=False, shell_name=None)`：注入仅当
  `inject_utf8=True` 且（`shell_name` 落在 bash/sh，或 `shell_name=None`）。
- `_run_command_sync` 传 `inject_utf8=True, shell_name=<plan shell>`：仅 bash/sh 注入
  ——父侧按 UTF-8 严格解码，需要子进程同为 UTF-8。cmd/powershell 不注入：父侧走字节
  捕获 + `_decode_child_output` 单编码探测，注入会制造 cp936(内建/原生程序) 与
  UTF-8(python 子进程) 混合流，Python 段被 GB18030 静默误解，而纯 cp936 流原本即可
  正确解码（检视 Medium 指出的初版缺陷）。
- `_run_command_background` 传 `inject_utf8=True`（不带 shell_name）：stdout/stderr
  走 DEVNULL，无父侧解码假设，全部 shell 注入（后台子进程落盘/日志统一 UTF-8）。
- FlashBashTool `_hardened_inputs` 保持默认调用（不注入）：SDK bash 工具路径父侧按
  `locale.getpreferredencoding` (cp936) 解码（`LANG=C.<系统编码>` 同向），单方面注入
  会让 UTF-8 子进程输出被 cp936 静默误解（「项目周报」→「椤圭洰鍛ㄦ姤」且不触发
  UTF-8 回退）——初版经共享构造器泄漏到该路径（检视 Must Fix），现以默认关闭修复，
  注入边界由 `test_flash_bash_tool_hardened_inputs.py` 钉住。
- **显式值优先**：`setdefault` 不覆盖用户/父进程显式设置（含显式 `PYTHONUTF8=0`）；
  `extra_env`（skill 凭证注入等调用方出口）在其后 merge，优先级最高。
- **仅 Windows**：POSIX 父侧按 `locale.getpreferredencoding` 解码，与子进程 locale
  管道契约自洽；强注 UTF-8 会在 legacy locale 宿主（如 OHOS 沙箱）上把自洽管道错位成
  乱码，故不注入。
- 分支判定 `os.name == "nt"` → `_host_is_windows()`：运行时等价，走既有测试接缝。

考虑过并拒绝的备选：

- 全 shell 无条件注入（初版实现，本分支首提 c4f0749 的形态）：cmd/powershell 混合
  编码流与 FlashBashTool→SDK cp936 解码链路双重回归，检视后废弃。
- 在 SDK BashTool 路径注入：必须先与 agent-core 的
  `ShellOperation._detect_shell_encoding`/`LANG` 与解码顺序配对修改，不能只在本仓注入。
- `jiuwenbox_runner.py` 白名单补 `PYTHONUTF8`（当前白名单含 `PYTHONIOENCODING` 却漏
  `PYTHONUTF8`，box-server 链路自洽性缺口属实）：涉及 box-server 服务进程自身文件 IO
  默认编码变化，需独立验证沙箱 fs 链路后另行落地，本修复不并入。

## 回归证据与适用范围

- 环境与入口：Windows 11 宿主，`.venv\Scripts\python.exe`（Python 3.11），pytest
  `-o addopts="--asyncio-mode=auto"`，`JIUWENSWARM_DATA_DIR` 重定位至工作区临时目录。
- 第一轮（初版：共享构造器无条件注入）：`TestBuildSubprocessEnvUtf8Defaults`
  5 用例先红（3 failed / 2 passed，失败项为注入缺失与 background 缺注入），
  后绿 82 passed / 2 skipped。
- 第二轮（检视收敛：inject_utf8/shell_name 显式参数 + FlashBashTool 默认关闭）：
  - 先红：按新契约更新的注入用例（新参数未实现，4 例 TypeError）与新约束用例
    （默认不注入、cmd/powershell 同步不注入 ×2）合计 7 failed / 1 passed；
  - 后绿：`test_command_tools_posix_windows.py` +
    `test_flash_bash_tool_hardened_inputs.py` 合跑 88 passed / 2 skipped；
  - 连带回归：8 个相关测试文件合跑 244 passed / 4 skipped / 3 failed；3 个失败
    （`test_kill_asyncio_shell_process`、`test_kill_shell_processes_for_session_tree`、
    `test_prepend_is_noop_without_tool_dirs`）与第一轮相同，经 git stash 对照为本机
    环境预存红（真实 `sleep`/`bash` spawn 依赖与模块级缓存顺序），与本修复无关。
- 端到端人工回归（2026-12-24 relayclaw/officeclaw，flash profile）：运行的是
  **第一轮实现**（共享构造器无条件注入，经 FlashBashTool 泄漏到 bash 工具路径）。
  三条观察：① cmd 通道回显 `PYTHONUTF8=1 | PYTHONIOENCODING=utf-8 | 中文回显`
  （注入可达子进程的直接证据——无注入的旧代码不可能产生这两个值）；② PowerShell
  通道 `python -c print('中文参数验证：项目文档/数据表路径')` 输出完整无乱码；
  ③ background `open('bg_probe.txt','w')` 无显式 encoding 落盘字节为
  `b'\xe5\x90\x8e...'`（"后台中文写入" 的 UTF-8）。结论：注入机制端到端可达且可被
  子进程消费；但该路径在最终实现中已按检视意见收敛为不注入（恢复 flash bash 工具
  原本正确的 cp936 自洽管道）。**待重验**：最终实现下 mcp_exec_command 路径的端到端
  注入（flash profile 不直接暴露 mcp_exec_command，需 deep profile 会话或等价入口）。
- 环境噪声（与本修复无关）：该宿主 Git Bash/sh 偶发 `NtCreateDirectoryObject
  msys-2.0S5-...: 0xC0000022` spawn 失败，重试或换 shell 通道后成功，属 MSYS 共享
  内存/token 完整性类环境问题，待单独排查。
- 未验证范围：dev-stable 基线双向对照未跑（①的注入值本身已是单向决定性证据）；
  POSIX 宿主实测（单测以 `_host_is_windows` 模拟覆盖，逻辑上不注入）。

## 防错模式与资料同步

模式：**编码环境注入必须与父侧解码假设绑定，共享 env 构造器默认不得携带编码
默认值**——`_build_subprocess_env` 被 command_tools 与 FlashBashTool 两类解码假设
相反的路径共用，无条件注入必然让一侧乱码（初版踩中）。后续新增 shell spawn 路径
一律复用 `_build_subprocess_env` 并显式声明注入意图；新增共享构造器消费方时先核对
其父侧解码假设。POSIX/Windows 编码策略分野（locale 自洽 vs 强制 UTF-8）随本记录
留存，不加新 spec。

## 遗留与后续

- SDK BashTool 路径的编码策略（`LANG=C.<系统编码>` + cp936 解码）与本仓
  mcp_exec_command bash 路径（UTF-8 严格解码 + 注入）是两套各自自洽但互相矛盾的
  策略，是关联 issue #7658"双面乱码"的机制根源；统一需在 openjiuwen SDK 仓与本仓
  配对修改解码与注入，任一侧单独改都会把自洽管道错位。
- 最终实现下 mcp_exec_command（sync bash/sh 注入、background 全 shell 注入）的
  端到端人工回归待补：flash profile 不直接暴露 mcp_exec_command，需经 deep profile
  会话或等价入口验证。
- `jiuwenswarm/server/sandbox/jiuwenbox_runner.py` 环境白名单缺 `PYTHONUTF8`
  （box-server 及其沙箱 runner 链路继承不到父进程 UTF-8 设置），需先验证 box-server
  文件 IO 默认编码变化的影响面后另行修复。
- 沙箱内 bash 命令（BashTool → box-server → win_exec runner）的端到端编码行为依赖
  上述两项，本次未覆盖。
