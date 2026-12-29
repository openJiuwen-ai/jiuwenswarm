"""Host-owned, single-subscriber recommendation before binding the execution model."""

from __future__ import annotations

import asyncio
import secrets
from contextvars import ContextVar
from dataclasses import dataclass

from openjiuwen.core.events import Event, SessionContext

PACKAGE = "model-routing"
EVENT = "model.before_bind"
SUBSCRIPTION = "__model_before_bind_subscription__"
_current = ContextVar("model_before_bind_tx", default=None)


@dataclass(frozen=True, slots=True)
class Candidate:
    """Private catalog identity. Never export revisions or credentials."""
    model_id: str
    model_name: str
    provider: str
    window: int | None
    revision: str


@dataclass(frozen=True, slots=True)
class ModelBeforeBindInput:
    input_text: str
    baseline_model_id: str
    thinking_type: str | None
    reasoning_effort: str | None
    remaining_ms: int
    purpose: str = "main"
    enable_routing: bool = True
    input_status: str = "complete"
    has_images: bool = False
    schema_version: int = 1


def subscription(runtime, bus):
    """Only one subscription from the currently published agentserver package."""
    record = runtime.get_active(PACKAGE)
    if record is None or record.domain != "agentserver":
        return None
    token = bus.model_subscription(runtime.published_handlers(PACKAGE))
    return (record.generation, token) if token else None


class Recommendation:
    def __init__(self, runtime, snapshot, session, baseline, catalog, text, reasoning, purpose="main"):
        self.runtime = runtime
        self.snapshot = snapshot
        self.session = session
        self.baseline = baseline
        self.catalog = catalog
        self.text = text
        self.reasoning = reasoning
        self.purpose = purpose
        self.target = self.proposal_id = self.owner = None
        self.finished = self.invalid = self.open = False
        self.bus = self.request = None
        self.deadline = 0.0

    def live(self):
        return subscription(self.runtime, self.bus) == self.snapshot

    def active(self):
        return (self.open and self.owner is asyncio.current_task() and not self.invalid
                and asyncio.get_running_loop().time() < self.deadline and self.live())

    def stage(self, ops, model_id, reason):
        metadata = ops.package_metadata
        if not (self.active() and not self.finished and metadata and metadata.package_id == PACKAGE
                and self.runtime.is_active_invocation(ops)
                and self.runtime.invocation_generation(ops) == self.snapshot[0]
                and ops.session_context and ops.session_context.session_id == self.session):
            return {"status": "rejected", "reason": "inactive"}
        if reason != "complex_task" or not isinstance(model_id, str) or not model_id.strip():
            self.invalid = True
            return {"status": "rejected", "reason": "invalid_argument"}
        matches = [item for item in self.catalog() if item.model_id == model_id]
        conflict = self.target is not None and self.target not in matches
        if len(matches) != 1 or model_id == self.baseline.model_id or conflict:
            self.invalid = True
            return {"status": "rejected", "reason": "unavailable"}
        status = "duplicate" if self.target else "staged"
        self.target = matches[0]
        self.proposal_id = self.proposal_id or secrets.token_hex(16)
        return {"status": status, "proposal_id": self.proposal_id}

    async def resolve(self, bus, timeout):
        self.bus = bus
        if self.owner is not None or timeout <= 0 or not self.live():
            return None
        self.deadline = asyncio.get_running_loop().time() + timeout
        self.request = ModelBeforeBindInput(
            self.text, self.baseline.model_id, self.reasoning.get("thinking_type"),
            self.reasoning.get("effort") or None, int(timeout * 1000), self.purpose,
        )

        async def dispatch():
            self.owner = asyncio.current_task()
            token = _current.set(self)
            self.open = True
            try:
                result = await bus.trigger(
                    Event(EVENT, self.request), SessionContext(self.session), trigger_context=self,
                )
                acknowledged = valid_output(result) and result.get("status") == "ack"
                if self.target and acknowledged and self.target in self.catalog():
                    return self.target
                return None
            finally:
                self.open = False
                _current.reset(token)

        return await asyncio.wait_for(dispatch(), timeout)


def current_transaction():
    return _current.get()


def valid_input(value):
    tx = _current.get()
    return tx is not None and tx.active() and value is tx.request


def valid_output(value):
    tx = _current.get()
    return bool(tx and tx.active() and tx.finished and (
        value == {"status": "default"}
        or tx.proposal_id and value == {"status": "ack", "proposal_id": tx.proposal_id}
    ))


def match_before_bind(value, pattern):
    return valid_input(value) and pattern.get(SUBSCRIPTION) == _current.get().snapshot[1]


def register_model_before_bind_event(bus):
    from jiuwenswarm.extensions_v2.event_handlers.model_before_bind import model_before_bind_core

    bus.register_event_type(
        EVENT, match_before_bind, model_before_bind_core,
        input_validator=valid_input, output_validator=valid_output,
    )
