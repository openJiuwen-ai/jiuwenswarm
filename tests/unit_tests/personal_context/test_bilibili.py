"""Bilibili QR lifetime, privacy and owned audio resource regressions."""

import asyncio
import io
import json
import wave

import pytest

from jiuwenswarm.server.personal_context import bilibili_authorization as auth
from jiuwenswarm.server.personal_context import bilibili_audio as audio
from jiuwenswarm.server.personal_context import bilibili_transcription as components


def host(home):
    return {"home": home, "generation": 0, "challenge": None,
            "poll_task": None, "verified": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_caller", [False, True])
async def test_authorization_cancellation_distinguishes_poll_and_caller(monkeypatch, tmp_path, cancel_caller):
    state = host(tmp_path)
    state["challenge"] = {"key": "fixture", "url": "https://passport.bilibili.com/scan", "expires": float("inf")}
    poll_started = asyncio.Event()

    async def request(_url, **_kwargs):
        poll_started.set()
        await asyncio.Future()

    monkeypatch.setattr(auth, "_request", request)
    reading = asyncio.create_task(auth.status(state))
    try:
        await poll_started.wait()
        auth.cancel_authorization(state)
        if cancel_caller:
            reading.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reading
        else:
            assert (await reading)["state"] == "not_authorized"
    finally:
        auth.cancel_authorization(state)
        await asyncio.gather(reading, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_half", [False, True])
async def test_truncated_pcs_audio_splits_and_does_not_claim_an_empty_half(monkeypatch, tmp_path, empty_half):
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x00\x00" * 100)

    class Process:
        returncode = 0

        async def communicate(self):
            return output.getvalue(), b""

    async def spawn(*_args, **_kwargs):
        return Process()

    calls = []

    async def transcribe(_self, _data, _mime, **_kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise audio.AsrError("ASR_TRUNCATED", "truncated")
        return "" if empty_half and len(calls) == 2 else "spoken facts"

    monkeypatch.setattr(audio, "asr_model_config", lambda: ("https://asr.example/v1", "key", "whisper"))
    monkeypatch.setattr(audio, "_find_ffmpeg", lambda: "owned-ffmpeg")
    monkeypatch.setattr(audio.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(audio.AsrClient, "transcribe", transcribe)
    if empty_half:
        with pytest.raises(audio.AsrError, match="部分语音"):
            await audio.transcribe_segment(tmp_path / "audio.m4s", 0, 30)
    else:
        assert await audio.transcribe_segment(tmp_path / "audio.m4s", 0, 30) == "spoken facts\nspoken facts"
    assert len(calls) == 3


def test_local_worker_prefers_verified_runtime_over_ambient_package(monkeypatch, tmp_path):
    import runpy
    import sys
    from pathlib import Path
    from unittest.mock import patch

    native, ambient = tmp_path / 'native', tmp_path / 'ambient'
    for directory, label in ((native, 'pinned'), (ambient, 'ambient')):
        package = directory / 'pywhispercpp'
        package.mkdir(parents=True)
        (package / '__init__.py').write_text('', encoding='utf-8')
        (package / 'model.py').write_text(
            'from pathlib import Path\nclass Model:\n'
            f'    def __init__(self, path, **kwargs): Path(path).write_text({label!r}, encoding="utf-8")\n',
            encoding='utf-8',
        )
        (directory / 'numpy.py').write_text('', encoding='utf-8')
    model, output = tmp_path / 'model.bin', tmp_path / 'result.json'
    model.write_text('', encoding='utf-8')
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps({'native': str(native), 'model': str(model), 'output': str(output)}), encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['bilibili_inference.py', str(plan)])
    monkeypatch.setattr(sys, 'path', [str(ambient), *sys.path])
    worker = Path(components.__file__).parents[2] / 'resources' / 'bilibili_inference.py'
    with patch.dict(sys.modules):
        for name in ('numpy', 'pywhispercpp', 'pywhispercpp.model'):
            sys.modules.pop(name, None)
        runpy.run_path(str(worker), run_name='__main__')
    assert model.read_text(encoding='utf-8') == 'pinned'
    assert json.loads(output.read_text(encoding='utf-8')) == {'text': ''}


