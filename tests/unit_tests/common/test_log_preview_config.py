# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``log_preview`` must honour its config switch on the request path.

``preview_text`` runs inside the event loop (request logging), so it cannot read
configuration synchronously -- that read reaches the sync/async bridge and can
park the loop.  The switch therefore travels through a process snapshot.  These
tests pin that the snapshot is primed from ``config.yaml`` at startup and that a
disabled switch actually redacts user text, including from the loop thread.
"""

from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.common import log_preview


@pytest.fixture(autouse=True)
def _reset_preview(monkeypatch):
    monkeypatch.delenv(log_preview._PREVIEW_ENV_VAR, raising=False)
    log_preview._preview_snapshot = None
    log_preview._preview_initialized = False
    yield
    log_preview._preview_snapshot = None
    log_preview._preview_initialized = False


def _patch_config(monkeypatch, body):
    from jiuwenswarm.gateway.config.logging import access as logging_access

    monkeypatch.setattr(
        logging_access, 'get_logging_config_section_sync', lambda: body, raising=True
    )


def test_startup_priming_reads_config_yaml(monkeypatch) -> None:
    """A personal-edition process has no Repository; priming is the only path."""
    _patch_config(monkeypatch, {'preview_user_content': False})

    log_preview.prime_preview_snapshot_from_config()

    assert log_preview._preview_snapshot is not None
    assert log_preview._preview_snapshot[1] is False


def test_disabled_preview_redacts_inside_event_loop(monkeypatch) -> None:
    """The request path runs in the loop; it must not leak user text."""
    _patch_config(monkeypatch, {'preview_user_content': False})
    log_preview.prime_preview_snapshot_from_config()

    async def _render() -> str:
        # Expire the TTL so the loop-thread branch is actually exercised.
        log_preview._preview_snapshot = (0.0, False)
        return log_preview.preview_text('user secret query')

    rendered = asyncio.run(_render())
    assert rendered == '<17 chars omitted>'


def test_disabled_preview_never_returns_raw_text_after_priming(monkeypatch) -> None:
    _patch_config(monkeypatch, {'preview_user_content': False})
    log_preview.prime_preview_snapshot_from_config()
    assert 'secret' not in log_preview.preview_text('very secret text')


def test_default_allows_preview_when_config_absent(monkeypatch) -> None:
    _patch_config(monkeypatch, {})
    log_preview.prime_preview_snapshot_from_config()
    assert log_preview.preview_text('hello') == 'hello'


def test_env_override_wins_over_config(monkeypatch) -> None:
    _patch_config(monkeypatch, {'preview_user_content': True})
    log_preview.prime_preview_snapshot_from_config()
    monkeypatch.setenv(log_preview._PREVIEW_ENV_VAR, '0')
    assert log_preview.preview_text('secret') == '<6 chars omitted>'


def test_partial_body_does_not_re_enable_preview(monkeypatch) -> None:
    """Enterprise DB rows only carry level fields; they must not reset this."""
    _patch_config(monkeypatch, {'preview_user_content': False})
    log_preview.prime_preview_snapshot_from_config()
    assert log_preview._preview_snapshot[1] is False

    log_preview.refresh_preview_snapshot({'level': 'INFO', 'gateway': 'DEBUG'}, partial=True)
    assert log_preview._preview_snapshot[1] is False


def test_priming_is_noop_inside_event_loop(monkeypatch) -> None:
    """Priming must not read config from the loop thread."""
    calls: list[int] = []

    from jiuwenswarm.gateway.config.logging import access as logging_access

    monkeypatch.setattr(
        logging_access,
        'get_logging_config_section_sync',
        lambda: calls.append(1) or {'preview_user_content': False},
        raising=True,
    )

    async def _prime() -> None:
        log_preview.prime_preview_snapshot_from_config()

    asyncio.run(_prime())
    assert calls == []
