# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Reference-image binding for Designer video calls.

Reference-to-video backends bind each attached image by its position in the
prompt ("Image 1", "@Image 1"). The position is only known once the files are
collected for the call, so the binding is rendered here from the attached
slots and appended to the final prompt. Agents and the toolbar write the
narrative only; they never author image numbers.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlparse

from jiuwenswarm.server.runtime.designer.pipeline.content_language import (
    current_content_language,
    phrase,
    strip_phrase,
)

ReferenceRole = Literal["character", "scene", "upload", "other"]

REFERENCE_BINDING_KEY = "reference_binding"

_PHRASES: dict[str, dict[str, str]] = {
    "en": {
        "character": "{word} is the identity reference for {label}.",
        "scene": "{word} is the scene: {label}.",
        "scene_unlabeled": "{word} is the scene environment.",
        "upload": "{word} is the uploaded reference image {label}.",
        "other": "{word} is the connected reference image {label}.",
    },
    "zh": {
        "character": "{word} 是{label}的形象参考。",
        "scene": "{word} 是场景：{label}。",
        "scene_unlabeled": "{word} 是场景环境。",
        "upload": "{word} 是上传的参考图「{label}」。",
        "other": "{word} 是相连的参考图「{label}」。",
    },
}


@dataclass(frozen=True)
class ReferencePanel:
    node_id: str
    label: str
    source_sha256: str
    box: tuple[int, int, int, int]
    wardrobe_override: str = ""


@dataclass(frozen=True)
class ReferenceSlot:
    """One image attached to a video call, at its 1-based attach position."""

    index: int
    role: ReferenceRole
    label: str
    path: Path
    node_id: str | None = None
    panels: tuple[ReferencePanel, ...] = ()
    wardrobe_override: str = ""


def covered_names(
    slots: list[ReferenceSlot] | None,
    graph: dict[str, Any] | None = None,
) -> frozenset[str]:
    """Every name the character sheets of this call answer to, casefolded.

    The slot label is what the attach order calls the character; the node's own
    config may know her by another name, and the Director writes a look lock
    under whichever name the analysis used. Everything that asks "is she drawn?"
    reads this one set, so the clip context and the prompt cannot disagree about
    who a sheet already covers.
    """
    by_id = {
        str(other.get("id") or ""): other
        for other in ((graph or {}).get("nodes") or [])
        if isinstance(other, dict)
    }
    names: set[str] = set()
    analysis = ((graph or {}).get("metadata") or {}).get("script_analysis") or {}
    cast_by_id = {
        str(char["id"]): str(char.get("name") or "")
        for char in analysis.get("characters") or []
        if isinstance(char, dict) and char.get("id")
    }
    for slot in slots or []:
        if slot.role != "character":
            continue
        if slot.panels:
            for panel in slot.panels:
                source = replace(slot, label=panel.label, node_id=panel.node_id, panels=())
                names.update(covered_names([source], graph))
            continue
        label = str(slot.label or "").strip()
        if label:
            names.add(label.casefold())
        node = by_id.get(str(slot.node_id or ""))
        if not isinstance(node, dict):
            continue
        config = node.get("config") if isinstance(node.get("config"), dict) else {}
        for cid in config.get("character_ids") or []:
            names.add(str(cid).casefold())
            canonical = cast_by_id.get(str(cid))
            if canonical:
                names.add(canonical.strip().casefold())
        for key in ("character_name", "cast_name", "label"):
            value = str(config.get(key) or (node.get("label") if key == "label" else "") or "")
            if value.strip():
                names.add(value.strip().casefold())
        for key in ("character_names", "cast_names"):
            values = config.get(key)
            if isinstance(values, list):
                names.update(str(item).strip().casefold() for item in values if str(item).strip())
    from jiuwenswarm.server.runtime.designer.pipeline.source_requirements import cast_aliases

    return frozenset(cast_aliases(analysis, names))


class ClipReferenceError(RuntimeError):
    """The clip declares a reference whose image does not exist.

    This is an internal inconsistency (for example a scene node that never
    produced its plate), so the video call stops instead of guessing.
    """


def rejected_reference(error: Exception, slots: list[ReferenceSlot], first_frame: str | None) -> str:
    """Resolve ModelArk's rejected content part to a sheet without guessing which panel was flagged."""
    if first_frame or "InputImageSensitiveContentDetected" not in str(error):
        return ""
    digits, bracket, _ = str(error).partition("content[")[2].partition("]")
    if not bracket or not digits.isascii() or not digits.isdecimal() or len(digits) > 3:
        return ""
    index = int(digits)
    slot = next((s for s in slots if s.index == index), None)
    if not slot:
        return ""
    return f"Reference image {index}: {slot.label}."


