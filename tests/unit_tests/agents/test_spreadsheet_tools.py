# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for structured spreadsheet reader (read_spreadsheet)."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest

from jiuwenswarm.agents.harness.common.tools.spreadsheet_tools import (
    _build_markdown_table,
    _format_cell_value,
    read_spreadsheet,
)


def _create_sample_csv(tmp_path: Path) -> Path:
    """Create a sample UTF-8 CSV file."""
    csv_file = tmp_path / "sales.csv"
    csv_file.write_text(
        "Product,Q1,Q2\nWidget A,100,150\nWidget B,200,250\n",
        encoding="utf-8",
    )
    return csv_file


def _create_sample_gbk_csv(tmp_path: Path) -> Path:
    """Create a sample GBK CSV file."""
    csv_file = tmp_path / "sales_gbk.csv"
    csv_file.write_text(
        "商品,第一季度\n商品A,100\n",
        encoding="gbk",
    )
    return csv_file


def _create_sample_excel(tmp_path: Path) -> Path:
    """Create a multi-sheet Excel (.xlsx) file."""
    excel_file = tmp_path / "company_data.xlsx"
    wb = openpyxl.Workbook()

    ws1 = wb.active
    ws1.title = "Employees"
    ws1.append(["ID", "Name", "Department"])
    ws1.append([1, "Alice", "R&D"])
    ws1.append([2, "Bob", "Product"])

    ws2 = wb.create_sheet(title="Finances")
    ws2.append(["Quarter", "Revenue", "Cost"])
    ws2.append(["2025Q1", "$10,000", "$6,000"])

    wb.save(str(excel_file))
    return excel_file


def test_format_cell_value() -> None:
    """Verify cell value formatting and cleaning."""
    assert _format_cell_value(None) == ""
    assert _format_cell_value("  hello\nworld  ") == "hello world"
    assert _format_cell_value("A|B|C") == "A\\|B\\|C"
    long_text = "a" * 200
    formatted = _format_cell_value(long_text)
    assert len(formatted) == 123
    assert formatted.endswith("...")


def test_build_markdown_table() -> None:
    """Verify Markdown table construction."""
    assert _build_markdown_table([]) == "[Empty table]"
    assert _build_markdown_table([[]]) == "[Empty table]"
    rows = [["Col A", "Col B"], ["1", "2"]]
    table = _build_markdown_table(rows)
    assert "| Col A | Col B |" in table
    assert "| --- | --- |" in table
    assert "| 1 | 2 |" in table


@pytest.mark.asyncio
async def test_read_csv_utf8(tmp_path: Path) -> None:
    """Verify UTF-8 CSV parsing and Markdown table output."""
    csv_path = _create_sample_csv(tmp_path)
    result = await read_spreadsheet.invoke({"file_path": str(csv_path)})
    assert "**File: sales.csv (CSV, Showing rows 1-2 of 2)**" in result
    assert "| Product | Q1 | Q2 |" in result
    assert "| --- | --- | --- |" in result
    assert "| Widget A | 100 | 150 |" in result
    assert "| Widget B | 200 | 250 |" in result


@pytest.mark.asyncio
async def test_read_csv_gbk_encoding(tmp_path: Path) -> None:
    """Verify automatic encoding fallback for GBK CSV files."""
    csv_path = _create_sample_gbk_csv(tmp_path)
    result = await read_spreadsheet.invoke({"file_path": str(csv_path)})
    assert "商品" in result
    assert "第一季度" in result
    assert "商品A" in result


@pytest.mark.asyncio
async def test_read_csv_empty(tmp_path: Path) -> None:
    """Verify empty or zero-byte CSV returns friendly empty message."""
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_bytes(b"")
    res_zero = await read_spreadsheet.invoke({"file_path": str(empty_csv)})
    assert "[CSV file is empty]" in res_zero

    bom_csv = tmp_path / "bom_empty.csv"
    bom_csv.write_bytes(b"\xef\xbb\xbf")
    res_bom = await read_spreadsheet.invoke({"file_path": str(bom_csv)})
    assert "[CSV file is empty]" in res_bom


