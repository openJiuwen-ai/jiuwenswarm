# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Compatibility entry points. Each shot owns its dialogue, even when repeated."""

from typing import Any


def chain_prior_speech_across_clips(graph: dict[str, Any]) -> list[str]:
    return []


def stamp_speech_onto_next_clips(
    graph: dict[str, Any],
    *,
    completed_clip_id: str,
    clip_index: int,
    speech_line: str = "",
) -> list[str]:
    return []
