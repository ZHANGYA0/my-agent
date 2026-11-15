from __future__ import annotations

import pytest

from scripts.probe_image_transport import wire_variants


def test_only_image_carrier_changes_without_modifying_pixels_or_budget() -> None:
    image = {"type": "input_image", "image_url": "data:image/png;base64,fixture", "detail": "high"}
    arguments = {
        "input": [
            {"role": "user", "content": "Describe the visible text."},
            {"type": "function_call", "name": "view_image", "call_id": "x"},
            {"type": "function_call_output", "call_id": "x", "output": [image]},
        ],
        "model": "test",
        "max_output_tokens": 4096,
    }
    variants = wire_variants(arguments)
    assert variants["tool_output"] is arguments
    alternate = variants["user_message"]
    assert alternate["input"][0] == arguments["input"][0]
    assert alternate["input"][1]["content"][-1] == image
    assert alternate["max_output_tokens"] == 4096
    assert len(arguments["input"]) == 3


def test_probe_rejects_text_only_image_references() -> None:
    with pytest.raises(ValueError, match="actual image pixels"):
        wire_variants({"input": [{}, {"type": "function_call"}, {"output": []}]})
