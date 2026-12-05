---
id: B_20261204_0002_spreadsheet-truncation-rows
title: read_spreadsheet 超出 max_chars 截断后仍声称显示整页且丢失翻页提示
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/tools
files:
  - jiuwenswarm/agents/harness/common/tools/spreadsheet_tools.py
  - tests/unit_tests/agents/test_spreadsheet_tools.py
designs: []
design_note: 内置工具只读分页提示的缺陷修复，不改变工具参数、描述与提示词，无独立设计方案。
---

# read_spreadsheet 超出 max_chars 截断后仍声称显示整页且丢失翻页提示

## 现象与影响

列较多、单元格较长的表格用默认参数（`max_rows=50`、`max_chars=30000`）读取时，输出头部写
`Showing rows 1-50 of 120`，但表格在第 28 行附近被字符截断，末尾的 `start_row=51` 翻页提示也被截掉。
模型要么认为 1-50 行已读完，要么按头部从 51 行继续，第 29-50 行被静默跳过，汇总/统计结果错误。

## 根因

`spreadsheet_tools.py` 的 `_read_csv` 与 `_format_excel_output` 先按 `max_rows` 取整页、写好行范围头部与
翻页提示，最后才做纯字符截断 `output[:max_chars]`：截断不在行边界，不修正头部行范围，也不重新给出续读位置。

## 修复决策

- 新增共用 helper `_fit_page_output`：整页不超过 `max_chars` 时原样返回，输出与修复前逐字一致。
- 超出时按整行回退，二分查找能放进预算的最多行数 `k`，头部改为 `Showing rows a-(a+k-1)`，并在末尾附加
  截断提示 `Output limited by max_chars=...; this page stops at row X. Call read_spreadsheet with start_row=X+1`，
  即使原页是末页也给出续读位置；Excel 的 `sheet_name` 提示保留。
- 单行（或表头本身）即超出预算时退化为只展示该行的截断文本：头部标注 `Showing rows X-X ..., row X truncated`，
  保留 `[Output truncated at N chars.]` 标记，输出不超过 `max_chars`。
  - `max_chars` 未达上限 100000：提示改用 `start_row=X` 和更大的 `max_chars` 重读，不提示 `start_row=X+1`，
    避免按提示翻页时跳过未完整展示的行。
  - 已达上限：说明第 X 行无法完整展示；其后仍有数据行时提示 `start_row=X+1` 继续，末行则不给续读提示，
    避免按提示在同一行上无限重试。
- 只在已截断时额外渲染（最多约 log2(max_rows) 次），运行于既有 `asyncio.to_thread` 中，不影响事件循环。

## 回归与验证

- `tests/unit_tests/agents/test_spreadsheet_tools.py` 新增：宽 CSV / 宽 xlsx 默认参数下头部行范围与可见末行一致、
  提示 `start_row=末行+1`，按提示连续翻页覆盖全部行且无遗漏；Excel 末页被截断时仍给出续读提示；单行超长
  （CSV）与表头宽于预算（Excel）时头部标注截断、提示加大 `max_chars` 且不出现 `start_row=X+1`；`max_chars=100000`
  下超长行提示 `start_row=X+1`、末行无续读提示；总行数未知时截断头部无嵌套括号；未截断时
  CSV/Excel 输出与修复前逐字一致。
- 新用例中截断相关的 6 条在修复前失败、修复后通过；问题复现脚本修复后退出码为 0。

## 遗留与限制

- 单行（含表头）超过 `max_chars` 时该行只能截断展示，需由调用方加大 `max_chars` 重读；若已达上限 100000
  （单元格已限 120 字符，需约 800 列以上）该行无法完整读取，工具提示跳到下一行，本次不提供按列分页。
