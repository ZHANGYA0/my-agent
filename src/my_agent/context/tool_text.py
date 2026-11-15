"""Readable key/value metadata and literal bodies, separate from stored JSON.

Decoding supports media adapters and diagnostics, not authorization or provenance.
The old length-based presentation remains readable for historical requests.
"""

from __future__ import annotations

import json
import re
from typing import Any, cast

MODEL_TEXT_PREFIX = "[Tool Result Metadata]\n"
MODEL_TEXT_FORMAT = "tool-text-v1"  # Read-only compatibility with historical displays.
_TEXT_KEYS = frozenset(
    {
        "body",
        "html",
        "content",
        "stdout",
        "stderr",
        "text",
        "excerpt",
        "context",
    }
)


def render_tool_result(value: Any) -> str:
    """Render a copy only; tool schemas and persisted outputs remain unchanged."""
    original_text = value if isinstance(value, str) else None
    if isinstance(value, str):
        if value.startswith(MODEL_TEXT_PREFIX):
            # Context preflight and final assembly can both project the same item.
            try:
                decoded = decode_tool_result(value)
            except ValueError:
                return value
            value = decoded
        else:
            try:
                parsed: Any = json.loads(value)
            except (ValueError, RecursionError):
                return value
            if not isinstance(parsed, (dict, list)):
                return value
            value = cast(dict[str, Any] | list[Any], parsed)
    if not isinstance(value, (dict, list)):
        return original_text if original_text is not None else _scalar(value)
    return MODEL_TEXT_PREFIX + _render_fields(value)


def _scalar(value: Any) -> str:
    if isinstance(value, str) and value and value == value.strip():
        try:
            json.loads(value)
        except (ValueError, RecursionError):
            if not value.startswith(('"', "{", "[")):
                return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _key(value: str) -> str:
    return (
        value
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", value)
        else json.dumps(
            value,
            ensure_ascii=False,
        )
    )


def _has_body(value: Any, key: str = "") -> bool:
    if isinstance(value, str):
        return bool(value) and (
            key in _TEXT_KEYS or "\n" in value or "\r" in value or len(value) > 512
        )
    if isinstance(value, dict):
        return any(_has_body(child, key) for key, child in cast(dict[str, Any], value).items())
    if isinstance(value, list):
        return any(_has_body(child) for child in cast(list[Any], value))
    return False


def _render_fields(value: Any, indent: int = 0) -> str:
    prefix = " " * indent
    if not value or not isinstance(value, (dict, list)):
        return prefix + _scalar(value)
    if isinstance(value, list):
        entries: list[str] = []
        for child in cast(list[Any], value):
            if isinstance(child, str) and _has_body(child):
                entries.append(_body(child, "-", prefix))
            elif isinstance(child, (dict, list)) and _has_body(child):
                entries.append(f"{prefix}-:\n{_render_fields(child, indent + 2)}")
            else:
                entries.append(f"{prefix}-: {_scalar(child)}")
        return "\n".join(entries)
    metadata: list[str] = []
    bodies: list[str] = []
    for key, child in cast(dict[str, Any], value).items():
        label = _key(key)
        if isinstance(child, str) and _has_body(child, key):
            bodies.append(_body(child, label, prefix))
        elif isinstance(child, (dict, list)) and _has_body(child):
            metadata.append(f"{prefix}{label}:\n{_render_fields(child, indent + 2)}")
        else:
            metadata.append(f"{prefix}{label}: {_scalar(child)}")
    return "\n".join([*metadata, *bodies])


def _body(text: str, label: str, prefix: str) -> str:
    # Select a boundary absent from the source; never escape or edit its bytes.
    fence = ""
    while f"[Content End{fence}: {label}]" in text:
        fence += "="
    return f"{prefix}[Content Begin{fence}: {label}]\n{text}\n{prefix}[Content End{fence}: {label}]"


def decode_tool_result(text: str) -> Any:
    """Read model presentation for adapters/diagnostics; also accept legacy JSON."""
    if not text.startswith(MODEL_TEXT_PREFIX):
        return json.loads(text)
    try:
        payload = text[len(MODEL_TEXT_PREFIX) :]
        if payload.startswith("{"):
            # Historical JSON header, or a literal empty root object.
            if payload == "{}":
                return {}
            return _decode_text_blocks(payload)
        return _decode_fields(payload)
    except (KeyError, IndexError, TypeError, RecursionError) as error:
        raise ValueError("Invalid tool-text presentation.") from error


