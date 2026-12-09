"""End-to-end sandbox creation latency against a running jiuwenbox server.

Each sample times ``POST /api/v1/sandboxes`` until the sandbox is ``ready``.
The server returns only after runtime startup, so this includes provisioning.
If the response is still ``provisioning``, the test polls ``GET`` until ready
or the ready timeout elapses. Delete time is not part of ``create_ms``.

Sample count for the sequential run reuses the performance suite knob:

- ``JIUWENBOX_PERF_LOOP``: sequential create/delete iterations (default 8)

The concurrent run always measures these widths, in order:
1, 16, 32, 48, 64, 80, 96, 100. After each width the sandboxes are deleted
and the test waits so the warm pool can park replacements before the next
width.

``JIUWENBOX_PERF_SANDBOX_RUNTIME`` selects the create body. ``process`` (default)
appends user and group ``app`` and read-write binds of ``/app/docker`` and ``/app/src``
onto the server default policy, and each create sends a new stdout/stderr pair
under ``JIUWENBOX_RUNTIME_LOG_DIR``. ``conch`` requires ``JIUWENBOX_CONCH_TEMPLATE_NAME``
and skips otherwise.
"""

from __future__ import annotations

import asyncio
import logging
import os
import statistics
import time
from dataclasses import dataclass

import pytest

from tests.performance.conftest import (
    open_dedicated_perf_client,
    process_create_body,
    random_stdio_paths,
)

pytestmark = [pytest.mark.performance, pytest.mark.slow, pytest.mark.asyncio]

logger = logging.getLogger(__name__)

_READY_TIMEOUT_SECONDS = 180.0
_POLL_INTERVAL_SECONDS = 0.05
# Fixed widths for one ``tests/test.sh performance`` run.
_CREATE_CONCURRENCY_LEVELS = (1, 16, 32, 48, 64, 80, 96, 100)
# Parked slots are spent by the burst and refilled afterwards. The next width
# waits this long so it is not measured against an empty pool.
_POOL_SETTLE_SECONDS = 20.0


@dataclass(frozen=True)
class CreateSample:
    index: int
    sandbox_id: str
    create_ms: float


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    rank = (len(ordered) - 1) * percentile
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[high] * weight


def _create_payload() -> dict:
    runtime = os.environ.get("JIUWENBOX_PERF_SANDBOX_RUNTIME", "process").strip().lower()
    if runtime in {"", "process", "bwrap"}:
        return process_create_body()
    if runtime != "conch":
        pytest.fail(
            "JIUWENBOX_PERF_SANDBOX_RUNTIME must be 'process' or 'conch', "
            f"got {runtime!r}"
        )
    template_name = (os.environ.get("JIUWENBOX_CONCH_TEMPLATE_NAME") or "").strip()
    if not template_name:
        pytest.skip(
            "Set JIUWENBOX_CONCH_TEMPLATE_NAME to measure Conch sandbox create latency"
        )
    return {
        "sandbox_runtime": "conch",
        "policy_mode": "append",
        "policy": {"conch": {"template_name": template_name}},
    }


def _runtime_label(payload: dict) -> str:
    return str(payload.get("sandbox_runtime") or "process")


def _log_summary(
    name: str,
    samples: list[CreateSample],
    elapsed_s: float,
    *,
    runtime: str,
    warmup_ms: float | None,
    concurrency: int | None = None,
) -> None:
    totals = [sample.create_ms for sample in samples]
    warmup_text = "n/a" if warmup_ms is None else f"{warmup_ms:.3f}"
    concurrency_text = "" if concurrency is None else f"  concurrency={concurrency}"
    logger.info(
        "[jiuwenbox-perf] %s\n"
        "  runtime=%s%s  samples=%s  elapsed=%ss  warmup_ms=%s\n"
        "  create_ms: min=%.3f  avg=%.3f  p50=%.3f  p95=%.3f  max=%.3f",
        name,
        runtime,
        concurrency_text,
        len(samples),
        round(elapsed_s, 3),
        warmup_text,
        min(totals),
        statistics.fmean(totals),
        _percentile(totals, 0.50),
        _percentile(totals, 0.95),
        max(totals),
    )


