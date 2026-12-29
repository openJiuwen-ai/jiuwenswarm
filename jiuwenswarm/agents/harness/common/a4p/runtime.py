# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A4P runtime bridge for JiuwenSwarm tool permissions."""

from __future__ import annotations

import asyncio
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from a4p import (
    A4PServer,
    StaticA4PServerTrustStore,
    UserAuthorizationRequest,
    verify_local_user_authorization_request,
)
from a4p.errors import A4PProtocolError
from a4p.types import (
    IntentAuthorizationResponse,
    VerificationResult,
    to_payload,
)
from jiuwenswarm.agents.harness.common.a4p.authorizer import (
    WebAuthorizationRequest,
    WebAuthorizerBroker,
)
from jiuwenswarm.agents.harness.common.a4p.cron_token_store import (
    CRON_INTENT_TOKENS_DB_FILENAME,
    CRON_INTENT_TOKENS_VERSION,
    build_cron_intent_token_store,
)
from jiuwenswarm.agents.harness.common.a4p.execution_context import AuthorizerRoute
from jiuwenswarm.agents.harness.common.a4p.file_scope import (
    FILE_PATH_FIELDS,
    display_path_action,
    path_verification_params,
    search_stays_inside,
)
from jiuwenswarm.agents.harness.common.a4p.token_expiry import token_expired
from jiuwenswarm.common.permission_mode import is_auto_permission_mode
from jiuwenswarm.common.paths import (
    get_config_dir,
    logger,
)


INTERNAL_A4P_USER_ID = "jiuwenswarm-local-user"
DEFAULT_INTENT_VALIDITY_SECONDS = 3600
DEFAULT_CRON_INTENT_VALIDITY_SECONDS = 30 * 24 * 60 * 60
DEFAULT_AUTHORIZATION_TIMEOUT_SECONDS = 180

_QUOTED_SHELL_VALUE_RE = re.compile(r"(?P<quote>['\"])(?P<value>[^'\"]+)(?P=quote)")
_SHELL_COMMAND_PARAM_KEYS = {
    "bash": "command",
    "mcp_exec_command": "command",
    "create_terminal": "cmd",
}

# Enterprise merges a4p/permissions into per-agent config_base; process get_config()
# often stays off. Bind both slices by session for tools / interrupt / RPC / prompt.
_session_a4p_gates: dict[str, dict[str, Any]] = {}


@dataclass(frozen=True)
class A4PIdentity:
    agent_id: str


