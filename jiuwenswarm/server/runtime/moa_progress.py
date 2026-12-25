# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Emit transient MoA phase notices without exposing internal model work."""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import contextmanager
import ssl
from typing import Any, AsyncIterator, Iterator, Literal
from uuid import uuid4

import httpx
from openjiuwen.core.foundation.llm.system_one import JevSystemOneClient
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.harness.moa import LlmVerifierProgressScorer

from jiuwenswarm.common.moa_config import (
    DEFAULT_REFERENCE_MAX_TOKENS, DEFAULT_REFERENCE_TIMEOUT, DEFAULT_TRANSIENT_MAX_ATTEMPTS,
    DEFAULT_REFERENCE_TRANSPORT,
    DEFAULT_REFERENCE_FIRST_OUTPUT_TIMEOUT, DEFAULT_REFERENCE_IDLE_TIMEOUT,
    validate_reference_max_tokens, validate_reference_timeout, validate_transient_max_attempts,
    validate_reference_transport,
    validate_reference_first_output_timeout, validate_reference_idle_timeout,
)
from jiuwenswarm.server.runtime.jev_diagnostics import invoke_jev
from jiuwenswarm.server.runtime.reference_diagnostics import invoke_reference


class _ProgressMailbox:
    """Reserve terminal capacity when admitting a start; never block a model."""

    def __init__(self) -> None:
        self.pending: deque[dict[str, str]] = deque()
        self.active: set[str] = set()
        self.changed = asyncio.Event()
        self.closed = False
        self.failed_notices = 0

    def record(self, operation_id: str, phase: str, status: str) -> None:
        if self.closed:
            return
        if status == "started":
            if len(self.pending) + len(self.active) + 2 > 128:
                return
            self.active.add(operation_id)
        elif operation_id not in self.active:
            return
        else:
            self.active.remove(operation_id)
        self.pending.append({"operation_id": operation_id, "phase": phase, "status": status})
        self.changed.set()

    def close(self) -> None:
        self.closed = True
        self.pending.clear()
        self.active.clear()
        self.changed.set()


class MoaProgress:
    """Invocation notices owned by the existing runtime and output consumer."""

    def __init__(self) -> None:
        self.mailbox: _ProgressMailbox | None = None

    def ensure_mailbox(self) -> _ProgressMailbox:
        if self.mailbox is None:
            self.mailbox = _ProgressMailbox()
        return self.mailbox

    open = ensure_mailbox

    def close(self) -> None:
        if self.mailbox is not None:
            self.mailbox.close()
            self.mailbox = None

    async def stream(self, source: AsyncIterator[Any]) -> AsyncIterator[Any]:
        """Merge optional notices without making the runner await their delivery."""
        mailbox = self.ensure_mailbox()
        output: asyncio.Queue[Any] = asyncio.Queue(maxsize=1)
        done = False
        error: BaseException | None = None

        async def read_output() -> None:
            nonlocal done, error
            try:
                async for chunk in source:
                    await output.put(chunk)
                    mailbox.changed.set()
            except BaseException as exc:
                error = exc
            finally:
                done = True
                mailbox.changed.set()

        reader = asyncio.create_task(read_output(), name="moa-output-reader")
        try:
            while True:
                mailbox.changed.clear()
                # Preserve normal output order and give it priority over hints.
                if not output.empty():
                    yield output.get_nowait()
                elif done:
                    if error is not None:
                        raise error
                    return
                elif mailbox.pending:
                    yield OutputSchema(type="chat.moa_status", index=0, payload=mailbox.pending.popleft())
                else:
                    await mailbox.changed.wait()
        finally:
            mailbox.close()
            if self.mailbox is mailbox:
                self.mailbox = None
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


@contextmanager
def _operation(progress: MoaProgress | None, phase: Literal["reference", "verification"]) -> Iterator[str]:
    """Capture the mailbox so a late finish cannot enter a later execution."""
    mailbox = progress.mailbox if progress is not None else None
    operation_id = uuid4().hex

    def record(status: str) -> None:
        if mailbox is None:
            return
        try:
            mailbox.record(operation_id, phase, status)
        except Exception:
            mailbox.failed_notices = min(mailbox.failed_notices + 1, 128)

    status = "completed"
    try:
        record("started")
        yield operation_id
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except BaseException:
        status = "failed"
        raise
    finally:
        record(status)


