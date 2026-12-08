---
id: B_20261201_1438_exec-stdout-decoding
title: exec 凭据命令的 stdout 使用文本模式解码导致非 UTF-8 密钥静默为空
type: B
author: openjiuwen_ai
author_email: openjiuwen_ai@163.com
modules:
  - jiuwenswarm/common/credentials
files:
  - jiuwenswarm/common/credentials/resolver.py
  - tests/unit_tests/common/test_exec_secret_resolve.py
designs: []
design_note: 与 exec 命令拆分修复同模块的第二个缺陷，聚焦解码路径，无独立设计文档。
---

# exec 凭据命令的 stdout 使用文本模式解码导致非 UTF-8 密钥静默为空修复记录

## 现象与影响

Windows 上启用 UTF-8 模式（`PYTHONUTF8=1`，本项目的默认运行方式之一）后，`exec:` 形式的凭据引用解析失败：

- 命令本身执行成功（退出码 0），但密钥为空；
- 日志只出现 `falling back to empty until the background resolve succeeds`，没有解码相关线索；
- 5 分钟后重试仍失败，进程重启也无法自愈。

中文 Windows 下的 `certutil`、以 `.bat` 包装的密钥工具等，stdout 是 ANSI 代码页（如 GBK）字节；进程侧按 UTF-8 解码时失败。

## 根因

`subprocess.run()` 使用 `text=True`，由 Python 按平台默认编码解码子进程输出。在不匹配的代码页下：

1. 解码抛 `UnicodeDecodeError`，`completed.stdout` 被置为 `None`；
2. 后续 `stdout_value.strip()` 抛 `AttributeError`，被外层宽泛捕获降级为「解析失败」；
3. 失败原因被吞掉，只剩一条与解码无关的警告。

此外，`stdout` 前缀带 BOM（PowerShell / WMI 输出常见）时，`str.strip()` 不会移除 `\ufeff`，BOM 会留在密钥开头，导致凭据携带不可见字符而校验失败。

## 修复决策

- `subprocess.run()` 改为 `capture_output=True`，返回 bytes，由 `_decode_secret_stdout()` 自行解码。
- 固定两级严格解码：`utf-8-sig`（同时剥离 BOM）→ 平台代码页（Windows `mbcs`，POSIX `locale.getpreferredencoding(False)`），编码名由 `_platform_stdout_encoding()` 提供，便于单测替换。
- **不使用 `errors="replace"`**：替换字节会把损坏的密钥变成 U+FFFD 序列并通过 `strip()` 判非空，被调用方当作合法凭据写入 store，同时让既有的 `undecodable stdout` 失败分支成为死代码，与本修复「失败可诊断」的目标矛盾。
- 两级均失败时返回 `None`，`_exec_secret_command()` 返回 `undecodable stdout`，重试与告警路径可正常工作。
- 空 stdout 走既有 `empty stdout` 分支，不再触发 `None.strip()`。

## 回归证据与适用范围

```text
python -m pytest tests/unit_tests/common/test_exec_secret_resolve.py
56 passed, 3 failed
```

3 项失败为 `TestEnterpriseTemplateHeaders` 的 `ImportError: cannot import name 'read_agent_identity' from 'agent_gateway.common.request_identity'`，属本机已安装的 `agent_gateway` 版本落后于源码，与本次改动无关，改动前后表现一致。

新增/调整用例：

- `test_non_utf8_output_is_rejected_when_no_code_page_decodes_it`：固定备用编码为 `ascii`，`b"\xff\xfe\x00"` 返回 `None`，断言损坏内容不会被当作有效密钥。
- `test_windows_code_page_stdout_keeps_the_secret`：用 monkeypatch 固定备用编码为 `gbk`，不再依赖运行机器的 ANSI 代码页（英文 Windows 上同样可执行）。
- `test_utf8_bom_is_not_part_of_the_secret`：`utf-8-sig` 编码的内容解码后不含 BOM。

覆盖范围：仅在 Windows 11 + Python 3.11 环境验证；未覆盖真实密钥管理 CLI 的端到端调用，也未覆盖 POSIX 非 UTF-8 locale 的实机场景。
