from __future__ import annotations

import importlib.util

from jiuwenswarm.common.schema.message import ReqMethod


def test_personal_context_api_inventory_and_legacy_removal() -> None:
    methods = {
        item.value for item in ReqMethod if item.value.startswith("personal_context.")
    }
    legacy_prefix = "p" + "cs."
    removed_methods = {
        "personal_context.runtime." + "start",
        "personal_context.runtime." + "stop",
        "personal_context.fetch.start_" + "scheduler",
        "personal_context.fetch.stop_" + "scheduler",
    }

    assert len(methods) == 26
    assert methods.isdisjoint(removed_methods)
    assert not any(item.value.startswith(legacy_prefix) for item in ReqMethod)


def test_personal_context_host_contract() -> None:
    from jiuwenswarm.server.personal_context import PersonalContextHostAPI

    legacy_module = ".".join(("jiuwenswarm", "server", "proactive" + "_" + "context"))

    assert PersonalContextHostAPI.__name__ == "PersonalContextHostAPI"
    assert importlib.util.find_spec(legacy_module) is None