class ReferenceProgressModel:
    """Preserve reference model configuration while observing consultation calls."""

    def __init__(
        self, model: Any, progress: MoaProgress | None = None, *,
        reference_timeout: float = DEFAULT_REFERENCE_TIMEOUT,
        reference_first_output_timeout: float = DEFAULT_REFERENCE_FIRST_OUTPUT_TIMEOUT,
        reference_idle_timeout: float = DEFAULT_REFERENCE_IDLE_TIMEOUT,
        reference_max_tokens: int = DEFAULT_REFERENCE_MAX_TOKENS,
        transient_max_attempts: int = DEFAULT_TRANSIENT_MAX_ATTEMPTS,
        reference_transport: str = DEFAULT_REFERENCE_TRANSPORT,
        route_id: str | None = None, model_id: str | None = None,
    ) -> None:
        self._model = model
        self._progress = progress
        self._reference_timeout = validate_reference_timeout(reference_timeout)
        self._reference_first_output_timeout = validate_reference_first_output_timeout(reference_first_output_timeout)
        self._reference_idle_timeout = validate_reference_idle_timeout(reference_idle_timeout)
        self._reference_max_tokens = validate_reference_max_tokens(reference_max_tokens)
        self._transient_max_attempts = validate_transient_max_attempts(transient_max_attempts)
        self._reference_transport = validate_reference_transport(reference_transport)
        self._reference_route_id = route_id
        self._reference_model_id = model_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._model, name)

    async def invoke(self, messages: list[Any], *, tools: list[Any] | None = None) -> Any:
        with _operation(self._progress, "reference") as operation_id:
            return await invoke_reference(
                self._model, messages, tools=tools, timeout=self._reference_timeout,
                first_output_timeout=self._reference_first_output_timeout,
                idle_timeout=self._reference_idle_timeout,
                operation_id=operation_id, route_id=self._reference_route_id,
                model_id=self._reference_model_id,
                max_tokens=self._reference_max_tokens, max_attempts=self._transient_max_attempts,
                reference_transport=self._reference_transport,
            )


class _ProgressScore:
    def __init__(self, scorer: Any, progress: MoaProgress | None) -> None:
        self._scorer = scorer
        self._progress = progress

    async def __call__(self, problem: str, steps: tuple[str, ...], n_evaluations: int) -> float:
        with _operation(self._progress, "verification"):
            return await self._scorer(problem, steps, n_evaluations)


class ProgressLlmVerifierScorer(LlmVerifierProgressScorer):
    """Observe one complete verifier checkpoint, including repeated evaluations."""

    progress: MoaProgress | None = None

    def for_invoke(self, problem: str, n_evaluations: int | None = None) -> _ProgressScore:
        return _ProgressScore(super().for_invoke(problem, n_evaluations=n_evaluations), self.progress)


class ProgressJevSystemOneClient(JevSystemOneClient):
    """Keep one product retry budget inside one transient notice."""

    progress: MoaProgress | None = None

    def __init__(
        self, *, api_key: str, api_base: str = "https://api.typesafe.ai", model_name: str = "jev-latest",
        timeout: float = 360.0, retry_backoff: float = 0.5,
        verify_ssl: bool | str | ssl.SSLContext = True, custom_headers: dict[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None, endpoint_path: str = "/v1/systemone",
        transient_max_attempts: int = DEFAULT_TRANSIENT_MAX_ATTEMPTS,
    ) -> None:
        self._transient_max_attempts = validate_transient_max_attempts(transient_max_attempts)
        super().__init__(
            api_key=api_key, api_base=api_base, model_name=model_name, timeout=timeout,
            max_retries=0, retry_backoff=retry_backoff, verify_ssl=verify_ssl,
            custom_headers=custom_headers, http_client=http_client, endpoint_path=endpoint_path,
        )

    async def system_one(
        self,
        state: Any,
        questions: dict[str, Any],
        *,
        model: str | None = None,
        request_timeout: float | None = None,
    ) -> Any:
        with _operation(self.progress, "verification") as operation_id:
            return await invoke_jev(
                super().system_one, state, questions, model=model, request_timeout=request_timeout,
                max_attempts=getattr(self, "_transient_max_attempts", DEFAULT_TRANSIENT_MAX_ATTEMPTS),
                default_timeout=getattr(self, "timeout", 30.0),
                operation_id=operation_id,
            )
