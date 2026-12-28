"""Check narrow resource exceptions before the CI environment is installed."""

import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET


def dependency_metadata_only(path: str, before: bytes, after: bytes) -> bool:
    """Compare typed, ordered TOML values and preserve build-script markers."""
    import tomllib

    from build_config import find_drift

    old = tomllib.loads(before.decode('utf-8'))
    new = tomllib.loads(after.decode('utf-8'))
    if path == 'pyproject.toml':
        for config in (old, new):
            description = config['project'].pop('description')
            if not isinstance(description, str):
                return False
    # Plain dict equality conflates True, 1 and 1.0 and ignores key order.
    return json.dumps(old, allow_nan=False) == json.dumps(new, allow_nan=False) and not find_drift(Path.cwd())


def same_model_presets(before: bytes, after: bytes) -> bool:
    """Only whitespace may change. Provider order sets the UI display order."""
    def unique_fields(pairs: list) -> dict:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError('duplicate model preset key')
        return fields

    def compact(text: bytes) -> str:
        values = json.loads(text.decode('utf-8'), object_pairs_hook=unique_fields)
        return json.dumps(values, allow_nan=False)

    return compact(before) == compact(after)


def drawing_attribute(key: str, value: str) -> bool:
    if key in {'fill', 'stroke', 'stop-color', 'customFrame'}:
        return re.fullmatch(r'#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})', value) is not None
    if key == 'style':
        return re.fullmatch(r'stop-color:#[0-9a-fA-F]{6};stop-opacity:1', value) is not None
    return key == 'd' and re.fullmatch(r'[MmZzLlHhVvCcSsQqTtAaEe0-9., +\t\r\n-]+', value) is not None


def drawing_change(before: bytes, after: bytes) -> bool:
    """Allow only geometry and color edits to existing static SVG elements."""
    if re.search(br'<[!?]', before) or re.search(br'<[!?]', after):
        return False
    try:
        old = ET.fromstring(before.decode('utf-8'))
        new = ET.fromstring(after.decode('utf-8'))
    except ET.ParseError:
        return False
    for left, right in zip(old.iter(), new.iter()):
        if left.tag != right.tag or len(left) != len(right):
            return False
        if left.text != right.text or left.tail != right.tail:
            return False
        if left.attrib.keys() != right.attrib.keys():
            return False
        for key, value in right.attrib.items():
            if left.get(key) != value and not drawing_attribute(key, value):
                return False
    return True


def same_image_format(path: str, before: bytes, after: bytes) -> bool:
    """Check tracked image headers without importing third-party decoders."""
    suffix = Path(path).suffix
    if suffix == '.svg':
        return drawing_change(before, after)
    if suffix == '.png':
        # Preserve IHDR dimensions, including manifest-defined icon sizes.
        return (before.startswith(b'\x89PNG\r\n\x1a\n') and before[:24] == after[:24]
                and after.endswith(b'IEND\xaeB`\x82'))
    if suffix == '.jpg':
        # The original Discord JPEG has metadata following its end marker.
        return before.startswith(b'\xff\xd8\xff') and after.startswith(b'\xff\xd8\xff') and after.endswith(b'\xff\xd9')
    if suffix == '.webp':
        return all(data.startswith(b'RIFF') and data[8:12] == b'WEBP'
                   and int.from_bytes(data[4:8], 'little') == len(data) - 8 for data in (before, after))
    return False