def _decode_fields(payload: str) -> Any:
    """Decode our small key/value grammar without YAML type guessing or dependencies."""

    def scalar(text: str) -> Any:
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            return text

    def fields(position: int, indent: int) -> tuple[Any, int]:
        result: dict[str, Any] = {}
        sequence: list[Any] = []
        kind: str | None = None
        while position < len(payload):
            end = payload.find("\n", position)
            end = len(payload) if end < 0 else end
            line = payload[position:end]
            if not line.startswith(" " * indent) or line.startswith(" " * (indent + 1)):
                break
            line = line[indent:]
            if line in {"{}", "[]"} and kind is None:
                return json.loads(line), end
            block = re.fullmatch(r"\[Content Begin(=*): (.+)\]", line)
            if block:
                fence, label = block.groups()
                marker = f"\n{' ' * indent}[Content End{fence}: {label}]"
                stop = payload.find(marker, end)
                if stop < 0:
                    raise ValueError("Missing content end boundary.")
                child = payload[end + 1 : stop]
                position = stop + len(marker)
            else:
                match = re.fullmatch(
                    r'(-|[A-Za-z_][A-Za-z0-9_.-]*|"(?:[^"\\]|\\.)*"):(?: (.*))?',
                    line,
                )
                if match is None:
                    raise ValueError("Invalid key/value metadata.")
                label, raw = match.groups()
                position = end
                if raw is None:
                    child, position = fields(end + 1, indent + 2)
                else:
                    child = scalar(raw)
            entry_kind = "list" if label == "-" else "dict"
            if kind is not None and kind != entry_kind:
                raise ValueError("Mixed object and list entries.")
            kind = entry_kind
            if kind == "list":
                sequence.append(child)
            else:
                key = json.loads(label) if label.startswith('"') else label
                if key in result:
                    raise ValueError("Duplicate metadata field.")
                result[key] = child
            if position < len(payload) and payload[position] == "\n":
                position += 1
        if kind is None:
            raise ValueError("Empty metadata section.")
        return (sequence if kind == "list" else result), position

    value, position = fields(0, 0)
    if position != len(payload):
        raise ValueError("Unexpected trailing tool result data.")
    return value


def _decode_text_blocks(payload: str) -> Any:
    raw_header, position = json.JSONDecoder().raw_decode(payload)
    if not isinstance(raw_header, dict):
        raise ValueError("Invalid tool-text metadata.")
    header = cast(dict[str, Any], raw_header)
    if header.get("format") != MODEL_TEXT_FORMAT:
        raise ValueError("Unknown tool-text presentation format.")
    data: Any = header["metadata"]
    if not isinstance(header["text_blocks"], list):
        raise ValueError("Invalid tool-text block descriptors.")
    descriptors = cast(list[dict[str, Any]], header["text_blocks"])
    for index, descriptor in enumerate(descriptors, 1):
        begin = f"\n[Content Begin: {index}]\n"
        if not payload.startswith(begin, position):
            raise ValueError("Invalid tool-text block boundary.")
        position += len(begin)
        length = descriptor["characters"]
        if not isinstance(length, int) or isinstance(length, bool) or length < 0:
            raise ValueError("Invalid tool-text block length.")
        body = payload[position : position + length]
        position += length
        end = f"\n[Content End: {index}]"
        if not payload.startswith(end, position):
            raise ValueError("Invalid tool-text block length or end boundary.")
        position += len(end)
        path = descriptor["path"]
        if not isinstance(path, list) or not path:
            raise ValueError("Invalid tool-text field path.")
        if any(
            not isinstance(key, (str, int))
            or isinstance(key, bool)
            or (isinstance(key, int) and key < 0)
            for key in cast(list[Any], path)
        ):
            raise ValueError("Invalid tool-text field path element.")
        parent = data
        for key in cast(list[Any], path)[:-1]:
            parent = parent[key]
        if parent[path[-1]] != {"text_block": index}:
            raise ValueError("Tool-text block does not match its metadata placeholder.")
        parent[path[-1]] = body
    if position != len(payload):
        raise ValueError("Unexpected trailing tool-text data.")
    return data
