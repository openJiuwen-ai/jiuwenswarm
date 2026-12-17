"""Atomic lifecycle publication during Windows sharing conflicts (#8544)."""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuwenswarm.server.runtime.session import lifecycle as lc


@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_atomic_json_retries_only_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, winerror: int,
) -> None:
    path = tmp_path / "resource.json"
    path.write_text('{"generation": 1}', encoding="utf-8")
    delays = []
    monkeypatch.setattr(lc, "time", SimpleNamespace(sleep=delays.append))
    replace = os.replace
    sources = []

    def busy_twice(source: Path, target: Path) -> None:
        sources.append(source)
        assert lc.read_json(target) == {"generation": 1}
        assert lc.read_json(source) == {"generation": 2}
        if len(sources) <= 2:
            error = PermissionError("busy")
            error.winerror = winerror
            raise error
        replace(source, target)

    monkeypatch.setattr(lc, "os", SimpleNamespace(name="nt", replace=busy_twice, fsync=os.fsync))
    lc.atomic_json(path, {"generation": 2})
    assert len(sources) == 3 and len(set(sources)) == 1
    assert delays == [0.001, 0.002]
    assert lc.read_json(path) == {"generation": 2}
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    ("platform", "winerror", "attempts"),
    [("nt", 5, lc._SHARING_RETRY_ATTEMPTS), ("nt", 112, 1), ("posix", None, 1)],
)
def test_atomic_json_preserves_original_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, winerror: int | None, attempts: int,
) -> None:
    path = tmp_path / "resource.json"
    path.write_text('{"generation": 1}', encoding="utf-8")
    delays = []
    monkeypatch.setattr(lc, "time", SimpleNamespace(sleep=delays.append))
    error = OSError("disk full") if winerror == 112 else PermissionError("denied")
    if winerror is not None:
        error.winerror = winerror
    replace = Mock(side_effect=error)
    monkeypatch.setattr(lc, "os", SimpleNamespace(name=platform, replace=replace, fsync=os.fsync))

    with pytest.raises(OSError) as raised:
        lc.atomic_json(path, {"generation": 2})

    assert raised.value is error
    assert replace.call_count == attempts
    assert len(delays) == attempts - 1
    assert all(0 < delay <= 0.01 for delay in delays)
    assert lc.read_json(path) == {"generation": 1}
    assert list(tmp_path.iterdir()) == [path]
