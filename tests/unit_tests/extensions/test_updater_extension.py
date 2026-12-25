from __future__ import annotations

from typing import Any

import pytest

from jiuwenswarm.extensions.updater.extension import (
    UpdaterApplicationPlugin,
    register_extensions,
)
from jiuwenswarm.gateway.channel_manager.web import updater_handlers


class _Registry:
    def __init__(self) -> None:
        self.plugins = []

    def register_application_plugin(self, plugin: Any) -> None:
        self.plugins.append(plugin)


class _Channel:
    def __init__(self) -> None:
        self.methods: dict[str, Any] = {}
        self.responses: list[dict[str, Any]] = []

    def register_method(self, name: str, handler: Any) -> None:
        self.methods[name] = handler

    async def send_response(self, ws: Any, req_id: str, **payload: Any) -> None:
        del ws
        self.responses.append({"id": req_id, **payload})


class _FakeUpdaterService:
    def get_runtime_config(self) -> dict[str, Any]:
        return {"release_api_type": "gitcode", "release_api_url": ""}


async def test_register_extensions_adds_updater_application_plugin() -> None:
    registry = _Registry()

    extensions = await register_extensions(registry)

    assert registry.plugins == extensions
    assert isinstance(extensions[0], UpdaterApplicationPlugin)


def test_bind_web_channel_registers_updater_methods() -> None:
    channel = _Channel()

    UpdaterApplicationPlugin().bind_web_channel(channel, services=None)

    assert set(channel.methods) == {
        "updater.get_status",
        "updater.check",
        "updater.download",
        "updater.upgrade",
        "updater.get_conf",
        "updater.reset_source",
        "updater.set_conf",
    }


@pytest.mark.asyncio
async def test_updater_reset_source_restores_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    channel = _Channel()
    updater_handlers.register_updater_handlers(channel, service=_FakeUpdaterService())
    monkeypatch.setattr(
        updater_handlers,
        "update_updater_in_config",
        lambda updates: captured.update(updates),
    )

    await channel.methods["updater.reset_source"](object(), "req-reset", {}, "sess-1")

    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"release_api_type": "gitcode", "release_api_url": ""}
    assert captured == updater_handlers.DEFAULT_SOURCE_CONFIG


@pytest.mark.asyncio
async def test_updater_set_conf_rejects_non_integer_timeout() -> None:
    channel = _Channel()
    updater_handlers.register_updater_handlers(channel, service=_FakeUpdaterService())

    await channel.methods["updater.set_conf"](
        object(), "req-conf", {"timeout_seconds": "bad"}, "sess-1"
    )

    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"desktop_release_api_type": "GitHub"}, "github"),
        ({"release_api_type": "gitcode"}, "gitcode"),
    ],
)
async def test_updater_set_conf_maps_desktop_release_api_type(
    monkeypatch: pytest.MonkeyPatch, params: dict[str, Any], expected: str
) -> None:
    captured: dict[str, Any] = {}
    channel = _Channel()
    updater_handlers.register_updater_handlers(channel, service=_FakeUpdaterService())
    monkeypatch.setattr(
        updater_handlers,
        "update_updater_in_config",
        lambda updates: captured.update(updates),
    )

    await channel.methods["updater.set_conf"](object(), "req-conf", params, "sess-1")

    assert channel.responses[-1]["ok"] is True
    assert captured == {"desktop_release_api_type": expected}


@pytest.mark.asyncio
async def test_updater_set_conf_rejects_unknown_release_api_type() -> None:
    channel = _Channel()
    updater_handlers.register_updater_handlers(channel, service=_FakeUpdaterService())

    await channel.methods["updater.set_conf"](
        object(), "req-conf", {"desktop_release_api_type": "pypi"}, "sess-1"
    )

    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_updater_handler_exception_returns_internal_error() -> None:
    class _BrokenUpdaterService(_FakeUpdaterService):
        def get_status(self) -> dict[str, Any]:
            raise RuntimeError("status failed")

    channel = _Channel()
    updater_handlers.register_updater_handlers(channel, service=_BrokenUpdaterService())

    await channel.methods["updater.get_status"](object(), "req-status", {}, "sess-1")

    assert channel.responses[-1]["ok"] is False
    assert channel.responses[-1]["error"] == "status failed"
    assert channel.responses[-1]["code"] == "INTERNAL_ERROR"
