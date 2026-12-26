---
id: B_20261201_1422_exec-windows-argv
title: exec 凭据命令在 Windows 上被 POSIX 规则拆分导致反斜杠路径失效
type: B
author: openjiuwen_ai
author_email: openjiuwen_ai@163.com
modules:
  - jiuwenswarm/common/credentials
files:
  - jiuwenswarm/common/credentials/resolver.py
  - tests/unit_tests/common/test_exec_secret_resolve.py
designs: []
design_note: 平台相关的命令拆分缺陷修复，接口与配置形态不变，无独立设计文档。
---

# exec 凭据命令在 Windows 上被 POSIX 规则拆分导致反斜杠路径失效修复记录

## 现象与影响

在 Windows 上使用 `exec:` 形式的凭据引用时，密钥始终为空，日志只出现一行 `exec: ... spawn failed (FileNotFoundError)`：

```yaml
api_key: exec:C:\tools\op.exe read op://Vault/Item
```

即使可执行文件存在、命令在 cmd 中可正常运行，解析后仍找不到进程。

## 根因

`jiuwenswarm/common/credentials/resolver.py` 对 `exec:` 命令统一调用 `shlex.split(command)`（POSIX 规则）：

- 反斜杠被当作转义符，`C:\tools\op.exe` 变成 `C:toolsop.exe`；
- 含空格的路径 `"C:\Program Files\1Password\op.exe"` 被拆散为多个参数；
- 最终 `subprocess` 收到不存在的可执行文件名，抛出 `FileNotFoundError`，被降级为 `spawn failed`。

Windows 命令行（`CreateProcess`）不把反斜杠当转义符，与 POSIX shell 语义不同。

## 修复决策

- 新增 `_IS_WINDOWS` 与 `_build_exec_command()`：Windows 使用自定义拆分 `_split_windows_command()`，POSIX 保持 `shlex.split`；两条路径均保持 `shell=False`，不引入 shell 解析。
- `_split_windows_command()` 按空白切分，反斜杠原样保留；双引号成组且内容透传。
- 单引号仅在 **token 起始位置** 才作为分组符，兼容既有以 `shlex.quote` 形式书写的 Windows 配置（`op read 'op://My Vault/x'`）；路径中的真实撇号（`C:\Users\O'Neil\key.txt`）按普通字符处理，不再被误当作引号。
- 循环结束时若仍处于引用态，抛出 `ValueError`，由 `_exec_secret_command()` 既有分支返回 `unparsable command (ValueError)`，与修复前 `shlex.split` 的诊断一致，避免把错乱 argv 交给子进程。

## 回归证据与适用范围

```text
python -m pytest tests/unit_tests/common/test_exec_secret_resolve.py
57 passed, 3 failed
```

3 项失败为 `TestEnterpriseTemplateHeaders` 的 `ImportError: cannot import name 'read_agent_identity' from 'agent_gateway.common.request_identity'`，属本机已安装的 `agent_gateway` 版本落后于源码，与本次改动无关，改动前后的分支上表现一致。

新增 7 个用例覆盖：反斜杠路径、带空格的引号路径、POSIX 单引号兼容、含撇号路径、未闭合引号拒绝、POSIX argv 拆分、`subprocess` 实际收到的 argv。

覆盖范围：仅在 Windows 11 + Python 3.11 环境验证；未覆盖真实 1Password CLI 等外部工具的端到端调用。
