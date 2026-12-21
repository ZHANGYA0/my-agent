"""Direct unit-level validation of the installed Hermes serializer; no model requests."""

import json
import os
import sys
from pathlib import Path

base = (
    Path(__file__).resolve().parents[3]
    / "workspace"
    / os.getenv("PAIRED_RUN", "paired-bench-20261218")
)
sys.path.insert(0, str(base / "hermes"))
from agent.context_compressor import ContextCompressor  # noqa: E402
from agent.context_compressor_typed_input import typed_summary_messages  # noqa: E402


def main():
    # This method reads the content constants from the class, no API initialization needed.
    compressor = object.__new__(ContextCompressor)
    rows = []
    for data in json.load(sys.stdin):
        text = data["text"]
        turns = [
            dict(
                role="assistant",
                content=text,
                tool_calls=[
                    dict(
                        id="ref1",
                        type="function",
                        function=dict(name="read_file", arguments='{"path":"log.txt"}'),
                    )
                ],
            ),
            dict(role="tool", tool_call_id="ref1", content="Checkpoint confirmed."),
        ]
        records = compressor._serialize_records_for_summary(turns)
        msgs = typed_summary_messages(
            turns,
            records,
            [(0, records)],
            lambda _: False,
            compressor._render_tool_args_for_summary,
        )
        code = data["code"]
        marker = text.index(code)
        expected = (
            marker + len(code) <= compressor._CONTENT_HEAD
            or marker >= len(text) - compressor._CONTENT_TAIL
        )
        visible = code in json.dumps(msgs)
        assert visible == expected
        rows.append(
            dict(
                seed=data["seed"],
                position=data["position"],
                chars=len(text),
                offset=marker,
                in_record=code in records[0],
                in_typed=visible,
            )
        )
    print(json.dumps(rows))


if __name__ == "__main__":
    main()
