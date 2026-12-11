"""Bilibili QR lifetime, privacy and owned audio resource regressions."""

import asyncio
import io
import json
import wave
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.personal_context import bilibili_authorization as auth
from jiuwenswarm.server.personal_context import bilibili_audio as audio
from jiuwenswarm.server.personal_context import bilibili_transcription as components


def host(home):
    return {"home": home, "generation": 0, "challenge": None,
            "poll_task": None, "verified": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("qr_url", [
    "https://passport.bilibili.com/h5-app/passport/login/scan?key=fixture",
    "https://account.bilibili.com/h5/account-h5/auth/scan-web?key=fixture",
])
async def test_qr_login_only_exposes_account_and_shares_one_private_connection(monkeypatch, tmp_path, qr_url):
    state = host(tmp_path)

    async def request(url, **_kwargs):
        if url.endswith("generate"):
            return {"url": qr_url, "qrcode_key": "fixture"}, {}
        if url.endswith("poll"):
            return {"code": 0}, {"SESSDATA": "fixture-secret", "bili_jct": "fixture-csrf"}
        return {"isLogin": True, "uname": "UP account"}, {}

    calls = []
    original_request = request

    async def observed_request(url, **kwargs):
        calls.append(url)
        return await original_request(url, **kwargs)

    monkeypatch.setattr(auth, "_request", observed_request)
    blocked = await auth.authorize(state, None, True)
    assert blocked["error_reason"] == "transcription_required" and calls == []

    async def ready(_host):
        return {"state": "ready"}

    monkeypatch.setattr(components, "component_status", ready)
    challenge = await auth.authorize(state, None, True)
    assert challenge["state"] == "authorizing"
    calls.clear()
    current = await auth.authorize(state, {"action": "cancel_install"}, False)
    assert current["state"] == "authorizing" and current["verification_url"] == qr_url
    assert calls == []
    connected = await auth.status(state)
    assert connected["state"] == "authorized" and connected["account"] == "UP account"
    assert "fixture-secret" not in json.dumps(connected)
    assert await auth.verify_connection(state) == "UP account"
    calls.clear()
    current = await auth.authorize(state, {"action": "cancel_install"}, False)
    assert current["state"] == "authorized" and current["account"] == "UP account"
    assert calls == []
    stored = json.loads((tmp_path / "state/bilibili-authorization.json").read_text(encoding="utf-8"))
    assert stored["cookies"]["SESSDATA"] == "fixture-secret"
    assert not list(tmp_path.glob("**/*.yaml"))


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


@pytest.mark.asyncio
async def test_local_resources_verify_cache_and_preserve_active_receipt_on_bad_import(monkeypatch, tmp_path):
    import hashlib
    import zipfile

    async def unexpected_verification(_state):
        pytest.fail('resource commands must not verify the Bilibili account')

    monkeypatch.setattr(auth, 'verify_connection', unexpected_verification)
    monkeypatch.setattr('jiuwenswarm.common.asr_client._find_ffmpeg', lambda: 'owned-ffmpeg')
    bundle = tmp_path / 'bundle/bilibili-transcription'
    bundle.mkdir(parents=True)
    model_bytes = b'fixture-multilingual-model'
    model = {'filename': 'ggml-tiny.bin', 'size': len(model_bytes),
             'sha256': hashlib.sha256(model_bytes).hexdigest(), 'urls': []}
    (bundle / model['filename']).write_bytes(model_bytes)
    wheel_path = bundle / 'fixture.whl'
    with zipfile.ZipFile(wheel_path, 'w') as archive:
        archive.writestr('fixture.data/platlib/runtime.dll', b'native')
    runtime = {'filename': wheel_path.name, 'size': wheel_path.stat().st_size,
               'sha256': hashlib.sha256(wheel_path.read_bytes()).hexdigest(), 'urls': []}
    monkeypatch.setattr(components, 'manifest', lambda: {'engine': 'fixture-cpu', 'model': model, 'runtimes': [runtime]})
    monkeypatch.setattr(components, 'runtime_artifact', lambda: runtime)
    monkeypatch.setattr(components, '_RESOURCE_DIR', bundle.parent)
    checked = []

    async def check(resources, _folder, **_kwargs):
        assert Path(resources['model']).read_bytes() == model_bytes
        assert (Path(resources['native']) / 'runtime.dll').read_bytes() == b'native'
        checked.append(resources)
        return ''

    from pathlib import Path
    monkeypatch.setattr(components, 'run_worker', check)
    state = host(tmp_path / 'pcs')
    await components.command(state, {'action': 'install'})
    await state["install_task"]
    assert (await components.component_status(state))['state'] == 'ready'
    assert len(checked) == 1
    receipt = (components.resource_root(state["home"]) / 'local.json').read_bytes()
    await components.command(state, {'action': 'install'})
    assert len(checked) == 1
    corrupt = tmp_path / 'corrupt.bin'
    corrupt.write_bytes(b'x' * len(model_bytes))
    await components._install(state, imported=corrupt)
    assert state["install_progress"]['reason'] == 'checksum_mismatch'
    assert (components.resource_root(state["home"]) / 'local.json').read_bytes() == receipt
    assert audio.configuration_key(home=state["home"]).startswith('fixture-cpu:')
    with monkeypatch.context() as guard:
        guard.setattr(components, 'selected', lambda _home: pytest.fail('synchronous fingerprint must not read disk'))
        guard.setattr(components, 'installed', lambda _home: pytest.fail('synchronous fingerprint must not read disk'))
        assert audio.configuration_key(home=state["home"]).startswith('fixture-cpu:')

    offline = host(tmp_path / 'offline')
    await auth.authorize(offline, {'action': 'import_begin'}, False)
    upload_id = offline["import"]['id']
    with pytest.raises(ValueError, match='credentials_invalid'):
        await components.command(offline, {'action': 'import_chunk', 'import_id': 'stale', 'offset': '0', 'data': ''})
    import base64

    await auth.authorize(offline, {'action': 'import_chunk', 'import_id': upload_id, 'offset': '0',
                                   'data': base64.b64encode(model_bytes).decode('ascii')}, False)
    await auth.authorize(offline, {'action': 'import_finish', 'import_id': upload_id}, False)
    await offline["install_task"]
    assert (await components.component_status(offline))['state'] == 'ready'
    assert not list(components.resource_root(offline["home"]).glob('import-*.part'))
    resources = components.installed(offline["home"])
    Path(resources['model']).unlink()
    assert (await components.component_status(offline))['state'] == 'not_installed'
    assert (await components.component_status(offline))['local_selected'] is True
    assert audio.configuration_key(home=offline["home"]) == ''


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


@pytest.mark.asyncio
async def test_selected_local_failure_never_sends_audio_to_external_service(monkeypatch, tmp_path):
    monkeypatch.setattr(components, 'cached_selection', lambda _home: (True, None))
    monkeypatch.setattr(components, 'installed', lambda _home: None)
    monkeypatch.setattr(audio, '_find_ffmpeg', lambda: 'owned-ffmpeg')
    monkeypatch.setattr(audio, 'asr_model_config', lambda: pytest.fail('local mode must not resolve external ASR'))
    with pytest.raises(ValueError, match='transcription_not_ready'):
        await audio.transcribe_segment(tmp_path / 'audio', 0, 30, home=tmp_path)
    assert audio.configuration_key(home=tmp_path) == ''


@pytest.mark.asyncio
async def test_host_without_bilibili_core_preserves_the_upgrade_response(monkeypatch, tmp_path):
    import sys
    from jiuwenswarm.server.personal_context.host_api import PersonalContextHostAPI

    monkeypatch.setitem(sys.modules, 'openjiuwen.harness.personal_context.fetch.bilibili_api', None)
    state = SimpleNamespace(_bilibili_state=host(tmp_path), _personal_context=SimpleNamespace())
    result = await PersonalContextHostAPI.get_authorization_status(state, 'bilibili')
    assert result['error_reason'] == 'core_upgrade_required'
    assert result['connection_exists'] is False
