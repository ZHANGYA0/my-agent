"""Record a small, repeatable live smoke test for the DDGS Bing adapter."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from my_agent.tools.adapters.ddgs_bing_search import DdgsBingSearchClient

QUERIES = (
    ("Python official documentation", "en"),
    ("中国国家图书馆 官网", "zh-CN"),
    ("site:who.int malaria fact sheet", "en"),
)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    client = DdgsBingSearchClient(allowed_domains=("www.bing.com",))
    observations: list[dict[str, object]] = []
    for query, language in QUERIES:
        started = monotonic()
        try:
            result = await client.search(
                query, max_results=3, language=language, timeout_seconds=args.timeout
            )
            observation: dict[str, object] = {
                "query": query,
                "status": "ok" if result.results else "empty",
                "results": [
                    {"title": item.title, "url": item.url, "snippet_length": len(item.snippet)}
                    for item in result.results
                ],
            }
        except Exception as error:
            observation = {
                "query": query,
                "status": "error",
                "error_type": type(error).__name__,
                "error": str(error),
            }
        observation["elapsed_seconds"] = round(monotonic() - started, 2)
        observations.append(observation)
        print(json.dumps(observation, ensure_ascii=False), flush=True)
    report = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "backend": "ddgs_bing",
        "timeout_seconds": args.timeout,
        "observations": observations,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    asyncio.run(main())