@pytest.mark.asyncio
async def test_read_csv_pagination(tmp_path: Path) -> None:
    """Verify pagination via start_row and max_rows."""
    csv_file = tmp_path / "large.csv"
    lines = ["ID,Value"] + [f"{i},Val_{i}" for i in range(1, 101)]
    csv_file.write_text("\n".join(lines), encoding="utf-8")

    res_p1 = await read_spreadsheet.invoke({
        "file_path": str(csv_file),
        "start_row": 1,
        "max_rows": 10,
    })
    assert "Showing rows 1-10 of 100" in res_p1
    assert "start_row=11" in res_p1
    assert "| 1 | Val_1 |" in res_p1
    assert "| 11 | Val_11 |" not in res_p1

    res_p2 = await read_spreadsheet.invoke({
        "file_path": str(csv_file),
        "start_row": 11,
        "max_rows": 10,
    })
    assert "Showing rows 11-20 of 100" in res_p2
    assert "| 11 | Val_11 |" in res_p2
    assert "| 1 | Val_1 |" not in res_p2


@pytest.mark.asyncio
async def test_read_excel_default_sheet(tmp_path: Path) -> None:
    """Verify default sheet reading and navigation hints."""
    excel_path = _create_sample_excel(tmp_path)
    result = await read_spreadsheet.invoke({"file_path": str(excel_path)})
    assert "Sheet: Employees" in result
    assert "**[Employees]** (active)" in result
    assert "Finances" in result
    assert "| ID | Name | Department |" in result
    assert "| Alice | R&D |" in result
    assert "[Tip: Pass `sheet_name` to read data from other available sheets.]" in result


@pytest.mark.asyncio
async def test_read_excel_specific_sheet(tmp_path: Path) -> None:
    """Verify explicit sheet selection."""
    excel_path = _create_sample_excel(tmp_path)
    result = await read_spreadsheet.invoke({
        "file_path": str(excel_path),
        "sheet_name": "Finances",
    })
    assert "Sheet: Finances" in result
    assert "**[Finances]** (active)" in result
    assert "| Quarter | Revenue | Cost |" in result
    assert "| 2025Q1 | $10,000 | $6,000 |" in result


@pytest.mark.asyncio
async def test_read_excel_pagination(tmp_path: Path) -> None:
    """Verify Excel pagination via start_row."""
    excel_path = _create_sample_excel(tmp_path)
    result = await read_spreadsheet.invoke({
        "file_path": str(excel_path),
        "sheet_name": "Employees",
        "start_row": 2,
        "max_rows": 1,
    })
    assert "Showing rows 2-2" in result
    assert "| Bob | Product |" in result
    assert "| Alice | R&D |" not in result


@pytest.mark.asyncio
async def test_read_excel_sheet_not_found(tmp_path: Path) -> None:
    """Verify error feedback when requested sheet does not exist."""
    excel_path = _create_sample_excel(tmp_path)
    result = await read_spreadsheet.invoke({
        "file_path": str(excel_path),
        "sheet_name": "NonExistentSheet",
    })
    assert "[ERROR]" in result
    assert "Sheet 'NonExistentSheet' not found" in result
    assert "Available sheets: ['Employees', 'Finances']" in result


@pytest.mark.asyncio
async def test_read_spreadsheet_file_size_limit(tmp_path: Path) -> None:
    """Verify rejection when spreadsheet exceeds 50MB size limit."""
    big_file = tmp_path / "huge.csv"
    big_file.write_text("ID,Val\n", encoding="utf-8")

    with patch(
        "jiuwenswarm.agents.harness.common.tools.spreadsheet_tools._get_file_size",
        return_value=60 * 1024 * 1024,
    ):
        result = await read_spreadsheet.invoke({"file_path": str(big_file)})
        assert "[ERROR]" in result
        assert "exceeds the 50MB limit" in result


@pytest.mark.asyncio
async def test_read_spreadsheet_unsupported_extension(tmp_path: Path) -> None:
    """Verify rejection of unsupported extensions."""
    txt_file = tmp_path / "test.txt"
    txt_file.write_text("abc", encoding="utf-8")

    result = await read_spreadsheet.invoke({"file_path": str(txt_file)})
    assert "[ERROR]" in result
    assert "only accepts" in result


