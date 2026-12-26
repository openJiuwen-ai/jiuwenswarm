"""Exercise CSV export through the bundled financial document parser."""

import csv
from pathlib import Path
import runpy


def test_csv_prefixes_are_neutralized_without_changing_numeric_amounts(tmp_path):
    root = Path(__file__).resolve().parents[2]
    script = (
        root / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin"
        / "references/capabilities/financial-document-parser/financial_parser.py"
    )
    parser_module = runpy.run_path(str(script))
    parser = parser_module["FinancialParser"](str(tmp_path / "invoice.pdf"))
    parser.doc.vendor_name = "\tExample"
    parser.doc.date = "\r2026-12-11"
    parser.doc.line_items = [parser_module["LineItem"]("  +5", total=-5, category="Office")]

    output = parser.to_csv()

    with open(output, encoding="utf-8-sig", newline="") as stream:
        _, row = list(csv.reader(stream))
    assert row[:5] == ["'\r2026-12-11", "'\tExample", "'  +5", "Office", "-5"]
