"""Append checkout mounts and encodes only binds the request adds."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

from jiuwenbox.models.policy import BindMount, SecurityPolicy
from jiuwenbox.server.runtime.warm_pool import WarmPool, added_mounts
from jiuwenbox.supervisor.landlock import encode_landlock_payload


def _spec(src: str, dst: str, ro: bool = False) -> dict:
    return {"src": src, "dst": dst, "ro": ro}


def test_added_mounts_keeps_only_the_new_child() -> None:
    template = [_spec("/usr", "/usr", ro=True), _spec("/app", "/app")]
    request = [
        *template,
        _spec("/app/src", "/app/src"),
    ]
    assert added_mounts(template, request) == [_spec("/app/src", "/app/src")]


def test_added_mounts_rejects_a_mount_that_covers_an_existing_path() -> None:
    template = [_spec("/usr", "/usr", ro=True), _spec("/app/src", "/app/src")]
    request = [*template, _spec("/app", "/app")]
    assert added_mounts(template, request) is None
    assert added_mounts(template, [*template, _spec("/", "/")]) is None


def test_added_mounts_rejects_a_removed_or_replaced_template_mount() -> None:
    template = [_spec("/usr", "/usr", ro=True)]
    assert added_mounts(template, []) is None
    assert added_mounts(template, [_spec("/opt", "/usr", ro=True)]) is None


def test_append_checkout_encodes_only_the_added_bind(tmp_path) -> None:
    host = tmp_path / "src"
    host.mkdir()
    template = SecurityPolicy()
    request = template.model_copy(deep=True)
    request.filesystem_policy.bind_mounts.append(
        BindMount(host_path=str(host), sandbox_path="/app/src", mode="rw"),
    )
    pool = WarmPool(runtime=SimpleNamespace(), template=template, size=0)

    delta = pool.checkout_mounts(request, [], "append")
    assert delta is not None
    specs, payload = delta
    assert specs == [_spec(str(host), "/app/src")]

    decoded = json.loads(base64.urlsafe_b64decode(payload.encode()))
    template_rules = json.loads(
        base64.urlsafe_b64decode(encode_landlock_payload(template).encode()),
    )
    assert "/app/src" in decoded["read_write"]
    assert template_rules["read_only"] == decoded["read_only"]
    assert "/app/src" not in template_rules["read_write"]
    assert pool.checkout_mounts(request, [], "override") is None