@pytest.mark.asyncio
async def test_read_spreadsheet_file_not_found(tmp_path: Path) -> None:
    """Verify missing file handling."""
    missing = tmp_path / "non_existent.xlsx"
    result = await read_spreadsheet.invoke({"file_path": str(missing)})
    assert "[ERROR]" in result
    assert "does not exist" in result


@pytest.mark.asyncio
async def test_read_csv_start_row_beyond_last_row(tmp_path: Path) -> None:
    """Verify out-of-range start_row reports the real range instead of a bogus one."""
    csv_file = _create_sample_csv(tmp_path)

    result = await read_spreadsheet.invoke({
        "file_path": str(csv_file),
        "start_row": 100,
        "max_rows": 10,
    })

    assert "beyond the last data row" in result
    assert "The last page starts at start_row=2" in result
    assert "Showing rows 100-100" not in result


@pytest.mark.asyncio
async def test_read_csv_header_only_reports_no_data_rows(tmp_path: Path) -> None:
    """Verify a header-only CSV is not reported as a one-row page."""
    csv_file = tmp_path / "header_only.csv"
    csv_file.write_text("ID,Value\n", encoding="utf-8")

    result = await read_spreadsheet.invoke({"file_path": str(csv_file)})

    assert "header only" in result
    assert "no data rows" in result
    assert "Showing rows" not in result
    assert "| ID | Value |" in result


@pytest.mark.asyncio
async def test_read_excel_header_only_reports_no_data_rows(tmp_path: Path) -> None:
    """Verify a header-only Excel sheet does not report a contradictory start_row range."""
    excel_path = tmp_path / "header_only.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Template"
    sheet.append(["ID", "Value"])
    workbook.save(excel_path)
    workbook.close()

    result = await read_spreadsheet.invoke({"file_path": str(excel_path)})

    assert "header only" in result
    assert "no data rows" in result
    assert "beyond the last data row" not in result
    assert "Showing rows" not in result
    assert "| ID | Value |" in result


@pytest.mark.asyncio
async def test_read_excel_start_row_beyond_last_row(tmp_path: Path) -> None:
    """Verify out-of-range start_row in Excel reports the total row count."""
    excel_path = _create_sample_excel(tmp_path)

    result = await read_spreadsheet.invoke({
        "file_path": str(excel_path),
        "sheet_name": "Employees",
        "start_row": 50,
    })

    assert "beyond the last data row" in result
    assert "2 data rows" in result
    assert "The last page starts at start_row=2" in result
    assert "Showing rows 50-50" not in result


@pytest.mark.asyncio
async def test_read_excel_last_page_reports_total_rows(tmp_path: Path) -> None:
    """Verify the row summary includes the total when the whole sheet was scanned."""
    excel_path = _create_sample_excel(tmp_path)

    result = await read_spreadsheet.invoke({
        "file_path": str(excel_path),
        "sheet_name": "Employees",
        "start_row": 2,
        "max_rows": 10,
    })

    assert "Showing rows 2-2 of 2" in result


def _wide_rows(count: int) -> list[list[str]]:
    """Build data rows whose rendered page exceeds the default max_chars."""
    return [[f"r{i}"] + [f"{i}-" + "x" * 100] * 10 for i in range(1, count + 1)]


def _visible_row_ids(output: str) -> list[int]:
    """Return the data row ids rendered in a read_spreadsheet Markdown table."""
    return [int(m) for m in re.findall(r"^\| r(\d+) \|", output, re.MULTILINE)]


async def _read_all_pages(file_path: Path, max_pages: int = 20) -> list[int]:
    """Follow next-page hints until exhausted and return every row id seen."""
    seen: list[int] = []
    start_row = 1
    for _ in range(max_pages):
        output = await read_spreadsheet.invoke(
            {"file_path": str(file_path), "start_row": start_row}
        )
        assert len(output) <= 30_000
        ids = _visible_row_ids(output)
        assert ids, output[:300]
        shown = re.search(r"Showing rows (\d+)-(\d+)", output)
        assert shown is not None
        assert (int(shown.group(1)), int(shown.group(2))) == (ids[0], ids[-1])
        seen.extend(ids)
        hint = re.search(r"`start_row=(\d+)`", output)
        if hint is None:
            return seen
        assert int(hint.group(1)) == ids[-1] + 1
        start_row = int(hint.group(1))
    raise AssertionError("pagination did not finish")