def bind_session_a4p_config(
    session_id: str | None,
    a4p_cfg: dict[str, Any] | None,
    *,
    permissions: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> None:
    """Publish effective ``a4p`` (+ optional permissions) for a live session.

    When ``request_id`` is set it becomes the gate owner (last writer wins), so
    a later ``unbind_session_a4p_config`` from another request cannot wipe it.
    Rebinds without ``request_id`` keep any existing owner.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return
    rid = str(request_id or "").strip()
    if not isinstance(a4p_cfg, dict):
        # Clearing is also ownership-aware so a peer request cannot drop the gate.
        unbind_session_a4p_config(sid, rid or None)
        return
    gate: dict[str, Any] = {"a4p": dict(a4p_cfg)}
    if isinstance(permissions, dict):
        gate["permissions"] = dict(permissions)
    if rid:
        gate["request_id"] = rid
    else:
        existing = _session_a4p_gates.get(sid)
        owner = (
            str(existing.get("request_id") or "").strip()
            if isinstance(existing, dict)
            else ""
        )
        if owner:
            gate["request_id"] = owner
    _session_a4p_gates[sid] = gate


def unbind_session_a4p_config(
    session_id: str | None,
    request_id: str | None = None,
) -> None:
    """Drop the session-scoped a4p gate when the owning run ends.

    Mirrors ``AUTHORIZATION_EXECUTION_CONTEXTS.release``: when ``request_id`` is
    provided, only the matching owner may clear the gate. Omitting ``request_id``
    force-clears (tests / session teardown).
    """
    sid = str(session_id or "").strip()
    if not sid:
        return
    current = _session_a4p_gates.get(sid)
    if current is None:
        return
    rid = str(request_id or "").strip()
    if rid:
        owner = str(current.get("request_id") or "").strip()
        if owner and owner != rid:
            return
    _session_a4p_gates.pop(sid, None)


def _session_a4p_gate(session_id: str | None) -> dict[str, Any] | None:
    sid = str(session_id or "").strip()
    if not sid:
        return None
    gate = _session_a4p_gates.get(sid)
    return dict(gate) if isinstance(gate, dict) else None


def get_a4p_config(
    config: dict[str, Any] | None = None,
    *,
    session_id: str | None = None,
) -> dict[str, Any]:
    if isinstance(config, dict):
        a4p_cfg = config.get("a4p")
        if isinstance(a4p_cfg, dict):
            return dict(a4p_cfg)
        return {}
    gate = _session_a4p_gate(session_id)
    if gate is not None:
        a4p_cfg = gate.get("a4p")
        return dict(a4p_cfg) if isinstance(a4p_cfg, dict) else {}
    # Enterprise: no session bind yet → code defaults (not yaml).
    # Personal: continue reading config.yaml via get_config().
    from jiuwenswarm.enterprise.config.effective.apply_advanced_config import (
        resolve_runtime_config_for_advanced_switches,
    )

    cfg = resolve_runtime_config_for_advanced_switches()
    a4p_cfg = cfg.get("a4p") if isinstance(cfg, dict) else None
    if not isinstance(a4p_cfg, dict):
        return {}
    return dict(a4p_cfg)


def is_a4p_enabled(
    config: dict[str, Any] | None = None,
    *,
    session_id: str | None = None,
) -> bool:
    return bool(get_a4p_config(config, session_id=session_id).get("enabled", False))


def is_a4p_preauthorization_active(
    config: dict[str, Any] | None = None,
    *,
    session_id: str | None = None,
) -> bool:
    """Enable preauthorization only for the default permission profile.

    Session bind wins when present (enterprise config_base). Otherwise use the
    provided ``config``; bare calls resolve via enterprise code defaults or
    personal ``config.yaml``.
    """
    gate = _session_a4p_gate(session_id)
    if gate is not None:
        cfg = dict(gate)
    elif isinstance(config, dict):
        cfg = dict(config)
    else:
        from jiuwenswarm.enterprise.config.effective.apply_advanced_config import (
            resolve_runtime_config_for_advanced_switches,
        )

        base = resolve_runtime_config_for_advanced_switches()
        cfg = dict(base) if isinstance(base, dict) else {}
    permissions = cfg.get("permissions")
    permissions = permissions if isinstance(permissions, dict) else {}
    return (
        is_a4p_enabled(cfg)
        and permissions.get("enabled") is not False
        and not is_auto_permission_mode(permissions)
    )


def resolve_a4p_identity(
    *,
    metadata: dict[str, Any] | None = None,
    agent_name: str | None = None,
) -> A4PIdentity:
    meta = metadata if isinstance(metadata, dict) else {}
    agent_id = (
        str(meta.get("agent_id") or "").strip()
        or str(agent_name or "").strip()
        or "jiuwenswarm"
    )
    return A4PIdentity(agent_id=agent_id)


def _agent_subject_id(agent_id: str) -> str:
    value = str(agent_id or "").strip()
    if value.startswith("agent:"):
        return value
    return f"agent:{value or 'jiuwenswarm'}"


def _normalize_shell_command_scope(command: str) -> str:
    """Remove quotes only when they wrap a shell-safe absolute path literal."""

    def replace(match: re.Match[str]) -> str:
        value = match.group("value")
        if not value.startswith("/"):
            return match.group(0)
        if all(char.isalnum() or char in "/._:@%+=,-" for char in value):
            return value
        return match.group(0)

    return _QUOTED_SHELL_VALUE_RE.sub(replace, command)


def normalize_a4p_action_params(action: str, params: dict[str, Any] | None) -> dict[str, Any]:
    """Canonicalize integration-owned action params before A4P matching."""
    normalized = dict(params or {})
    command_key = _SHELL_COMMAND_PARAM_KEYS.get(str(action or "").strip())
    command = normalized.get(command_key) if command_key else None
    if command_key and isinstance(command, str):
        normalized[command_key] = _normalize_shell_command_scope(command)
    return normalized


class A4PRuntime:
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = get_a4p_config(config)
        self._session_tokens: dict[str, list[dict[str, Any]]] = {}
        self._cron_tokens_path = (
            get_config_dir() / "a4p" / CRON_INTENT_TOKENS_DB_FILENAME
        )
        self.cron_tokens = build_cron_intent_token_store(self._cron_tokens_path)
        self.server = A4PServer(
            server_id=str(self.config.get("server_id") or "local://jiuwenswarm-a4p"),
            require_user_signature=False,
        )
        self._trust_store = StaticA4PServerTrustStore(self.server.server_trust_config())
        self.authorizer = WebAuthorizerBroker(
            timeout_seconds=DEFAULT_AUTHORIZATION_TIMEOUT_SECONDS,
        )

    async def request_intent_authorization(
        self,
        *,
        session_id: str,
        channel_id: str,
        identity: A4PIdentity,
        actions: list[dict[str, Any]],
        cron_job_id: str | None = None,
        cron_authorization_target: dict[str, Any] | None = None,
        validity_seconds: int | None = None,
        reason: str | None = None,
        authorizer_route: AuthorizerRoute,
    ) -> dict[str, Any]:
        intent: dict[str, Any] = {"actions": actions}
        cron_id = str(cron_job_id or "").strip()
        validity = validity_seconds if validity_seconds is not None else (
            DEFAULT_CRON_INTENT_VALIDITY_SECONDS
            if cron_id
            else DEFAULT_INTENT_VALIDITY_SECONDS
        )
        metadata: dict[str, Any] = {
            "sessionId": session_id,
            "channelId": channel_id,
            "reason": reason or "",
        }
        if cron_id:
            metadata["cronJobId"] = cron_id
            metadata["authorizationTarget"] = dict(cron_authorization_target or {})

        request_payload = {
            "agentId": identity.agent_id,
            "userId": INTERNAL_A4P_USER_ID,
            "intent": intent,
            "validitySeconds": validity,
            "metadata": metadata,
        }
        try:
            prepared = await self.server.prepare_intent_authorization(
                request_payload
            )
        except A4PProtocolError as exc:
            reason = str(exc)
            return {
                "approved": False,
                "rejectReason": reason,
                "verificationResult": {
                    "valid": False,
                    "reason": reason,
                    "code": exc.code,
                },
            }

        if prepared.mandate is None:
            return to_payload(prepared)

        request_id = str(prepared.mandate.get("mandateId") or "").strip()
        if not request_id:
            reason = "A4P prepared mandateId missing"
            return to_payload(
                IntentAuthorizationResponse(
                    mandate=prepared.mandate,
                    approved=False,
                    rejectReason=reason,
                    verificationResult=VerificationResult.fail(
                        reason,
                        "MANDATE_INVALID",
                    ),
                )
            )
        try:
            signing_options = self._verify_authorization_request(
                mandate=prepared.mandate,
                signing_options=dict(prepared.signingOptions or {}),
            )
        except ValueError as exc:
            reason = str(exc)
            return to_payload(
                IntentAuthorizationResponse(
                    mandate=prepared.mandate,
                    approved=False,
                    rejectReason=reason,
                    verificationResult=VerificationResult.fail(
                        reason,
                        getattr(exc, "code", "AUTHORIZATION_INVALID"),
                    ),
                )
            )
        original_actions = deepcopy(actions)
        prepared_indexes = list(range(len(original_actions)))
        ui_context = {
            "kind": "intent", "userId": INTERNAL_A4P_USER_ID,
            "agentId": identity.agent_id, **metadata,
        }

        def authorization_request(replaces: str | None = None) -> WebAuthorizationRequest:
            return WebAuthorizationRequest(
                request_id=request_id, mandate=prepared.mandate,
                signing_options=signing_options, ui_context=ui_context,
                route=authorizer_route,
                original_actions=[display_path_action(a) for a in deepcopy(original_actions)],
                prepared_action_indexes=list(prepared_indexes),
                reprepare=reprepare, replaces_request_id=replaces,
            )

        async def reprepare(indexes: list[int]) -> WebAuthorizationRequest:
            nonlocal prepared, request_id, signing_options, prepared_indexes
            replacement_payload = deepcopy(request_payload)
            replacement_payload["intent"]["actions"] = [deepcopy(original_actions[i]) for i in indexes]
            replacement = await self.server.prepare_intent_authorization(replacement_payload)
            if replacement.mandate is None:
                raise ValueError(replacement.rejectReason or "A4P prepare failed")
            new_id = str(replacement.mandate.get("mandateId") or "").strip()
            if not new_id or new_id == request_id:
                raise ValueError("A4P replacement mandateId invalid")
            options = self._verify_authorization_request(
                mandate=replacement.mandate,
                signing_options=dict(replacement.signingOptions or {}),
            )
            previous_id = request_id
            prepared, request_id, signing_options = replacement, new_id, options
            prepared_indexes = list(indexes)
            return authorization_request(previous_id)

        authorization = await self.authorizer.request_authorization(authorization_request())
        signed_mandate = (
            authorization.signedMandate
            if isinstance(authorization.signedMandate, dict)
            else None
        )
        if not authorization.approved or signed_mandate is None:
            reason = authorization.rejectReason or "Authorization rejected"
            response = IntentAuthorizationResponse(
                mandate=prepared.mandate,
                approved=False,
                rejectReason=reason,
                verificationResult=VerificationResult.fail(
                    reason,
                    "AUTHORIZATION_REJECTED",
                ),
            )
        else:
            response = await self.server.complete_intent_authorization(
                {
                    "signedMandate": signed_mandate,
                }
            )
        payload = to_payload(response)
        payload["requestId"] = request_id
        granted = set(prepared_indexes) if response.approved else set()
        payload["partial"] = bool(response.approved) and len(granted) < len(original_actions)
        payload["authorizedActions"] = [deepcopy(a) for i, a in enumerate(original_actions) if i in granted]
        payload["unselectedActions"] = [deepcopy(a) for i, a in enumerate(original_actions) if i not in granted]
        token = payload.get("intentToken") if isinstance(payload, dict) else None
        if response.approved and isinstance(token, dict):
            if cron_id:
                await self.store_cron_intent_token(cron_id, token)
            else:
                self.store_intent_token(session_id, token)
        return payload

    def store_intent_token(self, session_id: str, token: dict[str, Any]) -> None:
        if not session_id or not isinstance(token, dict) or token_expired(token):
            return
        tokens = self._session_tokens.setdefault(session_id, [])
        token_id = str(token.get("tokenId") or "")
        self._session_tokens[session_id] = [
            item for item in tokens if str(item.get("tokenId") or "") != token_id
        ] + [dict(token)]

    def _prune_session_tokens(self, session_id: str) -> None:
        tokens = [
            token
            for token in self._session_tokens.get(session_id, [])
            if isinstance(token, dict) and not token_expired(token)
        ]
        if tokens:
            self._session_tokens[session_id] = tokens
        else:
            self._session_tokens.pop(session_id, None)

    def export_session_tokens(self) -> dict[str, list[dict[str, Any]]]:
        for session_id in list(self._session_tokens):
            self._prune_session_tokens(session_id)
        return deepcopy(self._session_tokens)

    def import_session_tokens(
        self,
        tokens: dict[str, list[dict[str, Any]]],
    ) -> None:
        self._session_tokens = deepcopy(tokens)
        for session_id in list(self._session_tokens):
            self._prune_session_tokens(session_id)

    def _verify_authorization_request(
        self,
        *,
        mandate: dict[str, Any],
        signing_options: dict[str, Any],
    ) -> dict[str, Any]:
        return verify_local_user_authorization_request(
            UserAuthorizationRequest(mandate=mandate, signingOptions=signing_options),
            trust_store=self._trust_store,
            expected_signature_method=None,
        )

    async def find_valid_intent_token(
        self,
        *,
        session_id: str,
        identity: A4PIdentity,
        action: str,
        params: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        self._prune_session_tokens(session_id)
        for token in list(self._session_tokens.get(session_id, [])):
            if await self._verify_intent_token(
                token=token,
                identity=identity,
                action=action,
                params=params,
            ):
                return token
        return None

    async def store_cron_intent_token(
        self, cron_job_id: str, token: dict[str, Any]
    ) -> None:
        job_id = str(cron_job_id or "").strip()
        await self.cron_tokens.put(job_id, token)
        should_persist = bool(job_id) and isinstance(token, dict) and not token_expired(token)
        if should_persist and await self.cron_tokens.get(job_id) is None:
            raise RuntimeError(
                f"A4P cron intent token was not persisted for job_id={job_id}"
            )

    async def find_valid_cron_intent_token(
        self,
        *,
        cron_job_id: str,
        identity: A4PIdentity,
        action: str,
        params: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        job_id = str(cron_job_id or "").strip()
        token = await self.cron_tokens.get(job_id)
        if token is None:
            return None
        if await self._verify_intent_token(
            token=token,
            identity=identity,
            action=action,
            params=params,
        ):
            return token
        return None

    async def _verify_intent_token(
        self,
        *,
        token: dict[str, Any],
        identity: A4PIdentity,
        action: str,
        params: dict[str, Any] | None,
    ) -> bool:
        try:
            normalized = normalize_a4p_action_params(action, params)
            if action in FILE_PATH_FIELDS:
                expected = await asyncio.to_thread(path_verification_params, token, action, normalized)
                if expected is None:
                    return False
                normalized = expected
        except (ValueError, OSError, RuntimeError):
            return False
        result = await self.server.verify_intent_token(
            {
                "token": token,
                "expected": {
                    "action": action,
                    "params": normalized,
                    "agentId": _agent_subject_id(identity.agent_id),
                    "userId": INTERNAL_A4P_USER_ID,
                },
            }
        )
        if not result.valid:
            return False
        if action not in {"glob", "grep"}:
            return True
        try:
            return await asyncio.to_thread(search_stays_inside, action, normalized)
        except (ValueError, OSError, RuntimeError):
            return False

    async def cron_intent_authorization_summary(
        self,
        cron_job_id: str,
    ) -> dict[str, Any] | None:
        """Return a non-secret authorization summary for one cron job."""
        job_id = str(cron_job_id or "").strip()
        token = await self.cron_tokens.get(job_id)
        if token is None:
            return None

        intent = token.get("intent") if isinstance(token.get("intent"), dict) else {}
        return {
            "cronJobId": job_id,
            "tokenId": str(token.get("tokenId") or "")[:12],
            "actions": [display_path_action(a) for a in deepcopy(intent.get("actions") or [])],
            "expireAt": token.get("expireAt"),
        }


_runtime: A4PRuntime | None = None


def get_a4p_runtime(config: dict[str, Any] | None = None) -> A4PRuntime:
    global _runtime
    if _runtime is None:
        _runtime = A4PRuntime(config=config)
        logger.info("[A4P] intent authorization runtime initialized")
    return _runtime


def reset_a4p_runtime_for_tests() -> None:
    global _runtime
    _runtime = None


async def disable_a4p_runtime() -> int:
    """Cancel in-flight approvals and discard volatile A4P runtime state."""
    global _runtime
    runtime = _runtime
    if runtime is None:
        return 0
    _runtime = None
    cancelled = await runtime.authorizer.cancel_all(
        reason="A4P was disabled while authorization was pending",
        code="A4P_DISABLED",
    )
    if cancelled:
        logger.info("[A4P] cancelled %d pending authorizations on disable", cancelled)
    return cancelled


async def reconfigure_a4p_runtime(config: dict[str, Any] | None = None) -> int:
    """Apply A4P configuration changes while preserving issued session tokens."""
    global _runtime
    runtime = _runtime
    next_config = get_a4p_config(config)
    if runtime is None:
        return 0
    if runtime.config == next_config:
        return 0
    if not bool(next_config.get("enabled", False)):
        return await disable_a4p_runtime()

    session_tokens = runtime.export_session_tokens()
    cancelled = await runtime.authorizer.cancel_all(
        reason="A4P configuration changed while authorization was pending",
        code="A4P_CONFIG_CHANGED",
    )
    replacement = A4PRuntime(config={"a4p": next_config})
    replacement.import_session_tokens(session_tokens)
    _runtime = replacement
    logger.info("[A4P] runtime reconfigured")
    return cancelled


__all__ = [
    "A4PIdentity",
    "A4PRuntime",
    "CRON_INTENT_TOKENS_DB_FILENAME",
    "CRON_INTENT_TOKENS_VERSION",
    "DEFAULT_CRON_INTENT_VALIDITY_SECONDS",
    "INTERNAL_A4P_USER_ID",
    "bind_session_a4p_config",
    "get_a4p_config",
    "get_a4p_runtime",
    "is_a4p_enabled",
    "is_a4p_preauthorization_active",
    "disable_a4p_runtime",
    "reconfigure_a4p_runtime",
    "reset_a4p_runtime_for_tests",
    "resolve_a4p_identity",
    "unbind_session_a4p_config",
]
