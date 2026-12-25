from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.server.runtime.agent_adapter import interface_deep, interface_flash


def test_deep_adapter_has_no_web_factory_hook() -> None:
    # 方案 A：interface_deep.py 不允许改动，DeepAdapter 不引入 _build_web_tools
    # hook；web 工具段在 _get_tool_cards 内联 build_jiuwen_harness_named_web_tools。
    # Flash 子类整方法覆盖 _get_tool_cards 并自带 _build_web_tools 注入 web_flash。
    assert not hasattr(interface_deep.JiuWenSwarmDeepAdapter, "_build_web_tools")
    assert hasattr(interface_flash.JiuwenSwarmFlashAdapter, "_build_web_tools")


def test_flash_web_factory_exposes_only_web_flash(monkeypatch) -> None:
    from jiuwenswarm.agents.harness.flash.tools import web_flash

    sentinel = object()
    monkeypatch.setattr(web_flash, "build_web_flash_tool", lambda **_kwargs: sentinel)
    adapter = object.__new__(interface_flash.JiuwenSwarmFlashAdapter)
    adapter._resolve_runtime_language = lambda: "cn"

    assert adapter._build_web_tools("flash-agent", cache="cache") == [sentinel]


def test_flash_does_not_build_or_start_cron_tools() -> None:
    adapter = object.__new__(interface_flash.JiuwenSwarmFlashAdapter)
    assert adapter._build_cron_tools() == []
    assert "cron_create_job" in interface_deep._CRON_TOOL_NAMES
    assert "cron_flash" not in interface_deep._CRON_TOOL_NAMES


def test_flash_progressive_tools_replace_deep_web_and_cron(monkeypatch) -> None:
    captured = {}

    def _build(_self, config):
        captured.update(config)
        return "rail"

    monkeypatch.setattr(interface_deep.JiuWenSwarmDeepAdapter, "_build_progressive_tool_rail", _build)
    adapter = object.__new__(interface_flash.JiuwenSwarmFlashAdapter)
    result = adapter._build_progressive_tool_rail({
        "tool_lazy_load": {
            "enabled": True,
            "eager_tools": [
                "bash",
                "web_search",
                "fetch_webpage",
                "cron_create_job",
                "cron_metrics",
            ],
        },
    })

    assert result == "rail"
    eager = captured["tool_lazy_load"]["eager_tools"]
    assert eager == ["bash", "cron_metrics", "web_flash"]


def test_flash_sessions_detach_legacy_personal_tools_without_starting_cron():
    removed = []
    adapter = object.__new__(interface_flash.JiuwenSwarmFlashAdapter)
    cards = [SimpleNamespace(name=name) for name in ("todo", "user_todos", "cron_flash", "bash")]
    adapter._instance = SimpleNamespace(ability_manager=SimpleNamespace(list=lambda: cards, remove=removed.append))
    adapter._ensure_cron_tools_registered("officeclaw-session")
    assert removed == ["user_todos", "cron_flash"]
