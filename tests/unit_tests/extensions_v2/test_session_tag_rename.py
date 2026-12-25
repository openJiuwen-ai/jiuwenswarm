# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Basic rename policy and missing-label behavior."""

import json

from .test_session_tags import host, storage, _command, _disk, _example, _install


def _seed(storage, labels):
    storage.path.write_text(json.dumps({**storage.original, "tags": labels}, ensure_ascii=False), encoding="utf-8")


async def test_policy_can_adjust_the_new_name(host):
    _seed(host.store, ["old", "other"])
    await _example(host)
    await _install(host, change='return await next_handler(Event(event.event_type, {**event.event_input, "new_tag": "canonical"}))')
    assert await _command(host, "rename old requested") == {"tags": ["canonical", "other"], "changed": True}
    assert _disk(host.store)["tags"] == ["canonical", "other"]


async def test_missing_source_returns_error_without_changing_tags(host):
    _seed(host.store, ["old", "keep"])
    await _example(host)
    assert await _command(host, "rename missing new") == {"error": "TAG_NOT_FOUND"}
    assert _disk(host.store) == {**host.store.original, "tags": ["old", "keep"]}