async def _wait_until_ready(client, sandbox_id: str, phase: str) -> None:
    deadline = time.perf_counter() + _READY_TIMEOUT_SECONDS
    while phase != "ready":
        assert phase != "error", f"sandbox {sandbox_id} entered error during create"
        assert time.perf_counter() < deadline, (
            f"sandbox {sandbox_id} was not ready within {_READY_TIMEOUT_SECONDS}s"
        )
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        status = await client.get(f"/api/v1/sandboxes/{sandbox_id}")
        assert status.status_code == 200, status.text
        phase = status.json().get("phase")


async def _create_ready_sandbox(client, payload: dict, index: int) -> CreateSample:
    body = dict(payload)
    if body.get("sandbox_runtime") != "conch":
        body.update(random_stdio_paths())
    started = time.perf_counter()
    response = await client.post("/api/v1/sandboxes", json=body)
    assert response.status_code == 201, response.text
    body = response.json()
    sandbox_id = body["id"]
    await _wait_until_ready(client, sandbox_id, body.get("phase"))
    create_ms = (time.perf_counter() - started) * 1000
    return CreateSample(index=index, sandbox_id=sandbox_id, create_ms=create_ms)


async def _delete_sandbox(client, sandbox_id: str) -> None:
    response = await client.delete(f"/api/v1/sandboxes/{sandbox_id}")
    assert response.status_code in (200, 202, 204, 404), response.text


async def test_sandbox_create_latency_sequential(perf_client, perf_loop):
    """Create one sandbox at a time and record create-to-ready latency."""
    payload = _create_payload()
    runtime = _runtime_label(payload)

    warmup = await _create_ready_sandbox(perf_client, payload, -1)
    await _delete_sandbox(perf_client, warmup.sandbox_id)

    started = time.perf_counter()
    samples: list[CreateSample] = []
    try:
        for index in range(perf_loop):
            sample = await _create_ready_sandbox(perf_client, payload, index)
            samples.append(sample)
            await _delete_sandbox(perf_client, sample.sandbox_id)
        elapsed_s = time.perf_counter() - started
    finally:
        await perf_client.cleanup_sandboxes()

    assert len(samples) == perf_loop
    _log_summary(
        "sandbox_create_latency_sequential",
        samples,
        elapsed_s,
        runtime=runtime,
        warmup_ms=warmup.create_ms,
    )


@pytest.mark.parametrize("concurrency", _CREATE_CONCURRENCY_LEVELS)
async def test_sandbox_create_latency_concurrent(server_endpoint, concurrency: int):
    """Create several sandboxes together and record each create-to-ready latency.

    Each create already has its own connection before the timer starts, so the
    POST is not waiting to dial and is not held behind another response.
    Sandboxes are deleted only after every sample has been recorded.
    """
    payload = _create_payload()
    runtime = _runtime_label(payload)
    clients = [open_dedicated_perf_client(server_endpoint) for _ in range(concurrency)]
    try:
        # One request per connection, answered by the router, so the POST reuses
        # an idle socket. Done before the timer, and not in parallel, so the
        # router is idle when the creates start.
        for client in clients:
            primed = await client.get("/openapi.json")
            assert primed.status_code == 200, primed.text
        started = time.perf_counter()
        samples = list(
            await asyncio.gather(
                *(
                    _create_ready_sandbox(clients[index], payload, index)
                    for index in range(concurrency)
                ),
            ),
        )
        elapsed_s = time.perf_counter() - started
    finally:
        await asyncio.gather(*(client.cleanup_sandboxes() for client in clients))
        await asyncio.gather(*(client.aclose() for client in clients))

    assert len(samples) == concurrency
    _log_summary(
        "sandbox_create_latency_concurrent",
        samples,
        elapsed_s,
        runtime=runtime,
        warmup_ms=None,
        concurrency=concurrency,
    )
    if concurrency != _CREATE_CONCURRENCY_LEVELS[-1]:
        await asyncio.sleep(_POOL_SETTLE_SECONDS)
