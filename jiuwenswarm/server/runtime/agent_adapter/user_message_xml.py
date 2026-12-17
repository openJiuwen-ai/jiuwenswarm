"""Serialize model-visible user text without changing the stored UserTurn."""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree as ET

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn


_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_IMAGE_TRANSPORT_FIELDS = {"base64Data", "base64_data", "_persisted"}


def _xml_safe_text(value: str) -> str:
    """Show XML-inexpressible characters as visible Unicode escapes."""
    return _INVALID_XML.sub(lambda match: f"\\u{ord(match.group()):04x}", value)


def _metadata(parent: ET.Element, name: str, value: Any) -> None:
    """Preserve additional attachment fields using an explicit JSON carrier."""
    node = ET.SubElement(parent, "metadata", {"name": name, "format": "json"})
    node.text = json.dumps(value, ensure_ascii=False)


def _attachment(parent: ET.Element, value: Any, *, image: bool) -> None:
    if isinstance(value, str):
        value = {"path": value}
    if not isinstance(value, dict):
        _metadata(parent, "image" if image else "file", value)
        return
    raw_path = value.get("path")
    path = str(raw_path) if raw_path is not None else ""
    has_path = bool(path.strip())
    attributes = ({"model_input": "tool_required" if has_path else "unavailable"} if image
                  else {"content_delivery": "path_only" if has_path else "unavailable"})
    aliases = {"filename": "filename", "mime_type": "mime_type", "mimeType": "mime_type", "size_bytes": "size_bytes"}
    for key, target in aliases.items():
        attribute_value = value.get(key)
        if attribute_value is not None:
            attributes[target] = str(attribute_value)
    node = ET.SubElement(parent, "image" if image else "file", attributes)
    if has_path:
        ET.SubElement(node, "path").text = path
    known = {*aliases, "path"}
    for key, item in value.items():
        if key in known or (image and key in _IMAGE_TRANSPORT_FIELDS):
            continue
        _metadata(node, str(key), item)


def render_user_message(turn: UserTurn) -> Any:
    """Render the lightweight XML profile; structured resume inputs bypass it.

    Prepared context is authoritative, including an explicitly empty collection.
    Images are references for read_file, never a claim of native image delivery.
    """
    if not isinstance(turn.text, str):
        return turn.text
    blocks = turn.prepared_contexts
    if blocks is None:
        blocks = turn.build_prompt_contexts()
    root = ET.Element("user_message")
    timestamp_index = None
    for index, block in enumerate(blocks):
        if block.name == "currentDate" and block.text.strip():
            root.set("timestamp", block.text)
            timestamp_index = index
            break
    ET.SubElement(root, "content").text = turn.text
    if turn.files:
        attachments = ET.SubElement(root, "attachments")
        if isinstance(turn.files, dict):
            for category, values in turn.files.items():
                if category in {"uploaded_images", "uploaded_documents"} and isinstance(values, list):
                    for value in values:
                        _attachment(attachments, value, image=category == "uploaded_images")
                else:
                    _metadata(attachments, str(category), values)
        else:
            _metadata(attachments, "files", turn.files)
    remaining = [block for index, block in enumerate(blocks) if index != timestamp_index]
    if remaining or turn.prepared_instruction_files:
        context = ET.SubElement(root, "context")
        for block in remaining:
            ET.SubElement(context, "block", {"name": block.name}).text = block.text
        for item in turn.prepared_instruction_files or ():
            attributes = {"path": item.path, "kind": item.kind,
                          "is_unverified": str(getattr(item, "isUnverified", False)).lower()}
            if item.parent is not None:
                attributes["parent"] = item.parent
            ET.SubElement(context, "instruction_file", attributes).text = item.content
    for node in root.iter():
        if node.text is not None:
            node.text = _xml_safe_text(node.text)
        if node.tail is not None:
            node.tail = _xml_safe_text(node.tail)
        for name, value in list(node.attrib.items()):
            node.set(name, _xml_safe_text(value))
    # XML parsers normalize literal CR characters; references preserve user text.
    return ET.tostring(root, encoding="unicode").replace("\r", "&#13;")
