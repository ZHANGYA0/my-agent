"""Measure local durable-journal cost with synthetic SSE data, without network calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from pathlib import Path
from time import perf_counter

from my_agent.observability.api_capture import ApiCaptureStore


def measure(output: Path, count: int) -> None:
    output.mkdir(parents=True, exist_ok=False)
    store = ApiCaptureStore(output / "archive")
    writer = store.begin(
        method="POST",
        url="https://synthetic.test/responses",
        headers={},
        body=b'{"stream":true}',
        provider="synthetic-performance-test",
    )
    payload = b'event: response.output_text.delta\ndata: {"delta":"unchanged text"}\n\n'
    latencies: list[float] = []
    started = perf_counter()
    for _ in range(count):
        before = perf_counter()
        writer.received(payload)
        latencies.append((perf_counter() - before) * 1000)
    writer.finish("completed")
    row = store.get(writer.metadata["id"])
    result = {
        "chunks": count,
        "elapsed_seconds": perf_counter() - started,
        "mean_chunk_ms": statistics.mean(latencies),
        "median_chunk_ms": statistics.median(latencies),
        "p95_chunk_ms": sorted(latencies)[int((count - 1) * 0.95)],
        "stored_bytes": row["response_bytes"],
        "body_unchanged": row["response_sha256"] == hashlib.sha256(payload * count).hexdigest(),
        "journal": "SQLite WAL NORMAL; commit each chunk, sync at 250 ms / call boundaries",
        "capture_errors": store.capture_errors,
    }
    store.close()
    (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))
    assert result["body_unchanged"] and not result["capture_errors"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chunks", type=int, default=1000)
    arguments = parser.parse_args()
    if arguments.chunks < 1:
        parser.error("--chunks must be positive")
    measure(arguments.output, arguments.chunks)
