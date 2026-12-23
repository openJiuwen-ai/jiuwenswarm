import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from jiuwenswarm.server.personal_context import host_api


def test_local_audio_injection_reports_missing_core_once_and_still_installs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Keep the process-wide notice independent of other tests constructing a Host.
    monkeypatch.setattr(host_api, "_missing_audio_setter_reported", False)
    caplog.set_level(logging.INFO, logger=host_api.__name__)
    home = tmp_path / "private-home"
    compatible = Mock(spec=["set_audio_transcriber"])

    with patch.object(host_api, "make_local_audio_transcriber", wraps=host_api.make_local_audio_transcriber) as factory:
        host_api._install_local_audio_transcriber(object(), home)
        host_api._install_local_audio_transcriber(SimpleNamespace(set_audio_transcriber=None), home)
        factory.assert_not_called()
        host_api._install_local_audio_transcriber(compatible, home)
        factory.assert_called_once_with(home)

    compatible.set_audio_transcriber.assert_called_once()
    assert callable(compatible.set_audio_transcriber.call_args.args[0])
    assert not home.exists()
    messages = [record for record in caplog.records if record.name == host_api.__name__]
    assert [(record.levelname, record.getMessage()) for record in messages] == [(
        "INFO",
        "PCS local audio/video transcription is disabled: the installed Core does not support set_audio_transcriber.",
    )]


def test_local_audio_injection_supported_core_does_not_report_a_fallback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(host_api, "_missing_audio_setter_reported", False)
    caplog.set_level(logging.INFO, logger=host_api.__name__)
    for core in (Mock(spec=["set_audio_transcriber"]), Mock(spec=["set_audio_transcriber"])):
        host_api._install_local_audio_transcriber(core, tmp_path)
        core.set_audio_transcriber.assert_called_once()
    assert not [record for record in caplog.records if record.name == host_api.__name__]
