"""Request preparation shared by invoke, stream, Auto Harness and local team members."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from functools import partial

from jiuwenswarm.common.model_errors import ModelSelectionError
from jiuwenswarm.extensions_v2.event_types.model_before_bind import Candidate, Recommendation, subscription
from jiuwenswarm.server.runtime.agent_adapter.routing_settings import allow_routing, relay_thinking

log = logging.getLogger(__name__)

try:
    from openjiuwen.core.single_agent import request_model as core_binding
except ImportError:
    core_binding = None


def _config(owner):
    config = getattr(owner, "_config_base_cache", None)
    if isinstance(config, dict):
        return config
    from jiuwenswarm.common.config import get_config
    return get_config() or {}


def _name(model):
    return getattr(getattr(model, "model_config", None), "model_name", "")


def _catalog(owner):
    from jiuwenswarm.common.model_catalog import ModelCatalog
    from jiuwenswarm.enterprise.edition import is_enterprise

    if is_enterprise():
        factory = owner.routing_factory()
        return ModelCatalog(factory.configuration)
    return ModelCatalog()


def _runtime():
    from jiuwenswarm.extensions_v2.assembly import get_extension_bus, get_extension_manager
    manager = get_extension_manager()
    if manager is None or not manager.registry.is_ready:
        return None
    runtime = manager.registry.runtime
    bus = get_extension_bus()
    snapshot = subscription(runtime, bus) if bus else None
    return (runtime, snapshot, bus) if snapshot else None


def _contains_image(value):
    if isinstance(value, (tuple, list)):
        return any(_contains_image(item) for item in value)
    if not isinstance(value, dict):
        return False
    if value.get("type") in ("image", "image_url", "input_image"):
        return True
    if str(value.get("mime_type") or value.get("mimeType") or "").startswith("image/"):
        return True
    flags = ("images", "_multimodal_image_files", "image_files", "image_url", "image_urls",
             "has_images", "uploaded_images")
    nested = ("files", "attachments", "messages", "content", "query", "uploads", "media_items")
    return any(value.get(k) for k in flags) or any(_contains_image(value.get(key)) for key in nested)


def _text(params, inputs, metadata):
    if any(_contains_image(data) for data in (params, inputs, metadata)):
        return ""
    if params.get("input_status", "complete") != "complete" or params.get("answers"):
        return ""
    query = params.get("query") or inputs.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > 32000:
        return ""
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import extract_permission_user_content
    return extract_permission_user_content(query) or query


def _identity(request, member):
    # Never key decisions by transport attempt or by model name.
    return (getattr(request, "tenant_id", None), getattr(request, "user_id", None),
            request.session_id, request.request_id, member)


def _thinking_intent(config):
    body = config.get("extra_body")
    thinking = body.get("thinking") if isinstance(body, dict) else None
    thinking = thinking if isinstance(thinking, dict) else {}
    mode = {"disabled": "off", "enabled": "on"}.get(thinking.get("type"), config.get("reasoning_level"))
    return {"mode": mode or "default", "thinking_type": thinking.get("type"),
            "effort": config.get("reasoning_effort") or ""}


class Directory:
    """Authorization is repeated against the live catalog, including on cache hits."""

    def __init__(self, owner, request):
        self.owner = owner
        checker = getattr(owner, "_model_selection_can_access", None)
        self.access = partial(checker, request) if callable(checker) else None

    def entries(self):
        from jiuwenswarm.enterprise.edition import is_enterprise
        if self.access is None and is_enterprise():
            return ()
        catalog = _catalog(self.owner)
        entries = []
        for item in catalog.list_public_models():
            key = item["model_id"]
            if not item["enabled"] or (self.access and not self.access("model", key)):
                continue
            entry = catalog.get_model(key)["entry"]
            revision = hashlib.sha256(repr(entry).encode()).hexdigest()
            entries.append(Candidate(key, item["model_name"], item["provider"], item.get("context_window"), revision))
        return tuple(entries)

    def authorized(self, target):
        if self.access and not self.access("model", target.model_id):
            return False
        try:
            entry = _catalog(self.owner).get_model(target.model_id)["entry"]
        except (LookupError, ValueError, ModelSelectionError):
            return False
        return hashlib.sha256(repr(entry).encode()).hexdigest() == target.revision

    def raw(self, candidate):
        return _catalog(self.owner).get_model(candidate.model_id)["entry"].get("model_config_obj") or {}

    def build(self, candidate):
        return self.owner.routing_factory().resolve_selection(
            self.owner, "model:" + candidate.model_id, self.access, catalog=_catalog(self.owner),
        )


@dataclass
class Prepared:
    model: object
    lease: object = None

    def attach(self, inputs):
        return self.lease.attach(inputs) if self.lease else inputs

    def close(self):
        if self.lease:
            self.lease.close()


class Decisions:
    """Bounded, adapter-local selections. No prompts, credentials or clients are retained."""

    def __init__(self):
        self.selected = OrderedDict()
        self.pending = {}
        self.waiters = {}

    async def choose(self, key, select):
        if key in self.selected:
            return self.selected[key]
        task = self.pending.get(key)
        if task is None:
            task = self.pending[key] = asyncio.create_task(select())
        self.waiters[key] = self.waiters.get(key, 0) + 1
        try:
            item = await asyncio.shield(task)
            self.selected.setdefault(key, item)
            if len(self.selected) > 128:
                self.selected.popitem(last=False)
            return self.selected[key]
        finally:
            self.waiters[key] -= 1
            if not self.waiters[key]:
                self.pending.pop(key, None)
                self.waiters.pop(key)
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)


def _decisions(owner):
    cache = getattr(owner, "_routing_decisions", None)
    if not isinstance(cache, Decisions):
        cache = owner._routing_decisions = Decisions()
    return cache


async def prepare_request_model(owner, request, inputs, baseline, *, agent=None, member="", config=None):
    params = request.params if isinstance(request.params, dict) else {}
    config = _config(owner) if config is None else config
    if getattr(request, "channel_id", None) == "acp" or params.get("model_selection") is not None:
        return Prepared(baseline)
    if (str(params.get("model_name", "")).startswith(("model:", "model_group:"))
            or str(getattr(owner, "_last_requested_model_ref", "")).startswith("model_group:")):
        return Prepared(baseline)
    auto = allow_routing(config, params)
    compat = relay_thinking(config)
    # Approval continuations can omit the gear. Reuse a decision only for the same
    # trusted logical task; a fresh manual request still follows the default path.
    previous = getattr(owner, "_routing_decisions", None)
    if not auto and not compat and not isinstance(previous, Decisions):
        return Prepared(baseline)
    if not request.request_id or not request.session_id or not _name(baseline):
        return Prepared(baseline)
    if getattr(owner, "_fixed_model_group_model", lambda: None)() is not None:
        return Prepared(baseline)
    key = _identity(request, member)
    decisions = _decisions(owner)
    resumed = key in decisions.selected
    runtime_info = _runtime() if auto and not resumed else None
    if not (runtime_info or compat or resumed):
        return Prepared(baseline)
    directory = Directory(owner, request)
    models = directory.entries()
    matches = [m for m in models if m.model_name == _name(baseline)]
    if len(matches) != 1:
        # A missing stable ID is not a denial. Unmanaged baselines remain on
        # the host's already resolved path without disclosing the task.
        known = any(item["model_name"] == _name(baseline)
                    for item in _catalog(owner).list_public_models())
        denied = known and directory.access and not matches
        if resumed or denied:
            raise PermissionError("No authorized baseline model")
        return Prepared(baseline)
    base = matches[0]
    raw = directory.raw(base)
    intent = _thinking_intent(raw)
    # An explicit wire-level disable is stronger than a product depth hint.
    if intent["mode"] == "off":
        auto = False
    local_params = {**params, "query": inputs.get("query")} if member else params
    text = _text(local_params, inputs, request.metadata or {}) if auto and not resumed else ""
    if not (text or resumed or compat):
        return Prepared(baseline)

    proposal = None

    async def resolve():
        nonlocal proposal
        if not (runtime_info and text):
            return base
        runtime, snapshot, bus = runtime_info
        tx = Recommendation(
            runtime, snapshot, request.session_id, base, directory.entries, text, intent,
            "member" if member else "main",
        )
        try:
            timeout = float((config.get("model_routing") or {}).get("timeout_seconds", 2))
            deadline = (request.metadata or {}).get("execution_deadline_at")
            if isinstance(deadline, (int, float)) and deadline > 0:
                timeout = min(timeout, deadline - time.time())
            candidate = await tx.resolve(bus, min(timeout, 10))
            if candidate and candidate.model_name != base.model_name and directory.authorized(candidate):
                proposal = tx
                return candidate
        except Exception as exc:
            log.warning("Model recommendation discarded (%s)", type(exc).__name__)
        return base

    selected = await decisions.choose(key, resolve)

    def bind(target):
        if not directory.authorized(target):
            raise PermissionError("Request model is no longer authorized")
        model = baseline if target == base else directory.build(target)
        if _name(model) != target.model_name:
            raise ValueError("Resolved model does not match selection")
        if compat:
            from jiuwenswarm.server.runtime.agent_adapter.relay_thinking import adapt_model
            model = adapt_model(model, directory.raw(target), params.get("thinking"))
        if target != base and not resumed:
            # A coalesced waiter also has to recheck the publishing generation.
            if proposal is not None:
                live = proposal.live()
            else:
                live = runtime_info is not None and _runtime() == runtime_info
            if not live:
                raise PermissionError("Model recommendation expired")
        if agent is None:
            return Prepared(model)
        affinity = getattr(owner, "routing_affinity", lambda model: None)(model)
        binding = core_binding.RequestModelBinding(model, lambda: directory.authorized(target), target.window, affinity)
        return Prepared(model, core_binding.RequestModelLease(agent, binding))

    try:
        return bind(selected)
    except Exception:
        if resumed or selected == base or base not in directory.entries():
            raise
        decisions.selected[key] = base
        return bind(base)


async def apply_request_model(owner, request, inputs, *, attach_only=False):
    baseline = owner.routing_baseline(request)
    agent = getattr(getattr(owner, "_instance", None), "_react_agent", None)
    result = Prepared(baseline)
    if agent is not None and not attach_only and core_binding is not None:
        result = await prepare_request_model(owner, request, inputs, baseline, agent=agent)
    if result.lease is None:
        owner.apply_routing_baseline(baseline, session_id=request.session_id)
    return result


def team_context(owner, request, context, startup):
    config = _config(owner)
    if not relay_thinking(config) and (not allow_routing(config, request.params) or not _runtime()):
        return context
    if core_binding is None:
        return context
    leases = {}

    async def prepare_member(agent, inputs):
        if agent not in leases:
            baseline = agent.get_llm()
            requested = (request.params or {}).get("model_name")
            if requested and owner.routing_model_name(requested) != _name(baseline):
                return None
            name = getattr(agent.card, "id", None) or getattr(agent.card, "name", None)
            if not name:
                return None
            prepared = await prepare_request_model(
                owner, request, inputs, baseline, agent=agent, member=name, config=config,
            )
            leases[agent] = prepared.lease
            startup.callback(prepared.close)
        return leases[agent]

    preparer = core_binding.RequestModelPreparer(prepare_member)
    startup.callback(preparer.close)
    return preparer.attach(context)
