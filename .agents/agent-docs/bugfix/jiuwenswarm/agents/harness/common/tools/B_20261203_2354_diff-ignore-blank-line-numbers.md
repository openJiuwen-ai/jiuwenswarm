---
id: B_20261203_2354_diff-ignore-blank-line-numbers
title: diff_files 在 ignore_blank_lines=true 时输出的行号不是文件真实行号
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/tools
files:
  - jiuwenswarm/agents/harness/common/tools/diff_tools.py
  - tests/unit_tests/agents/test_diff_tools.py
designs: []
design_note: 内置工具输出行号的缺陷修复，不改变工具参数、描述与提示词，无独立设计方案。
---

# diff_files 在 ignore_blank_lines=true 时输出的行号不是文件真实行号

## 现象与影响

`diff_files` 输出带新旧双列行号的统一 diff。传入 `ignore_blank_lines=true` 且变更前存在空行时，
行号按「删掉空行后的列表」计数：两份文件第 5 行的 `gamma` 被标为第 3 行。模型据此执行
`read_file offset` 或 `edit` 时会落到错误位置。

## 根因

- `diff_tools.py` 的 `_prepare_lines` 在 `ignore_blank_lines` 时直接丢弃空行，只返回字符串列表，
  不保留原始行号与原文总行数。
- `_format_numbered_diff` 以 `difflib.unified_diff` 的 hunk 头为基数递增渲染行号，而 hunk 头坐标是
  过滤后列表的下标；`Lines: N vs M` 也取过滤后列表长度。

## 修复决策

- `_prepare_lines` 同时返回每个保留行在原文中的 1 基行号和原文总行数。
- `_format_numbered_diff` 接收新旧两侧行号映射：逐行输出时用过滤后下标查表得到原始行号；hunk 头整体换算到
  原文坐标，起始行为块内首个参与比较行的原始行号，长度为「块内末行原始行号 − 首行原始行号 + 1」
  （长度为 1 时按统一 diff 惯例省略），空区间保持 `N,0` 惯例（`N` 为间隙前一行的原始行号，`0,0` 不变）。
- `Lines: N vs M` 改为报告两侧原文总行数，与标签描述的文件一致。
- 不忽略空行时映射为恒等、行数相同，输出与修复前逐字一致。

## 回归与验证

- `tests/unit_tests/agents/test_diff_tools.py` 新增：忽略空行时删除/新增/上下文行报告原始行号；hunk 头起始与长度
  按原文坐标（含 `context_lines=0` 空区间、单行区间与空文本对比）；`Lines` 报告原文行数（含无差异分支）；
  不忽略空行时 4 组输入的完整输出与 develop `96e734d91` 逐字相等。
- 新用例在修复前失败、修复后通过；问题复现脚本修复后退出码为 0。

## 遗留与限制

- 忽略空行时 hunk 区间内可能包含未参与比较、因而不在 diff 正文中列出的空行，这是忽略空行选项的预期表现。
