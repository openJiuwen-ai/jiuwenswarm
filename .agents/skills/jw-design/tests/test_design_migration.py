# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression coverage for staged design migration."""
import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def library(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("lib_frontmatter")


def test_preserve_original_day_when_stable_id_uses_registration_time(library, tmp_path):
    metadata = {"id": "D-20261107-1635-recovery", "slug": "recovery", "path_topic": "session-recovery",
                "path_date": "2026-08-17", "path_date_note": "Original creation date in the source design.",
                "id_time_basis": "normalization"}
    root = tmp_path / "feature-designs"
    day = root / "archive/D_20260817_session-recovery/design.md"
    assert library.design_path_matches(day, metadata, root)
    wrong = root / "archive/D_20261107_1635_session-recovery/design.md"
    assert not library.design_path_matches(wrong, metadata, root)


def test_peer_transition_is_limited_to_declared_ids(library, tmp_path):
    root = tmp_path / "local/.agents/agent-docs/feature-designs"
    root.mkdir(parents=True)
    peer = tmp_path / "peer/.agents/agent-docs"
    (peer / "designs").mkdir(parents=True)
    pending = "D-20261107-1635-recovery"
    path = "archive/D_20260817_recovery/design.md"
    (root / "peer-designs.json").write_text(json.dumps({"peer": {pending: {"path": ".agents/agent-docs/feature-designs/" + path}}}), encoding="utf-8")
    assert library.design_reference_exists("peer/" + pending, set(), root) is None
    assert library.design_reference_exists("peer/unknown", set(), root) is False
    (peer / "feature-designs").mkdir()
    assert library.design_reference_exists("peer/" + pending, set(), root) is False
    target = peer / "feature-designs" / path
    target.parent.mkdir(parents=True)
    target.write_text(f"---\nid: {pending}\ntype: D\n---\n# Recovery\n", encoding="utf-8")
    assert library.design_reference_exists("peer/" + pending, set(), root) is True


def test_unknown_historical_status_stays_in_index(library, tmp_path):
    generator = importlib.import_module("generate_index")
    root = tmp_path / "designs"
    doc = root / "proposals/SDD-0030-equipment/design.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("---\nid: SDD-0030\nstatus: null\n---\n# Original\n", encoding="utf-8")
    result = generator.build_index(library.iter_docs(root))
    assert "生命周期状态待核实" in result
    assert "[SDD-0030](proposals/SDD-0030-equipment/design.md)" in result
