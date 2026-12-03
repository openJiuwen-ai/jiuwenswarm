---
id: B_20261203_0946_shell-utf8-and-code-interpreter
title: 中文 Windows 下 shell 工具双面编码缺陷与冻结环境 code 工具解释器误路由
type: B
author: gunner_beat
author_email: gunner_heart@163.com
designs: []
design_note: 局部缺陷修复：openjiuwen sys_operation 在中文 Windows 与冻结环境下的两处行为纠偏，以运行时 monkeypatch 承载，无独立设计文档。
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server
  - jiuwenswarm/server/runtime
files:
  - jiuwenswarm/common/shell_utf8_patch.py
  - jiuwenswarm/server/runtime/code_operation_patch.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/app_agentserver.py
  - scripts/jiuwenswarm_exe_entry.py
  - tests/unit_tests/common/test_shell_utf8_patch.py
  - tests/unit_tests/server/agentserver/test_code_operation_patch.py
---

# 中文 Windows 下 shell 工具双面编码缺陷与冻结环境 code 工具解释器误路由修复记录

## 现象与影响

中文 Windows（ANSI 代码页 936）部署形态下，agent 的 shell 工具与 code 工具出现两类行为缺陷：

- **shell 写侧**：agent 用 bash 执行 heredoc 写中文 markdown 交付物（如「# 项目周报」），文件在磁盘上落成 GBK 字节。下游所有按 UTF-8 读文件的消费方（read_file、前端展示、产物下载）全部乱码或解码失败。
- **shell 读侧**：agent 用 bash `cat` 一个 UTF-8 文件时，返回给模型的 stdout 是 `# 椤圭洰鍛ㄦ姤` 形态的乱码字符串，模型看到的工具结果不可用。
- **code 工具**：冻结 exe 环境下 `sys.executable` 是 GUI 主程序而非 Python 解释器，CodeOperation 的 python 执行命令 `sys.executable -u -c "<code>"` 等于调用主程序本身，结果为静默 exit 0、无任何输出，伪装成「执行成功但结果为空」，极难排查。

## 根因

上游 openjiuwen `sys_operation` 的三处默认行为在中文 Windows 与冻结环境下不成立：

1. `ShellOperation._detect_shell_encoding()` 取 `locale.getpreferredencoding()`（cp936），并在 nt 平台为 bash/sh 注入 `LANG=C.GBK`。Git Bash（Cygwin）按 `.GBK` codeset 把命令行参数（含 heredoc 内容，进程内为 UTF-8 字节）重编码为 GBK 再交给子进程，写侧由此落盘 GBK。
2. 读侧 `execute_cmd` 以 `options.get("encoding", self._detect_shell_encoding())` 固定用 cp936 解码 stdout/stderr。对 UTF-8 文件执行 `cat` 时字节流是 UTF-8，cp936 解码直接产生乱码字符串。
3. `CodeOperation._SUPPORT_LANGUAGE_CONFIG_DICT["python"]` 的 `exec_cli`/`exec_file` 使用裸 `sys.executable`，未考虑 PyInstaller 冻结形态下该值指向主程序 exe。

## 修复决策

不改上游包源码（避免 pip 升级丢失），以运行时 monkeypatch 承载，幂等挂载：

- `jiuwenswarm/common/shell_utf8_patch.py`：覆写 `ShellOperation._detect_shell_encoding`，在 per-call force flag 置位时返回 `utf-8`（flag 借 `contextvars.ContextVar` 传递，asyncio 每 task 拷贝 context，并发隔离）；包装 `execute_cmd`/`execute_cmd_stream`，对 bash/sh（`ShellType.from_str` 或 AUTO + `_looks_like_posix`）注入 `LANG=C.UTF-8` 并 `options.setdefault("encoding", "utf-8")`。上游 stock 的 `not in ("utf-8", "utf8")` 守卫因 detect 返回值改变而跳过 `C.GBK` 注入，显式 `C.UTF-8` 得以生效。cmd/powershell 保持 stock 行为不动。
- `jiuwenswarm/server/runtime/code_operation_patch.py`：按优先级解析真实解释器——`JIUWENSWARM_CODE_PYTHON` 显式指定 > 非冻结环境不动（`sys.executable` 本就是解释器）> 冻结环境从 PATH 找 `python3`/`python`（跳过 `.bat`/`.cmd` shim，避免把 shim 路径传给子进程）。解析成功则替换 python 语言配置的 `exec_cli`/`exec_file`；无候选时保持 stock 并告警，不抛错。
- 挂载点：`interface_deep.py`（agent server 适配层初始化，紧跟既有 `apply_mcp_call_timeout_patch()`）与 `app_agentserver.py` 启动序列，两处均幂等。
- `scripts/jiuwenswarm_exe_entry.py` 纵深防御：冻结 exe 收到既非 `.py` 脚本亦非 `-m` 模块的参数时，原静默 `return 0` 改为向 stderr 写出明确错误并返回 exit 1，杜绝「误当解释器调用 → 静默 0」的伪装路径。该分支仅在冻结态可达，非冻结形态不受影响。

## 验证

