# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""L2 input-admission rail for prompt-injection defense (D-20261221-1149).

Runs on ``ON_USER_MESSAGE``, the one point where a consumed input batch is
still individual inputs (core ``react_agent._admit_user_message``). Decision
inputs come from the request-scoped L1 risk summary carried in
``RunContext.extra``; the rail never guesses sources from rendered output.

Rejection contract against the pinned core version: event handlers that leave
non-empty ``parts`` get them joined into the conversation, and a lone
``request_force_finish`` only sets the termination request. So a rejection
does all of: clears ``parts`` in place (nothing is written into the context),
lets the force-finish request stop the run before the next model/tool
dispatch (consumed at the iteration boundary for a new-round query, and by
the ``@rail`` before-hook check of ``_call_model``/``_execute_tool_call`` for
mid-round steering), and returns one localized rejection result to the user.
Pending attachments are committed only inside ``_build_model_context_window``
during a model call, so a rejection before the first model call also cancels
them. ``resume`` batches keep the original approval flow and are not rescanned.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import Any

from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    AgentCallbackEvent,
    UserMessageInputs,
)
from openjiuwen.harness.rails.security.base_security_rail import (
    BaseSecurityRail,
    SecurityAlert,
    SecurityCheckContext,
)

from jiuwenswarm.agents.harness.common.security.prompt_injection import (
    INPUT_RISK_SUMMARY_KEY,
    RuleHit,
    compile_custom_patterns,
    scan_text,
    scan_with_custom,
)
from jiuwenswarm.common.i18n import t, to_runtime_language

logger = logging.getLogger(__name__)

_FALLBACK_FILENAME_RULE = "PI-F001"


