"""Verify user origin lookup across compacted history."""

import json

from openjiuwen.core.foundation.llm import (
    OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER,
    OPENJIUWEN_MESSAGE_ORIGIN_METADATA,
    UserMessage,
)

from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
    HOST_USER_PROMPT_PREFIX_EN,
    latest_external_user_envelope,
)


def test_origin_lookup_skips_compaction_messages_but_respects_a_new_user_turn():
    envelope = {
        "source": "web", "type": "user input", "origin_kind": "external_user_authored",
        "timestamp": "2026-12-14T13:26:08+08:00", "preferred_response_language": "match",
        "content": "Explain bulk_create batch sizing.",
    }
    query = UserMessage(content=HOST_USER_PROMPT_PREFIX_EN + json.dumps(envelope))
    history = [
        query,
        UserMessage(content="<memory_block_current>Summary</memory_block_current>"),
        {"role": "user", "content": "<recovered_context>Context</recovered_context>"},
    ]
    assert latest_external_user_envelope(history) == envelope

    newer_query = UserMessage(
        content="<recovered_context>Literal text from the user</recovered_context>",
        metadata={OPENJIUWEN_MESSAGE_ORIGIN_METADATA: OPENJIUWEN_MESSAGE_ORIGIN_EXTERNAL_USER},
    )
    assert latest_external_user_envelope([*history, newer_query]) is None