def image_word(index: int, family: str) -> str:
    """Positional reference token as the backend family expects it."""
    if family == "minimax":
        return f"<Picture {index}>"
    if family == "wan2-r2v":
        return f"character{index}"
    if family == "seedance":
        return f"@Image {index}"
    return f"Image {index}"


def _local_reference_path(raw: str | Path) -> Path:
    text = str(raw).strip()
    if text.startswith("file:"):
        parsed = urlparse(text)
        path = unquote(parsed.path)
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        return Path(path).resolve()
    return Path(text).resolve()


def reference_path_key(raw: str | Path) -> str:
    """Stable identity for a local path or file URI; remote URLs stay verbatim."""
    text = str(raw).strip()
    parsed = urlparse(text)
    if parsed.scheme and parsed.scheme != "file" and "://" in text:
        return text
    return os.path.normcase(str(_local_reference_path(text)))


def reindex_slots(slots: list[ReferenceSlot], paths: list[str] | list[Path]) -> list[ReferenceSlot]:
    """Slots for the files actually sent, in send order.

    A file that was not collected as a slot (for example one restored from a
    regenerate packet) is bound as a generic connected reference.
    """
    by_path = {reference_path_key(slot.path): slot for slot in slots}
    out: list[ReferenceSlot] = []
    for index, raw in enumerate(paths, start=1):
        path = _local_reference_path(raw)
        known = by_path.get(reference_path_key(path))
        if known is not None:
            out.append(replace(known, index=index, path=path))
        else:
            out.append(ReferenceSlot(index=index, role="other", label=path.stem, path=path))
    return out


def scene_slot(slots: list[ReferenceSlot] | None) -> ReferenceSlot | None:
    return next((slot for slot in slots or [] if slot.role == "scene"), None)


def render_reference_binding(
    slots: list[ReferenceSlot] | None,
    *,
    family: str,
    lang: str | None = None,
    shot_text: str = "",
) -> str:
    """One natural sentence per attached image, in attach order."""
    lang = lang or current_content_language()
    lines: list[str] = []
    for slot in slots or []:
        word = image_word(slot.index, family)
        label = strip_phrase(slot.label)
        if slot.panels:
            for number, panel in enumerate(slot.panels, 1):
                if lang == "zh":
                    lines.append(f"{panel.label}的参考位于{word}从左到右第{number}格。")
                else:
                    lines.append(f"{panel.label} is shown in panel {number} from the left of {word}.")
                if panel.wardrobe_override:
                    lines.append(_outfit_clause(panel.label, panel.wardrobe_override, lang, shot_text))
            lines.append("每格中的不同视图均为同一个角色。单张设定图中的其他角度也只展示已有角色。人数和镜头走位以分镜为准。" if lang == "zh" else
                         "All views within a panel depict the same individual. Extra angles on solo sheets show that "
                         "same subject. Follow the storyboard for cast count and screen positions.")
            continue
        if slot.role == "scene" and not label:
            lines.append(phrase(_PHRASES, lang, "scene_unlabeled", word=word))
            continue
        lines.append(phrase(_PHRASES, lang, slot.role, word=word, label=label or slot.path.stem))
        if slot.wardrobe_override:
            lines.append(_outfit_clause(label, slot.wardrobe_override, lang, shot_text))
    return "\n".join(lines)


def _outfit_clause(label: str, wardrobe: str, lang: str, shot_text: str) -> str:
    if wardrobe in shot_text:
        return f"仅参考{label}可见部分的身份特征，服装按本镜描述。" if lang == "zh" else (
            f"Match only the visible features of {label}. Use the shot wardrobe.")

    if lang == "zh":
        return f"该图仅绑定{label}的身份，本镜服装为：{wardrobe}。"
    return f"The image binds {label}'s identity only. Shot wardrobe for {label}: {wardrobe}."


def strip_reference_binding(prompt: str, cfg: dict[str, Any]) -> str:
    """``prompt`` without the binding this node's previous call appended."""
    text = str(prompt or "").strip()
    previous = str(cfg.get(REFERENCE_BINDING_KEY) or "").strip()
    if previous and previous in text:
        text = text.replace(previous, "").strip()
    return text


def append_reference_binding(
    prompt: str,
    slots: list[ReferenceSlot] | None,
    *,
    cfg: dict[str, Any],
    family: str,
    lang: str | None = None,
    from_storyboard: bool = False,
) -> str:
    """Final prompt with the binding as its last paragraph.

    The binding from a previous call is removed first, so a restored or
    re-sent prompt never carries two bindings. The rendered binding is stored
    on ``cfg`` for that purpose.
    """
    text = strip_reference_binding(prompt, cfg)
    binding = render_reference_binding(slots, family=family, lang=lang, shot_text=text if from_storyboard else "")
    cfg[REFERENCE_BINDING_KEY] = binding
    if not binding:
        return text
    return f"{text}\n\n{binding}".strip()
