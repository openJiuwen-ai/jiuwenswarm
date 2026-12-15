# pylint: disable=protected-access
"""Create admission stays on the event loop and off the policy file."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuwenbox.models.policy import SecurityPolicy
from jiuwenbox.models.sandbox import PolicyMode, SandboxPhase, SandboxRef, SandboxSpec
from jiuwenbox.server.policy_engine import PolicyEngine
from jiuwenbox.server.runtime.process import ProcessRuntime
from jiuwenbox.server.sandbox_manager import SandboxManager, create_concurrency


def test_create_concurrency_defaults_to_sixteen(monkeypatch) -> None:
    monkeypatch.delenv("JIUWENBOX_CREATE_CONCURRENCY", raising=False)
    assert create_concurrency() == 16


@pytest.mark.asyncio
async def test_create_gate_runs_one_checkout_when_limit_is_one(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("JIUWENBOX_CREATE_CONCURRENCY", "1")
    active = {"n": 0, "max": 0}
    lock = threading.Lock()

    def checkout(*_args, **_kwargs) -> int:
        with lock:
            active["n"] += 1
            active["max"] = max(active["max"], active["n"])
        time.sleep(0.05)
        with lock:
            active["n"] -= 1
        return 4

    manager = SandboxManager(
        runtime=SimpleNamespace(create_blocking=checkout),
        audit_logger=Mock(),
        state_dir=tmp_path,
    )
    monkeypatch.setattr(manager.policy_engine, "write_sandbox_policy", lambda *_args, **_kwargs: tmp_path / "policy")
    await asyncio.gather(
        manager.create_sandbox(SandboxSpec(sandbox_id="gate-a")),
        manager.create_sandbox(SandboxSpec(sandbox_id="gate-b")),
    )
    assert active["max"] == 1


@pytest.mark.asyncio
async def test_ready_sandbox_persists_policy_after_checkout(monkeypatch, tmp_path) -> None:
    order: list[str] = []

    def checkout(*_args, **kwargs) -> int:
        order.append("checkout")
        assert isinstance(kwargs.get("policy"), SecurityPolicy) or (
            len(_args) >= 6 and isinstance(_args[5], SecurityPolicy)
        )
        return 8

    manager = SandboxManager(
        runtime=SimpleNamespace(create_blocking=checkout),
        audit_logger=Mock(),
        state_dir=tmp_path,
    )

    def write(sandbox_id: str, _policy: SecurityPolicy):
        order.append("policy")
        path = tmp_path / f"{sandbox_id}.yaml"
        path.write_text("name: test\n", encoding="utf-8")
        return path

    monkeypatch.setattr(manager.policy_engine, "write_sandbox_policy", write)
    ref = await manager.create_sandbox(SandboxSpec(sandbox_id="persist-1"))
    assert ref.phase == "ready"
    assert order == ["checkout"]
    await asyncio.gather(*manager._persist_tasks)
    assert order == ["checkout", "policy"]
    saved = (tmp_path / "persist-1.json").read_text(encoding="utf-8")
    assert '"ready"' in saved or "ready" in saved


@pytest.mark.asyncio
async def test_lite_create_reads_a_policy_file_written_first(tmp_path) -> None:
    seen: dict[str, object] = {}

    async def create(**kwargs):
        path = kwargs["policy_path"]
        seen["exists"] = path.is_file()
        seen["text"] = path.read_text(encoding="utf-8")
        return 3

    manager = SandboxManager(
        runtime=SimpleNamespace(),
        policy_engine=PolicyEngine(policies_dir=tmp_path / "policies"),
        audit_logger=Mock(),
        state_dir=tmp_path,
    )
    manager._lite = SimpleNamespace(create=create)
    ref = await manager.create_sandbox(SandboxSpec(sandbox_id="lite-1", sandbox_runtime="lite"))
    assert ref.phase == "ready"
    assert seen["exists"] is True
    assert isinstance(seen["text"], str) and seen["text"].strip()


@pytest.mark.asyncio
async def test_conch_create_reads_a_policy_file_written_first(tmp_path) -> None:
    seen: dict[str, bool] = {}

    async def create(**kwargs):
        seen["exists"] = kwargs["policy_path"].is_file()
        return None

    manager = SandboxManager(
        runtime=SimpleNamespace(),
        policy_engine=PolicyEngine(policies_dir=tmp_path / "policies"),
        audit_logger=Mock(),
        state_dir=tmp_path,
    )
    manager._conch_runtime = SimpleNamespace(create=create)
    ref = await manager.create_sandbox(SandboxSpec(sandbox_id="conch-1", sandbox_runtime="conch"))
    assert ref.phase == "ready"
    assert seen["exists"] is True


def test_resolved_policy_cache_forgets_the_oldest_and_a_new_default(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "jiuwenbox.server.sandbox_manager._RESOLVED_POLICY_CACHE_LIMIT",
        2,
    )
    manager = SandboxManager(runtime=SimpleNamespace(), audit_logger=Mock(), state_dir=tmp_path)
    calls = {"n": 0}
    real = manager.policy_engine.merge_policy

    def merge(base, extra):
        calls["n"] += 1
        return real(base, extra)

    monkeypatch.setattr(manager.policy_engine, "merge_policy", merge)
    for name in ("a", "b", "c"):
        manager._resolve_effective_policy({"name": name}, PolicyMode.APPEND)
    assert len(manager._resolved_policy_cache) == 2
    assert calls["n"] == 3
    manager._resolve_effective_policy({"name": "c"}, PolicyMode.APPEND)
    assert calls["n"] == 3
    manager._resolve_effective_policy({"name": "a"}, PolicyMode.APPEND)
    assert calls["n"] == 4

    manager._replace_default_policy(manager.policy.model_copy(deep=True))
    assert manager._resolved_policy_cache == {}
    assert manager._policy_epoch == 2


def test_identical_policy_bodies_merge_once(monkeypatch, tmp_path) -> None:
    manager = SandboxManager(runtime=SimpleNamespace(), audit_logger=Mock(), state_dir=tmp_path)
    calls = {"n": 0}
    real = manager.policy_engine.merge_policy

    def merge(base, extra):
        calls["n"] += 1
        return real(base, extra)

    monkeypatch.setattr(manager.policy_engine, "merge_policy", merge)
    body = {"name": "cached-merge"}
    first = manager._resolve_effective_policy(body, PolicyMode.APPEND)
    second = manager._resolve_effective_policy(dict(body), PolicyMode.APPEND)
    assert calls["n"] == 1
    assert first.name == second.name == "cached-merge"
    assert first is not second


def test_create_blocking_skips_policy_file_when_given_object(monkeypatch) -> None:
    runtime = ProcessRuntime()

    def fail_read(_path):
        raise AssertionError("policy file was read")

    monkeypatch.setattr(runtime, "_load_policy", fail_read)
    monkeypatch.setattr(runtime, "_try_warm_adopt_blocking", lambda *_args, **_kwargs: 9)
    assert runtime.create_blocking("sb-mem", None, policy=SecurityPolicy()) == 9


def test_persist_does_not_rewrite_a_sandbox_that_already_stopped(tmp_path) -> None:
    manager = SandboxManager(runtime=SimpleNamespace(), audit_logger=Mock(), state_dir=tmp_path)

    def _policy_path(*_args, **_kwargs):
        del _args, _kwargs
        return tmp_path / "policy"

    manager.policy_engine.write_sandbox_policy = _policy_path
    ref = SandboxRef(id="stopped-1", phase=SandboxPhase.STOPPED)
    manager._sandboxes[ref.id] = ref
    manager._persist_created_sandbox(ref.id, SecurityPolicy())
    assert not (tmp_path / "stopped-1.json").exists()
