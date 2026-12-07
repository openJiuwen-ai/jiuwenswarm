---
id: B_20261203_2355_user-todos-separator-data-loss
title: 用户待办描述含 '---' 行或标题含换行时被截断并在下次写入时永久丢失
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/tools
files:
  - jiuwenswarm/agents/harness/common/tools/user_todo_tool.py
  - tests/unit_tests/test_user_todo_writes.py
designs: []
design_note: 待办文件格式的向后兼容转义，旧文件读法不变，无契约变化。
---

# 用户待办描述含 '---' 行或标题含换行时被截断并在下次写入时永久丢失修复记录

## 现象与影响

`user_todos` 创建或更新待办时，若描述中某一行恰为 `---`（Markdown 分隔线，可带尾随空白），`get`/`list` 读回的描述只剩第一个 `---` 之前的内容；若标题含换行，只保留第一行。同一频道之后任意一次 create/update/delete 都会用截断后的列表全量重写文件，剩余内容永久丢失。

## 根因

`jiuwenswarm/agents/harness/common/tools/user_todo_tool.py` 中 `_serialize_todo_item()` 把标题原样写入 frontmatter 行、把描述原样写在 `---` 块之后，不做转义；`_parse_todos_file()` 用 `^---\s*\n(.*?)\n---\s*\n(.*?)(?=^---\s*\n|\Z)` 切分条目，正文遇到下一行 `---` 即结束，描述中的 `---` 被当作下一条目的 frontmatter 起点并因缺少 `id` 被丢弃。标题中的换行把 `title:` 行拆开，第二行被丢弃或被误当作字段。

## 修复决策

- 只有旧格式无法正确保存的条目（任一 frontmatter 值含 `\n`/`\r`，或描述中有一行匹配 `---\s*`）才在 frontmatter 中追加 `escaped: true` 标记，并对该条目做可逆转义：frontmatter 值转义 `\`、换行、回车；描述中形如 `\*---\s*` 的行前加一个反斜杠。
- 文件以通用换行模式读回，单独的 `\r` 同样是换行；序列化时先把描述中的 `\r\n` 与单独 `\r` 归一为 `\n`，使分隔行检测与读取一致（修复前这些字符读回时同样已变为 `\n`）。
- 读取时只对带标记的条目反转义；不带标记的条目（修复前正常写入的文件）按原逻辑读取，结果与修复前一致。例外：修复前已被标题换行破坏的条目，若其 title/created_by 恰好含 `\nescaped: true`，现在会被当作转义条目还原，实际几乎不可达。
- 其他条目的序列化逐字节不变，因此已有文件不会被改写，只在本来就会发生的写入中对需要的条目加标记。
- 不涉及提示词、锁、异步 I/O 与企业代码。

## 回归证据与适用范围

```text
python -m pytest tests/unit_tests/test_user_todo_writes.py
12 passed
```

新增 8 个用例：

- 由修复前代码（96e734d91）生成的文件（含反斜杠标题和字面 `\---` 描述行）读回结果与修复前一致；
- 上述条目再次写回时文件逐字节不变；
- 描述含 `---` 与 `---  ` 行时，后续写入后描述完整（修复前失败）；
- 标题含 `\n`、`\r\n` 及 `status: done` 字样时完整读回，且不污染 status 字段（修复前失败）；
- 转义条目中的反斜杠、`\---`、`\\---`、`\x` 行和 `----` 行原样往返（修复前失败）；
- 普通条目不写转义标记；
- 描述含单独 `\r` 或 `\r\n` 分隔的 `---` 行时，后续条目不丢失（修复前失败）。

已知限制：

- 降级到修复前版本时，带标记条目会显示转义后的文本（多一个前导反斜杠或 `\n` 字面量），不再截断。
- 待办文件位于 `memory/` 下，会被 `jiuwenswarm/agents/harness/common/memory/internal.py` 的 `list_memory_files()` 收入记忆索引；带标记条目在记忆检索片段中以转义形式出现（`\---`、`\n`、`escaped: true`）。