@pytest.mark.asyncio
async def test_read_csv_truncation_reports_shown_rows_and_next_page(tmp_path: Path) -> None:
    """Verify a page cut by max_chars states the rows shown and how to continue."""
    csv_file = tmp_path / "wide.csv"
    lines = [",".join(["id"] + [f"c{j}" for j in range(10)])]
    lines += [",".join(row) for row in _wide_rows(120)]
    csv_file.write_text("\n".join(lines), encoding="utf-8")

    first = await read_spreadsheet.invoke({"file_path": str(csv_file)})
    ids = _visible_row_ids(first)
    assert 1 < len(ids) < 50
    assert f"(CSV, Showing rows 1-{ids[-1]} of 120)" in first
    assert f"`start_row={ids[-1] + 1}`" in first
    assert "max_chars=30000" in first
    assert "[Output truncated at" not in first

    assert await _read_all_pages(csv_file) == list(range(1, 121))


@pytest.mark.asyncio
async def test_read_excel_truncation_reports_shown_rows_and_next_page(tmp_path: Path) -> None:
    """Verify Excel pages cut by max_chars, including the last page, stay continuous."""
    excel_file = tmp_path / "wide.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["id"] + [f"c{j}" for j in range(10)])
    for row in _wide_rows(60):
        sheet.append(row)
    workbook.create_sheet(title="Other").append(["a"])
    workbook.save(str(excel_file))

    # The final page (rows 31-60, total known) still needs a hint once cut short.
    last = await read_spreadsheet.invoke(
        {"file_path": str(excel_file), "start_row": 31, "max_rows": 30}
    )
    ids = _visible_row_ids(last)
    assert ids[0] == 31 and ids[-1] < 60
    assert f"Showing rows 31-{ids[-1]} of 60)" in last
    assert f"`start_row={ids[-1] + 1}`" in last
    assert "[Tip: Pass `sheet_name` to read data from other available sheets.]" in last
    assert len(last) <= 30_000

    assert await _read_all_pages(excel_file) == list(range(1, 61))


_RETRY_HINT = "and a larger `max_chars` (up to 100000) to read it in full.]"


@pytest.mark.asyncio
async def test_read_csv_single_long_row_asks_for_larger_max_chars(tmp_path: Path) -> None:
    """Verify a row larger than max_chars is flagged, never skipped via start_row+1."""
    csv_file = tmp_path / "huge_row.csv"
    header = ",".join(f"c{j}" for j in range(20))
    rows = [",".join([f"r{i}"] + ["y" * 120] * 19) for i in (1, 2)]
    csv_file.write_text("\n".join([header] + rows), encoding="utf-8")

    for start_row in (1, 2):
        result = await read_spreadsheet.invoke(
            {"file_path": str(csv_file), "max_chars": 1_000, "start_row": start_row}
        )
        assert len(result) <= 1_000
        assert f"Showing rows {start_row}-{start_row} of 2, row {start_row} truncated)" in result
        assert "[Output truncated at 1000 chars.]" in result
        assert result.endswith(
            f"[Note: Row {start_row} does not fit in max_chars=1000 and is shown truncated. "
            f"Call `read_spreadsheet` with `start_row={start_row}` " + _RETRY_HINT
        )
        assert f"start_row={start_row + 1}" not in result

    full = await read_spreadsheet.invoke(
        {"file_path": str(csv_file), "max_chars": 100_000, "max_rows": 1}
    )
    assert "Showing rows 1-1 of 2" in full
    assert "truncated" not in full
    assert "`start_row=2`" in full


@pytest.mark.asyncio
async def test_read_excel_header_wider_than_max_chars(tmp_path: Path) -> None:
    """Verify a header wider than max_chars does not claim a row was shown."""
    excel_file = tmp_path / "wide_header.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append([f"h{j}-" + "z" * 110 for j in range(20)])
    sheet.append(["r1"] + ["v"] * 19)
    sheet.append(["r2"] + ["v"] * 19)
    workbook.save(str(excel_file))

    result = await read_spreadsheet.invoke(
        {"file_path": str(excel_file), "max_chars": 1_000}
    )
    assert len(result) <= 1_000
    assert "(Showing rows 1-1 of 2, row 1 truncated)" in result
    assert "| r1 |" not in result
    assert "[Output truncated at 1000 chars.]" in result
    assert result.endswith(
        "[Note: Row 1 does not fit in max_chars=1000 and is shown truncated. "
        "Call `read_spreadsheet` with `start_row=1` " + _RETRY_HINT
    )
    assert "start_row=2" not in result


