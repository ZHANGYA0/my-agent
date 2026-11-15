"""Audit a public document through existing search/download/local-reader tools.

This is a human-selected source availability probe, not an autonomous benchmark pass.
No answer key or LLM is used. API keys remain in Settings and are never serialized.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from my_agent.composition.settings import Settings
from my_agent.tools.adapters.exa_search import ExaSearchClient
from my_agent.tools.adapters.httpx_web import HttpxWebClient
from my_agent.tools.builtin.download import WebDownloadTool
from my_agent.tools.builtin.files import InspectFileTool
from my_agent.tools.builtin.images import ViewImageTool
from my_agent.tools.builtin.workspace import SearchWorkspaceTextTool
from my_agent.tools.protocol import ToolExecutionContext


async def run(args: argparse.Namespace) -> None:
    directory = args.output_directory.resolve()
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
    record: dict[str, object] = {
        "created_at": datetime.now(UTC).isoformat(),
        "diagnostic_only": True,
        "llm_called": False,
        "source_selection": "human_availability_audit",
        "url": args.url,
        "discovery_query": args.discovery_query,
        "document_query": args.document_query,
        "image_only": args.image_only,
        "max_bytes": args.max_bytes,
        "script_sha256": hashlib.sha256(
            await asyncio.to_thread(Path(__file__).read_bytes)
        ).hexdigest(),
    }
    await asyncio.to_thread(
        (directory / "plan.json").write_text,
        json.dumps(record, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    context = ToolExecutionContext(run_id=uuid4(), workspace=directory)
    if args.discovery_query:
        settings = Settings()
        if settings.exa_api_key is None:
            raise RuntimeError("Exa key unavailable.")
        search = ExaSearchClient(settings.exa_api_key.get_secret_value(), allowed_domains=("*",))
        result = await search.search(
            args.discovery_query, max_results=10, language=None, timeout_seconds=30
        )
        record["search"] = result.model_dump(mode="json")
        await asyncio.to_thread(
            (directory / "search.json").write_text,
            json.dumps(record["search"], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    try:
        destination = "document.jpg" if args.image_only else "document.pdf"
        record["download"] = await WebDownloadTool(
            HttpxWebClient(
                allowed_domains=("*",),
            )
        ).execute(
            {
                "url": args.url,
                "path": destination,
                "max_bytes": args.max_bytes,
                "timeout_seconds": 60,
            },
            context,
        )
        if args.image_only:
            record["image"] = await ViewImageTool().execute({"path": destination}, context)
            record["status"] = "success"
        else:
            await inspect_pdf(record, args.document_query, context)
    except (ValueError, RuntimeError, TimeoutError, PermissionError) as error:
        record.update(status="failed", error_type=type(error).__name__, error=str(error))
    record["finished_at"] = datetime.now(UTC).isoformat()
    await asyncio.to_thread(
        (directory / "result.json").write_text,
        json.dumps(record, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"status": record["status"], "directory": str(directory)}))


async def inspect_pdf(record: dict[str, object], query: str, context: ToolExecutionContext) -> None:
    record["boundary"] = await InspectFileTool().execute(
        {
            "path": "document.pdf",
            "start": 1,
            "limit": 3,
            "max_chars": 12000,
        },
        context,
    )
    pages: list[object] = []
    search_arguments: dict[str, object] = {
        "path": "document.pdf",
        "query": query,
        "case_sensitive": False,
        "max_pdf_pages_scanned": 100,
    }
    for _ in range(10):
        found = await SearchWorkspaceTextTool().execute(search_arguments, context)
        pages.append(found)
        if found["next_cursor"] is None:
            break
        search_arguments["cursor"] = found["next_cursor"]
    record.update(status="success", document_search=pages)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--discovery-query")
    parser.add_argument("--document-query")
    parser.add_argument("--image-only", action="store_true")
    parser.add_argument(
        "--max-bytes", type=int, choices=(25_000_000, 50_000_000), default=25_000_000
    )
    args = parser.parse_args()
    if not args.image_only and not args.document_query:
        parser.error("PDF inspection requires --document-query.")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