class PromptInjectionSecurityRail(BaseSecurityRail):
    """Admit or reject one consumed input batch before it enters context.

    High-confidence findings reject the whole batch (any single input triggers
    a batch-level rejection); low-confidence and custom-pattern findings only
    alert. ``action="alert"`` downgrades every hit to an alert.
    """

    priority = 86
    supported_events = {AgentCallbackEvent.ON_USER_MESSAGE}

    def __init__(
        self,
        *,
        action: str = "reject",
        language: str = "en",
        custom_patterns: Iterable[Any] | None = None,
    ) -> None:
        super().__init__()
        self._reject_enabled = str(action or "reject").strip().lower() != "alert"
        self._language = language or "en"
        self._custom_patterns, self._invalid_custom = compile_custom_patterns(
            custom_patterns
        )

    async def on_user_message(self, ctx: AgentCallbackContext) -> None:
        inputs = ctx.inputs
        if not isinstance(inputs, UserMessageInputs) or inputs.source == "resume":
            return
        reject_hits, alert_hits = self._collect_hits(ctx, inputs)
        if not reject_hits and not alert_hits:
            return
        rule_ids = sorted({hit.rule_id for hit in [*reject_hits, *alert_hits]})
        if reject_hits and self._reject_enabled:
            self._reject_batch(ctx, inputs, rule_ids)
            return
        await self._alert(ctx, rule_ids)

    # ---- decision inputs -------------------------------------------------

    def _collect_hits(
        self,
        ctx: AgentCallbackContext,
        inputs: UserMessageInputs,
    ) -> tuple[list[RuleHit], list[RuleHit]]:
        if inputs.source == "steering":
            return self._hits_from_parts_text(inputs.parts)
        if inputs.source == "query":
            manifest = self._read_manifest(ctx)
            if manifest is not None:
                return self._hits_from_manifest(manifest)
        return self._hits_from_envelope_markers(inputs.parts)

    @staticmethod
    def _read_manifest(ctx: AgentCallbackContext) -> dict[str, Any] | None:
        run_context = ctx.extra.get("run_context")
        extra = (
            run_context.get("extra")
            if isinstance(run_context, dict)
            else getattr(run_context, "extra", None)
        )
        if not isinstance(extra, dict):
            return None
        manifest = extra.get(INPUT_RISK_SUMMARY_KEY)
        return manifest if isinstance(manifest, dict) else None

    @staticmethod
    def _split_hits(hits: list[dict[str, Any]]) -> tuple[list[RuleHit], list[RuleHit]]:
        reject: list[RuleHit] = []
        alert: list[RuleHit] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            rule = RuleHit(str(hit.get("rule") or ""), str(hit.get("confidence") or ""))
            if not rule.rule_id:
                continue
            if rule.confidence == "high":
                reject.append(rule)
            else:
                # low / custom / unknown confidence never reject.
                alert.append(rule)
        return reject, alert

    def _hits_from_manifest(
        self, manifest: dict[str, Any]
    ) -> tuple[list[RuleHit], list[RuleHit]]:
        reject: list[RuleHit] = []
        alert: list[RuleHit] = []
        for attachment in manifest.get("attachments") or []:
            if isinstance(attachment, dict):
                attach_reject, attach_alert = self._split_hits(attachment.get("hits") or [])
                reject.extend(attach_reject)
                alert.extend(attach_alert)
        text_reject, text_alert = self._split_hits(manifest.get("text_hits") or [])
        reject.extend(text_reject)
        alert.extend(text_alert)
        for index in manifest.get("custom_invalid_rules") or []:
            logger.warning(
                "[PromptInjectionSecurityRail] invalid custom rule #%s skipped", index
            )
        # Custom patterns additionally alert on steering-free batches via the
        # manifest; the L1 summary already applied them to text and names.
        return reject, alert

    def _hits_from_parts_text(
        self, parts: list[str]
    ) -> tuple[list[RuleHit], list[RuleHit]]:
        """Scan steering batches individually: each part is raw user text."""
        reject: list[RuleHit] = []
        alert: list[RuleHit] = []
        for part in parts:
            if not isinstance(part, str) or not part:
                continue
            hits = scan_text(part)
            hits.extend(self._custom_hits(part))
            for hit in hits:
                if hit.confidence == "high":
                    reject.append(hit)
                else:
                    alert.append(hit)
        return reject, alert

    def _hits_from_envelope_markers(
        self, parts: list[str]
    ) -> tuple[list[RuleHit], list[RuleHit]]:
        """Fallback when no manifest reached this invocation.

        The parts themselves are the raw inputs (the JSON envelope, not the
        rendered XML), so the server-computed ``name_flagged`` marker is read
        straight from them without guessing sources from projection output.
        Text rules cannot run here — the raw text is unavailable — so only the
        attachment-hijack case (the #8593 vector) is enforced.
        """
        reject: list[RuleHit] = []
        for part in parts:
            if self._envelope_has_flagged_attachment(part):
                reject.append(RuleHit(_FALLBACK_FILENAME_RULE, "high"))
        return reject, []

    def _custom_hits(self, text: str) -> list[RuleHit]:
        return scan_with_custom(text, self._custom_patterns)

    @staticmethod
    def _envelope_has_flagged_attachment(part: str) -> bool:
        if not isinstance(part, str) or "{" not in part:
            return False
        try:
            envelope, _ = json.JSONDecoder().raw_decode(part[part.index("{"):])
        except ValueError:
            return False
        if not isinstance(envelope, dict):
            return False
        raw_files = envelope.get("files_updated_by_user")
        if not isinstance(raw_files, str):
            return False
        try:
            files = json.loads(raw_files)
        except ValueError:
            return False
        if not isinstance(files, dict):
            return False
        groups = []
        for group in ("uploaded_documents", "uploaded_images"):
            items = files.get(group)
            if isinstance(items, list):
                groups.append(items)
        video_group = files.get("video_memory_attachments")
        if isinstance(video_group, dict) and isinstance(video_group.get("videos"), list):
            groups.append(video_group["videos"])
        for items in groups:
            for item in items:
                if isinstance(item, dict) and item.get("name_flagged") == "true":
                    return True
        return False

    # ---- actions ---------------------------------------------------------

    def _reject_batch(
        self,
        ctx: AgentCallbackContext,
        inputs: UserMessageInputs,
        rule_ids: list[str],
    ) -> None:
        message = self._localized(
            "security.prompt_injection.rejected", rules=", ".join(rule_ids)
        )
        # Rejection contract: nothing of this batch reaches the context, the
        # run terminates before the next model/tool dispatch, and the user
        # receives exactly one localized notice.
        inputs.parts.clear()
        ctx.request_force_finish({"output": message, "result_type": "answer"})
        logger.warning(
            "[PromptInjectionSecurityRail] batch rejected source=%s rules=%s",
            inputs.source,
            ",".join(rule_ids),
        )

    async def _alert(self, ctx: AgentCallbackContext, rule_ids: list[str]) -> None:
        message = self._localized(
            "security.prompt_injection.alert", rules=", ".join(rule_ids)
        )
        logger.info(
            "[PromptInjectionSecurityRail] alert rules=%s", ",".join(rule_ids)
        )
        await self._apply_alert(
            SecurityCheckContext(callback_ctx=ctx, event=AgentCallbackEvent.ON_USER_MESSAGE),
            SecurityAlert(message=message, alert_type="prompt_injection"),
        )

    def _localized(self, message_id: str, **params: Any) -> str:
        language = "zh" if to_runtime_language(self._language) == "cn" else "en"
        return t(message_id, language=language, **params)