@pytest.mark.asyncio
async def test_read_csv_oversized_row_at_max_chars_ceiling_moves_on(tmp_path: Path) -> None:
    """Verify a row that cannot fit even at the max_chars ceiling is skipped, not retried."""
    csv_file = tmp_path / "ceiling.csv"
    header = ",".join(f"c{j}" for j in range(900))
    long_row = ",".join(["w" * 120] * 900)
    csv_file.write_text("\n".join([header, long_row, "short", long_row]), encoding="utf-8")

    first = await read_spreadsheet.invoke(
        {"file_path": str(csv_file), "max_chars": 100_000}
    )
    assert len(first) <= 100_000
    assert "Showing rows 1-1 of 3, row 1 truncated)" in first
    assert first.endswith(
        "[Note: Row 1 does not fit in max_chars=100000 (the maximum) and cannot be shown "
        "in full. Call `read_spreadsheet` with `start_row=2` to read the next rows.]"
    )
    assert "larger `max_chars`" not in first

    last = await read_spreadsheet.invoke(
        {"file_path": str(csv_file), "max_chars": 100_000, "start_row": 3}
    )
    assert len(last) <= 100_000
    assert "Showing rows 3-3 of 3, row 3 truncated)" in last
    assert last.endswith(
        "[Note: Row 3 does not fit in max_chars=100000 (the maximum) "
        "and cannot be shown in full.]"
    )
    assert "start_row=" not in last


@pytest.mark.asyncio
async def test_read_excel_oversized_row_with_unknown_total(tmp_path: Path) -> None:
    """Verify the truncated-row summary reads cleanly when the total is unknown."""
    excel_file = tmp_path / "unknown_total.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append([f"c{j}" for j in range(20)])
    sheet.append(["r1"] + ["y" * 120] * 19)
    sheet.append(["r2"] + ["y" * 120] * 19)
    sheet.append(["r3"])
    workbook.save(str(excel_file))

    result = await read_spreadsheet.invoke(
        {"file_path": str(excel_file), "max_chars": 1_000, "start_row": 2, "max_rows": 1}
    )
    assert len(result) <= 1_000
    assert "(Showing rows 2-2, row 2 truncated)**" in result
    assert "Call `read_spreadsheet` with `start_row=2` and a larger `max_chars`" in result


@pytest.mark.asyncio
async def test_read_spreadsheet_untruncated_output_unchanged(tmp_path: Path) -> None:
    """Verify pages within max_chars keep the exact pre-existing format."""
    csv_file = tmp_path / "small.csv"
    csv_file.write_text("ID,Value\n1,a\n2,b\n3,c\n", encoding="utf-8")

    result = await read_spreadsheet.invoke(
        {"file_path": str(csv_file), "max_rows": 2}
    )
    assert result == (
        "**File: small.csv (CSV, Showing rows 1-2 of 3)**\n\n"
        "| ID | Value |\n| --- | --- |\n| 1 | a |\n| 2 | b |\n\n"
        "[Note: Additional rows available. Call `read_spreadsheet` with "
        "`start_row=3` to read the next page.]"
    )

    excel_path = _create_sample_excel(tmp_path)
    excel_result = await read_spreadsheet.invoke(
        {"file_path": str(excel_path), "max_rows": 1}
    )
    assert excel_result == (
        "**File: company_data.xlsx | Sheet: Employees (Showing rows 1-1)**\n"
        "Sheets: **[Employees]** (active), Finances\n\n"
        "| ID | Name | Department |\n| --- | --- | --- |\n| 1 | Alice | R&D |\n\n"
        "[Note: Additional rows available in sheet 'Employees'. "
        "Call `read_spreadsheet` with `start_row=2` to inspect more.]\n"
        "[Tip: Pass `sheet_name` to read data from other available sheets.]"
    )
