from pathlib import Path
from unittest.mock import Mock

from jiuwenswarm.server.personal_context.host_api import _install_local_audio_transcriber


def test_local_audio_injection_is_optional_and_lazy(tmp_path: Path) -> None:
    home = tmp_path / "host-home"
    _install_local_audio_transcriber(object(), home)
    core = Mock(spec=["set_audio_transcriber"])
    _install_local_audio_transcriber(core, home)
    core.set_audio_transcriber.assert_called_once()
    assert callable(core.set_audio_transcriber.call_args.args[0])
    assert not home.exists()