- 单元测试 15 用例全绿：`JIUWENSWARM_DATA_LAYOUT=legacy uv run pytest tests/unit_tests/common/test_shell_utf8_patch.py tests/unit_tests/server/agentserver/test_code_operation_patch.py --no-cov -p no:cacheprovider -q`（15 passed）。覆盖幂等、force flag 决策面、bash/sh 注入与 cmd 保持 stock、显式环境变量合并、解释器解析优先级（显式 env/无效回落/`.cmd` shim 跳过/无候选告警）与 apply 替换；直接改类属性的用例以深拷贝恢复现场。
- 端到端复现红绿双向（中文 Windows 11 + Git Bash + openjiuwen 0.1.21，复现脚本与对比截图随 PR 提供）：基线 A 场景（heredoc 写中文 markdown）文件字节 `cf ee c4 bf d6 dc b1 a8`（GBK「项目周报」）、utf-8 解码 FAIL，判 MOJIBAKE；B 场景（cat UTF-8 文件）stdout 为 `椤圭洰鍛ㄦ姤` 乱码，判 READ_MOJIBAKE。打补丁后 A 场景文件字节 `e9 a1 b9 e7 9b ae`（UTF-8「项目周报」）、判 UTF8_OK；B 场景 stdout 与源文件一致，判 READ_OK。
- 基线 A 场景 stdout 反而正常属预期：stock 读侧 cp936 与落盘 GBK 字节恰好自洽，伤害在磁盘文件编码与 B 场景读侧，复现结论与根因分析一致。

## CI 验证轮补记（2026-12-04）

流水线静态检查与 UT 各暴露一类问题，均已修复：

**静态检查 G.CLS.11（类外访问受保护成员）**：`shell_utf8_patch.py` 以 `ShellOperation._detect_shell_encoding` 字面量取原始函数、`code_operation_patch.py` 以 `CodeOperation._SUPPORT_LANGUAGE_CONFIG_DICT` 字面量取配置字典，命中规则。修复为仓内既有约定（同 `mcp_dynamic_token_patch.py`）：monkeypatch 接缝一律用模块级名字常量 + `getattr`/`setattr` 表达（`_DETECT_ATTR`/`_POSIX_DETECT_ATTR`/`_LANG_CONFIG_ATTR`）；`_looks_like_posix` 由 `from … import _looks_like_posix` 改为模块属性 `getattr`，缺失时降级为「AUTO 命令不判定为 bash」（不注入），不再因上游私有函数更名导致补丁挂载失败。测试文件同步改用常量访问。

**静态检查 G.EXP.03（lambda 赋值）**：`code_operation_patch.py` 向语言配置写入 `exec_cli`/`exec_file` 原为 lambda 赋值，按规则改为常规内嵌函数（`def exec_cli` / `def exec_file`，闭包捕获解析出的 `python_exe`），行为不变，`test_code_operation_patch` 8 用例复跑全绿。

**UT 5 例红（流水线 Linux）**，两类根因：

1. 自家 `test_shell_utf8_patch` 3 例（`test_execute_cmd_bash_injects_utf8` / `test_execute_cmd_stream_bash_injects_utf8` / `test_execute_cmd_existing_env_preserved`）：断言的是 nt-only 注入行为，测试未模拟平台，Linux 上 `os.name != "nt"` 注入分支被跳过。修复：经 `monkeypatch.setattr(sut, "os", SimpleNamespace(name=…))` 只替换补丁模块内的 `os` 引用（不动全局 `os`——全局 patch 会让 pathlib/pytest-html 在跨平台模拟下崩溃，如 `PosixPath` 在 Windows 实例化报错）。
2. 上游 `jiuwenmate/test_bash_runtime` 2 例，暴露本补丁的**真缺陷**：`_prepare` 在非注入路径返回 `(None, None, None)`，包装器把调用方传入的 `environment`/`options` **静默丢弃**——jiuwenmate bash 运行时经 `environment` 注入的 `JIUWENMATE_OUTPUT_DIR` 到不了子进程（CI 日志 `KeyError: 'JIUWENMATE_OUTPUT_DIR'`）。影响面：Linux/macOS 全部调用 + Windows 上 cmd/powershell 调用。修复：非注入路径原样透传调用方参数，仅 bash/sh+nt 注入路径做合并改写。新增回归用例 `test_non_nt_passes_caller_args_through` 与强化 `test_execute_cmd_cmd_keeps_stock`（断言调用方 environment 透传）。

红绿双向：接缝改造后、`_prepare` 修复前，透传两条用例红（2 failed / 6 passed）；修复后全绿。回归：`test_shell_utf8_patch` + `test_code_operation_patch` + `test_bash_runtime` 全文件共 39 passed（8+8+23），其中 CI 红的两条 bash_runtime 在本地复跑通过（日志确认 `JIUWENMATE_OUTPUT_DIR` 已到达子进程，exit_code 0）。



- `FsOperation.read_file` 默认编码仍为 `utf-8`，未启用上游已有的 `detect_text_encoding` 自动探测；对 GBK 存量文件读取仍会失败。因上游已有 pdf/spreadsheet 专用工具与字节级自愈路径，单独评估是否默认 auto 后另行处理。
- bash 之外的非 Cygwin shell（如 mintty 直连）未单独验证；补丁按 `ShellType` 判定，不影响显式 cmd/powershell 调用。
