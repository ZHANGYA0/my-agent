"""Lossless model-facing text presentation, separate from stored tool JSON.

Metadata stays structured. Text blocks keep exact source characters; lengths,
not delimiters inside source text, define their boundaries for diagnostic readers.
This decoder is not an authorization or provenance check.
"""

from __future__ import annotations

import json
from typing import Any, cast

MODEL_TEXT_PREFIX = "[Tool Result Metadata]\n"
MODEL_TEXT_FORMAT = "tool-text-v1"
_TEXT_KEYS = frozenset({
    "body", "html", "content", "stdout", "stderr", "text", "excerpt", "context",
})


def render_tool_result(value: Any) -> str:
    """Render a copy only; tool schemas and persisted outputs remain unchanged."""
    original_text = value if isinstance(value, str) else None
    if isinstance(value, str):
        if value.startswith(MODEL_TEXT_PREFIX):
            # Context preflight and final assembly can both project the same item.
            try:
                decode_tool_result(value)
                return value
            except ValueError:
                pass
        try:
            parsed: Any = json.loads(value)
        except (ValueError, RecursionError):
            return value
        if not isinstance(parsed, (dict, list)):
            return value
        value = cast(dict[str, Any] | list[Any], parsed)
    blocks: list[tuple[list[str | int], str]] = []

    def separate(node: Any, path: list[str | int]) -> Any:
        if isinstance(node, dict):
            return {key: separate(child, [*path, key])
                    for key, child in cast(dict[str, Any], node).items()}
        if isinstance(node, list):
            return [separate(child, [*path, index])
                    for index, child in enumerate(cast(list[Any], node))]
        if isinstance(node, str) and node and (
            (path and path[-1] in _TEXT_KEYS) or "\n" in node or len(node) > 512
        ):
            blocks.append((path, node))
            return {"text_block": len(blocks)}
        return node

    metadata = separate(value, [])
    # Small structured results without textual bodies do not need another envelope.
    if not blocks:
        return (original_text if original_text is not None
                else json.dumps(value, ensure_ascii=False, default=str))
    header = {
        "format": MODEL_TEXT_FORMAT,
        "metadata": metadata,
        "text_blocks": [{"path": path, "characters": len(text)} for path, text in blocks],
    }
    output = MODEL_TEXT_PREFIX + json.dumps(header, ensure_ascii=False, default=str, indent=2)
    for index, (_, text) in enumerate(blocks, 1):
        output += f"\n[Content Begin: {index}]\n{text}\n[Content End: {index}]"
    return output


def decode_tool_result(text: str) -> Any:
    """Read model presentation for adapters/diagnostics; also accept legacy JSON."""
    if not text.startswith(MODEL_TEXT_PREFIX):
        return json.loads(text)
    try:
        return _decode_text_blocks(text[len(MODEL_TEXT_PREFIX):])
    except (KeyError, IndexError, TypeError, RecursionError) as error:
        raise ValueError("Invalid tool-text presentation.") from error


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
        body = payload[position:position + length]
        position += length
        end = f"\n[Content End: {index}]"
        if not payload.startswith(end, position):
            raise ValueError("Invalid tool-text block length or end boundary.")
        position += len(end)
        path = descriptor["path"]
        if not isinstance(path, list) or not path:
            raise ValueError("Invalid tool-text field path.")
        if any(not isinstance(key, (str, int)) or isinstance(key, bool)
               or (isinstance(key, int) and key < 0) for key in cast(list[Any], path)):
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
