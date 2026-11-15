"""Run a bounded, local GAIA validation subset through the real Agent runtime.

This does not download the gated dataset or claim an official leaderboard score.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Literal, cast
from urllib.parse import unquote, urlsplit

from my_agent.application.service import RunView
from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.models import ApprovalDecision
from my_agent.evals.gaia import (
    GaiaCase,
    extract_final_answer,
    gaia_answer_matches,
    load_gaia_cases,
    select_gaia_cases,
)
from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.sandbox.wsl_bubblewrap import WslBubblewrapSandbox
from my_agent.tools.adapters.arquivo_search import ARQUIVO_SEARCH_URL
from my_agent.tools.adapters.exa_search import EXA_SEARCH_URL
from my_agent.tools.builtin.download import MAX_DOWNLOAD_BYTES
from my_agent.tools.builtin.files import resolve_workspace_path
from my_agent.tools.builtin.search import search_query
from my_agent.tools.external_protocol import WebSearchHit, WebSearchResult
from my_agent.tools.failures import PublicFileExistsError, ToolFailureCode
from my_agent.tools.network import validate_http_url

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROVIDER = Literal["demo", "openai", "deepseek", "volcengine", "anthropic", "compatible"]
SEARCH_BACKEND = Literal["exa", "searxng", "ddgs_bing"]
BENCHMARK_SOURCE_DENIAL_REASON = (
    "Benchmark source review did not approve this source. Answer keys, dataset copies "
    "and evaluation logs are not permitted evidence. Use independent primary sources; "
    "do not retry the same prohibited source."
)
_SAFE_SQLITE_ERROR_DETAILS = frozenset(
    {
        "database is locked",
        "database is busy",
        "database or disk is full",
        "disk i/o error",
        "unable to open database file",
        "database disk image is malformed",
    }
)
INSTRUCTIONS = (
    "Complete the user's task using available tools when needed. "
    "Research underlying facts and primary sources; do not search for GAIA question wording, "
    "task IDs, answer keys, or evaluation logs. "
    "For exact text in an image, read_image_text may help when available; verify any "
    "transcription against the pixels and preserve requested repeated occurrences. "
    "Finish with exactly one line: FINAL ANSWER: [the answer]. "
    "For a numeric quantity, output only the number, without thousands separators or "
    "units, even if the question names a measurement unit; include a unit only if the "
    "user explicitly asks for it in the final answer. "
    "For a list, use comma-separated elements. Do not put explanation after that line."
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path)
    parser.add_argument(
        "--limit",
        type=int,
        help=(
            "Maximum selected cases. Defaults to 5 for an unfiltered run; when explicit "
            "--task-id values are supplied, all requested IDs are selected unless this "
            "option is also supplied."
        ),
    )
    parser.add_argument("--level", type=int, choices=(1, 2, 3), action="append")
    parser.add_argument(
        "--task-id",
        action="append",
        default=[],
        help="Run only these exact task IDs; repeat the option for a diagnostic subset.",
    )
    parser.add_argument("--without-attachments", action="store_true")
    parser.add_argument("--provider", choices=PROVIDER.__args__, default="deepseek")
    parser.add_argument("--model")
    parser.add_argument(
        "--max-turns",
        type=int,
        default=200,
        help="Maximum model turns per case (default: 200).",
    )
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=18000,
        help="Total wall-time budget per case in seconds (default: 18000 / 300 minutes).",
    )
    parser.add_argument(
        "--sandbox-backend", choices=("local", "container", "wsl_bubblewrap"), default="local"
    )
    parser.add_argument(
        "--sandbox-wsl-python-environment",
        help="Absolute WSL path to a vetted Python environment mounted read-only in Bubblewrap.",
    )
    parser.add_argument(
        "--network-domain",
        action="append",
        default=[],
        help=("Allow one web domain; use '*' for open public web (private IPs remain blocked)."),
    )
    parser.add_argument(
        "--web-search-backend",
        choices=("exa", "searxng", "ddgs_bing"),
        help="Optional search provider; exa requires MY_AGENT_EXA_API_KEY.",
    )
    parser.add_argument(
        "--web-search-endpoint",
        help="Optional SearXNG JSON search endpoint; omit to reproduce runs without web_search.",
    )
    parser.add_argument(
        "--approve-web-reads",
        action="store_true",
        help=(
            "For benchmark runs only: approve exact HTTPS web_fetch/browser_render/"
            "Exa contents reads, configured HTTPS web_search queries, and bounded HTTPS "
            "downloads to a new path inside the case workspace."
        ),
    )
    parser.add_argument(
        "--deny-web-reads",
        action="store_true",
        help=(
            "Diagnostic run only: deny exact pending web tool calls so image/file reasoning "
            "can be tested without web evidence. Cannot be combined with --approve-web-reads."
        ),
    )
    parser.add_argument(
        "--deny-unreviewed-actions",
        action="store_true",
        help=(
            "For unattended benchmark runs: deny any exact pending approval not covered "
            "by the narrow approval allowlists, then let the Agent continue."
        ),
    )
    parser.add_argument(
        "--approve-attachment-audio",
        action="store_true",
        help=(
            "For benchmark runs only: approve transcription of this case's copied audio attachment."
        ),
    )
    parser.add_argument(
        "--approve-attachment-image-analysis",
        action="store_true",
        help=(
            "For benchmark runs only: approve vision analysis of this case's copied image "
            "attachment, never another workspace file."
        ),
    )
    parser.add_argument(
        "--approve-workspace-image-analysis",
        action="store_true",
        help=(
            "For benchmark runs only: approve vision analysis of an existing image inside "
            "the isolated case workspace."
        ),
    )
    parser.add_argument(
        "--approve-readonly-browser-interactions",
        action="store_true",
        help=(
            "For benchmark runs only: approve HTTPS browser interactions containing only "
            "click, wait, media seek, and workspace screenshot steps in the isolated case "
            "browser profile."
        ),
    )
    parser.add_argument(
        "--approve-sandboxed-commands",
        action="store_true",
        help=(
            "For benchmark runs only: approve R2 run_command inside a verified networkless sandbox."
        ),
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def _safe_task_directory(root: Path, task_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task_id):
        raise ValueError(f"Unsafe GAIA task_id: {task_id}")
    return root / task_id


def _prompt_for(case: GaiaCase, workspace: Path) -> str:
    if case.attachment is None:
        return case.question
    target = workspace / "attachment" / case.attachment.name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(case.attachment, target)
    return f"{case.question}\n\nAttached file in the workspace: attachment/{target.name}"


def reviewed_web_read_digest(
    view: RunView,
    *,
    web_search_backend: str | None = None,
    web_search_endpoint: str | None = None,
) -> str | None:
    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if (
        state.status.value != "paused"
        or state.pending_approval_stage != "approval"
        or call is None
        or preview is None
        or call.name
        not in {
            "web_fetch",
            "web_batch_check",
            "browser_render",
            "web_search",
            "web_archive_search",
            "exa_contents",
        }
        or preview.details.get("tool") != call.name
        or preview.details.get("arguments") != call.arguments
    ):
        return None
    scopes = preview.details.get("resource_scopes")
    if not isinstance(scopes, list):
        return None
    scope_items = cast(list[object], scopes)
    if not all(isinstance(scope, str) for scope in scope_items) or not set(
        cast(list[str], scope_items)
    ) <= {
        "network:http:read",
        "secret:reference",
        "workspace:browser-profile",
    }:
        return None
    if call.name == "web_batch_check":
        if set(cast(list[str], scope_items)) != {"network:http:read"}:
            return None
        raw_urls = call.arguments.get("urls")
        raw_needles = call.arguments.get("needles")
        if not isinstance(raw_urls, list) or not isinstance(raw_needles, list):
            return None
        url_items = cast(list[object], raw_urls)
        needle_items = cast(list[object], raw_needles)
        if not all(isinstance(item, str) for item in url_items) or not all(
            isinstance(item, str) for item in needle_items
        ):
            return None
        urls = cast(list[str], url_items)
        needles = cast(list[str], needle_items)
        if (
            not 1 <= len(urls) <= 100
            or len(set(urls)) != len(urls)
            or not 1 <= len(needles) <= 10
            or any(not needle.strip() for needle in needles)
        ):
            return None
        for item in urls:
            parsed_item = urlsplit(item)
            if (
                parsed_item.scheme != "https"
                or not parsed_item.hostname
                or parsed_item.username
                or parsed_item.password
                or parsed_item.hostname.lower() == "localhost"
                or parsed_item.hostname.lower().endswith(".local")
            ):
                return None
        url = urls[0]
    elif call.name == "web_archive_search":
        if set(cast(list[str], scope_items)) != {"network:http:read"}:
            return None
        query = call.arguments.get("query")
        original_url = call.arguments.get("url")
        if original_url is not None:
            if query is not None or not isinstance(original_url, str):
                return None
            # An archive identity is a query key, not the request destination.
            # Preserve HTTP identities: rewriting them can lose old captures.
            # The actual network destination below remains the fixed HTTPS API.
            try:
                validate_http_url(original_url)
            except ValueError:
                return None
        elif not isinstance(query, str) or not query.strip():
            return None
        url = ARQUIVO_SEARCH_URL
    elif call.name == "web_search":
        if set(cast(list[str], scope_items)) != {"network:http:read"}:
            return None
        try:
            search_query(call.arguments)
        except ValueError:
            return None
        if web_search_backend == "exa":
            url = EXA_SEARCH_URL
        elif web_search_backend == "ddgs_bing":
            url = "https://www.bing.com/search"
        else:
            url = web_search_endpoint
    else:
        if call.name == "exa_contents" and web_search_backend != "exa":
            return None
        url = call.arguments.get("url")
    if not isinstance(url, str):
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return None
    hostname = parsed.hostname.lower()
    if hostname == "localhost" or hostname.endswith(".local"):
        return None
    return preview.action_digest


def reviewed_web_denial_digest(view: RunView) -> str | None:
    """Identify an exact pending web action to deny in an offline diagnostic run."""

    digest = reviewed_unreviewed_denial_digest(view)
    if digest is None:
        return None
    call = view.state.pending_tool_call
    return (
        digest
        if call is not None
        and call.name
        in {
            "web_fetch",
            "web_batch_check",
            "browser_render",
            "web_search",
            "web_archive_search",
            "exa_contents",
            "web_download",
        }
        else None
    )


def benchmark_source_violation(arguments: object, task_id: str) -> bool:
    """Detect explicit benchmark lookups; not a complete leakage detector.

    Used only by the evaluation harness. It does not restrict ordinary Agent use,
    load gold answers, or claim to detect mirrors and incidental search snippets.
    """
    if isinstance(arguments, list):
        return any(
            benchmark_source_violation(item, task_id) for item in cast(list[object], arguments)
        )
    if not isinstance(arguments, dict):
        return False
    for key, value in cast(dict[str, object], arguments).items():
        if isinstance(value, (dict, list)):
            if benchmark_source_violation(cast(dict[str, object] | list[object], value), task_id):
                return True
        elif isinstance(value, str) and key in {"url", "query", "site"}:
            decoded = unquote(unquote(value)).casefold()
            if key == "query" and (
                task_id.casefold() in decoded
                or (
                    re.search(r"\bgaia\b", decoded)
                    and re.search(
                        r"\b(?:benchmark|questions?|dataset|validation|answers?)\b",
                        decoded,
                    )
                )
                or re.search(
                    r"\bgaia[\s_-]*(?:benchmark|questions?|dataset|validation|answers?)\b"
                    r"|answer\s*keys?\b|evaluation\s*logs?\b",
                    decoded,
                )
            ):
                return True
            if re.search(r"gaia[-_ ]benchmark|gaia[-_ ]subset[-_ ]benchmark", decoded):
                return True
            try:
                parsed = urlsplit(decoded)
            except ValueError:
                continue
            if key in {"url", "site"} and task_id.casefold() in decoded:
                return True
            if parsed.hostname == "huggingface.co" and parsed.path.startswith("/datasets/"):
                if re.search(r"benchmark|\bgaia(?:[_/.-]|$)", parsed.path):
                    return True
        # A URL list must be checked as URLs, not unlabelled arbitrary strings.
        if (
            key == "urls"
            and isinstance(value, list)
            and any(
                benchmark_source_violation({"url": item}, task_id)
                for item in cast(list[object], value)
                if isinstance(item, str)
            )
        ):
            return True
    return False


def reviewed_benchmark_source_denial_digest(view: RunView, task_id: str) -> str | None:
    """Deny an exact previewed web action before the harness can approve it."""
    digest = reviewed_unreviewed_denial_digest(view)
    call = view.state.pending_tool_call
    if (
        digest is None
        or call is None
        or call.name
        not in {
            "web_search",
            "web_fetch",
            "web_batch_check",
            "web_archive_search",
            "web_download",
            "exa_contents",
            "browser_render",
            "browser_interact",
        }
    ):
        return None
    return digest if benchmark_source_violation(call.arguments, task_id) else None


def filter_benchmark_search_result(
    result: WebSearchResult,
    task_id: str,
    audit_path: Path,
) -> WebSearchResult:
    """Remove identifiable benchmark hits before capture/context; keep an offline audit.

    Heuristic only: unknown mirrors without identifying markers may still pass.
    The audit is outside the Agent workspace, and no answer key is loaded.
    """
    retained: list[WebSearchHit] = []
    excluded: list[dict[str, object]] = []
    for hit in result.results:
        text = " ".join((hit.title, hit.url, hit.snippet)).casefold()
        explicit = benchmark_source_violation({"url": hit.url}, task_id)
        marker = (
            task_id.casefold() in text
            or re.search(r"\b(?:task_id|true_answer|ground_truth)\b", text)
            # Benchmark case walkthroughs can omit the benchmark's name.
            # Match explicit case labels, not a particular paper or task topic.
            or re.search(r"\berror\s+case\s+level\s*[123]\s*#\s*\d+\s+question\s*:", text)
            or (
                re.search(r"\bgaia\b", text)
                and re.search(r"\b(?:benchmark|dataset|answer[_ -]?key|validation)\b", text)
            )
        )
        if explicit or marker:
            excluded.append({"reason": "identifiable_benchmark_source", **hit.model_dump()})
        else:
            retained.append(hit)
    if excluded:
        with audit_path.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "query": result.query,
                        "excluded": excluded,
                        "retained_count": len(retained),
                        "created_at": datetime.now(UTC).isoformat(),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    return result.model_copy(update={"results": retained})


def reviewed_unreviewed_denial_digest(view: RunView) -> str | None:
    """Deny only the currently previewed action, never a changed tool call."""

    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if (
        state.status.value != "paused"
        or state.pending_approval_stage != "approval"
        or call is None
        or preview is None
        or preview.details.get("tool") != call.name
        or preview.details.get("arguments") != call.arguments
    ):
        return None
    return preview.action_digest


def reviewed_unreviewed_denial_reason(view: RunView, workspace: Path) -> str:
    """Explain a verified local guard without broadening approval or echoing inputs."""
    prefix = "Benchmark reviewer did not auto-approve this action. "
    call = view.state.pending_tool_call
    if call is not None and call.name == "web_download":
        destination = call.arguments.get("path")
        if isinstance(destination, str):
            try:
                target = resolve_workspace_path(workspace, destination)
                if target.exists() or target.is_symlink():
                    return (
                        prefix
                        + PublicFileExistsError(
                            ToolFailureCode.DESTINATION_ALREADY_EXISTS,
                        ).public_summary
                    )
            except (OSError, ValueError, PermissionError):
                pass
    return (
        prefix + "Use an allowed tool and a workspace-scoped, authorized action. "
        "No additional privileges were granted. Do not retry unchanged."
    )


def reviewed_web_download_digest(view: RunView, workspace: Path) -> str | None:
    """Approve only a bounded HTTPS download to a new file in this case's workspace."""

    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if (
        state.status.value != "paused"
        or state.pending_approval_stage != "approval"
        or call is None
        or preview is None
        or call.name != "web_download"
        or preview.details.get("tool") != call.name
        or preview.details.get("arguments") != call.arguments
        or set(preview.details.get("resource_scopes", []))
        != {"network:http:read", "workspace:write"}
    ):
        return None
    arguments = call.arguments
    if set(arguments) - {"url", "path", "timeout_seconds", "max_bytes"}:
        return None
    url = arguments.get("url")
    destination = arguments.get("path")
    max_bytes = arguments.get("max_bytes", 10_000_000)
    timeout = arguments.get("timeout_seconds", 30)
    if (
        not isinstance(url, str)
        or not isinstance(destination, str)
        or not destination.strip()
        or isinstance(max_bytes, bool)
        or not isinstance(max_bytes, int)
        or not 1_024 <= max_bytes <= MAX_DOWNLOAD_BYTES
        or isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 1 <= timeout <= 60
    ):
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return None
    hostname = parsed.hostname.lower()
    if hostname == "localhost" or hostname.endswith(".local"):
        return None
    if Path(destination).is_absolute():
        return None
    try:
        target = resolve_workspace_path(workspace, destination)
    except (OSError, ValueError, PermissionError):
        return None
    if target.exists() or target.is_symlink():
        return None
    return preview.action_digest


def reviewed_attachment_audio_digest(view: RunView, attachment_name: str | None) -> str | None:
    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if (
        state.status.value != "paused"
        or state.pending_approval_stage != "approval"
        or call is None
        or preview is None
        or call.name != "transcribe_audio"
        or attachment_name is None
        or Path(attachment_name).suffix.casefold() not in {".mp3", ".wav", ".m4a"}
        or call.arguments != {"path": f"attachment/{attachment_name}"}
        or preview.details.get("tool") != call.name
        or preview.details.get("arguments") != call.arguments
        or set(preview.details.get("resource_scopes", []))
        != {"workspace:read", "network:http:read", "secret:reference"}
    ):
        return None
    return preview.action_digest


def reviewed_attachment_image_digest(view: RunView, attachment_name: str | None) -> str | None:
    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if (
        state.status.value != "paused"
        or state.pending_approval_stage != "approval"
        or call is None
        or preview is None
        or call.name != "analyze_image"
        or attachment_name is None
        or Path(attachment_name).suffix.casefold() not in {".png", ".jpg", ".jpeg", ".webp"}
        or call.arguments.get("path") != f"attachment/{attachment_name}"
        or set(call.arguments) != {"path", "question"}
        or not isinstance(call.arguments.get("question"), str)
        or not 1 <= len(call.arguments["question"]) <= 1_000
        or preview.details.get("tool") != call.name
        or preview.details.get("arguments") != call.arguments
        or set(preview.details.get("resource_scopes", []))
        != {"workspace:read", "network:http:read", "secret:reference"}
    ):
        return None
    return preview.action_digest


def reviewed_workspace_image_digest(view: RunView, workspace: Path) -> str | None:
    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if (
        state.status.value != "paused"
        or state.pending_approval_stage != "approval"
        or call is None
        or preview is None
        or call.name != "analyze_image"
        or set(call.arguments) != {"path", "question"}
        or not isinstance(call.arguments.get("path"), str)
        or not isinstance(call.arguments.get("question"), str)
        or not 1 <= len(call.arguments["question"]) <= 1_000
        or preview.details.get("tool") != call.name
        or preview.details.get("arguments") != call.arguments
        or set(preview.details.get("resource_scopes", []))
        != {"workspace:read", "network:http:read", "secret:reference"}
    ):
        return None
    try:
        target = resolve_workspace_path(workspace, call.arguments["path"])
    except (OSError, ValueError):
        return None
    if not target.is_file() or target.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".webp"}:
        return None
    return preview.action_digest


def reviewed_readonly_browser_interaction_digest(
    view: RunView, workspace: Path | None = None
) -> str | None:
    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if (
        state.status.value != "paused"
        or state.pending_approval_stage != "approval"
        or call is None
        or preview is None
        or call.name != "browser_interact"
        or preview.details.get("tool") != call.name
        or preview.details.get("arguments") != call.arguments
        or set(preview.details.get("resource_scopes", []))
        != {
            "network:http:read",
            "browser:interact",
            "workspace:browser-profile",
            "workspace:write",
            "secret:reference",
        }
    ):
        return None
    url = call.arguments.get("url")
    raw_steps = call.arguments.get("steps")
    if not isinstance(url, str) or urlsplit(url).scheme != "https":
        return None
    if not isinstance(raw_steps, list):
        return None
    steps = cast(list[object], raw_steps)
    if not 1 <= len(steps) <= 20:
        return None
    for raw_step in steps:
        if not isinstance(raw_step, dict):
            return None
        step = cast(dict[str, object], raw_step)
        if step.get("action") not in {"click", "wait", "seek", "screenshot"}:
            return None
        action = step.get("action")
        if action in {"click", "seek"} and not isinstance(step.get("selector"), str):
            return None
        if action == "seek" and not isinstance(step.get("time_seconds"), (int, float)):
            return None
        if action == "screenshot":
            destination = step.get("destination")
            if workspace is None or not isinstance(destination, str):
                return None
            try:
                target = resolve_workspace_path(workspace, destination)
            except (OSError, ValueError):
                return None
            if target.exists() or target.suffix.casefold() != ".png":
                return None
        allowed_fields = {"action", "selector", "wait_ms"}
        if action == "seek":
            allowed_fields.add("time_seconds")
        elif action == "screenshot":
            allowed_fields.add("destination")
        if set(step) - allowed_fields:
            return None
    return preview.action_digest


def safe_harness_error_detail(error: Exception) -> str | None:
    """Record a whitelisted SQLite cause without persisting SQL or user data."""
    if type(error).__name__ != "OperationalError":
        return None
    original = getattr(error, "orig", error)
    detail = str(original).strip().casefold()
    return detail if detail in _SAFE_SQLITE_ERROR_DETAILS else None


def safe_harness_error_sites(error: Exception) -> list[dict[str, object]]:
    """Keep repository stack locations, never exception text, locals or source."""
    sites: list[dict[str, object]] = []
    current = error.__traceback__
    while current is not None:
        path = Path(current.tb_frame.f_code.co_filename).resolve()
        if path.is_relative_to(PROJECT_ROOT):
            relative = path.relative_to(PROJECT_ROOT).as_posix()
            if relative.startswith(("src/my_agent/", "scripts/")):
                sites.append({"file": relative, "line": current.tb_lineno})
                if len(sites) > 12:
                    del sites[0]
        current = current.tb_next
    return sites


def reviewed_sandboxed_command_digest(view: RunView, sandbox_backend: str) -> str | None:
    state = view.state
    call = state.pending_tool_call
    preview = state.pending_action_preview
    if (
        sandbox_backend not in {"container", "wsl_bubblewrap"}
        or state.status.value != "paused"
        or state.pending_approval_stage != "approval"
        or call is None
        or preview is None
        or call.name != "run_command"
        or preview.details.get("tool") != call.name
        or preview.details.get("arguments") != call.arguments
        or set(preview.details.get("resource_scopes", []))
        != {"workspace:read", "workspace:write", "process:execute"}
    ):
        return None
    return preview.action_digest


async def _run_case(
    case: GaiaCase,
    *,
    output_directory: Path,
    provider: PROVIDER,
    model: str | None,
    max_turns: int,
    max_seconds: float,
    network_domains: list[str],
    web_search_backend: SEARCH_BACKEND | None,
    web_search_endpoint: str | None,
    approve_web_reads: bool,
    deny_web_reads: bool = False,
    deny_unreviewed_actions: bool = False,
    sandbox_backend: Literal["local", "container", "wsl_bubblewrap"] = "local",
    sandbox_wsl_python_environment: str | None = None,
    approve_attachment_audio: bool = False,
    approve_attachment_image_analysis: bool = False,
    approve_workspace_image_analysis: bool = False,
    approve_readonly_browser_interactions: bool = False,
    approve_sandboxed_commands: bool = False,
) -> tuple[dict[str, object], dict[str, str]]:
    task_root = _safe_task_directory(output_directory / "cases", case.task_id)
    workspace = task_root / "workspace"
    workspace.mkdir(parents=True, exist_ok=False)
    prompt = _prompt_for(case, workspace)
    settings = Settings(
        provider=provider,
        model=model,
        workspace=workspace,
        database_url=f"sqlite+aiosqlite:///{(task_root / 'events.db').as_posix()}",
        max_turns=max_turns,
        max_wall_time_seconds=max_seconds,
        terminal_synthesis_enabled=False,
        network_allowed_domains=network_domains,
        web_search_backend=web_search_backend,
        web_search_endpoint=web_search_endpoint,
        sandbox_backend=sandbox_backend,
        sandbox_wsl_python_environment=sandbox_wsl_python_environment,
    )
    components = await build_container(
        settings,
        web_search_result_filter=lambda result: filter_benchmark_search_result(
            result,
            case.task_id,
            task_root / "search_source_exclusions.jsonl",
        ),
    )
    started = perf_counter()
    reviewed_web_approvals = 0
    reviewed_download_approvals = 0
    reviewed_web_denials = 0
    reviewed_unreviewed_denials = 0
    reviewed_audio_approvals = 0
    reviewed_image_approvals = 0
    reviewed_command_approvals = 0
    reviewed_benchmark_source_denials = 0
    try:
        view = await components.service.start(
            prompt,
            model=settings.resolved_model,
            instructions=INSTRUCTIONS,
        )
        # Each model turn can propose multiple R2 actions. Bound approval/denial
        # resumptions by the run's turn budget without treating 24 as a magic cap.
        for _ in range(max(24, max_turns * 4)):
            integrity_digest = reviewed_benchmark_source_denial_digest(view, case.task_id)
            if integrity_digest is not None:
                reviewed_benchmark_source_denials += 1
                view = await components.service.resume(
                    view.state.run_id,
                    ApprovalDecision.DENY,
                    action_digest=integrity_digest,
                    denial_reason=BENCHMARK_SOURCE_DENIAL_REASON,
                )
                continue
            denial_digest = reviewed_web_denial_digest(view) if deny_web_reads else None
            if denial_digest is not None:
                reviewed_web_denials += 1
                view = await components.service.resume(
                    view.state.run_id,
                    ApprovalDecision.DENY,
                    action_digest=denial_digest,
                    denial_reason=(
                        "Benchmark policy disables web reads in this run; use local evidence."
                    ),
                )
                continue
            web_digest = (
                reviewed_web_read_digest(
                    view,
                    web_search_backend=settings.resolved_web_search_backend,
                    web_search_endpoint=web_search_endpoint,
                )
                if approve_web_reads
                else None
            )
            download_digest = (
                reviewed_web_download_digest(view, workspace) if approve_web_reads else None
            )
            audio_digest = (
                reviewed_attachment_audio_digest(
                    view, case.attachment.name if case.attachment else None
                )
                if approve_attachment_audio
                else None
            )
            image_digest = (
                reviewed_attachment_image_digest(
                    view, case.attachment.name if case.attachment else None
                )
                if approve_attachment_image_analysis
                else None
            )
            workspace_image_digest = (
                reviewed_workspace_image_digest(view, workspace)
                if approve_workspace_image_analysis
                else None
            )
            browser_interaction_digest = (
                reviewed_readonly_browser_interaction_digest(view, workspace)
                if approve_readonly_browser_interactions
                else None
            )
            command_digest = (
                reviewed_sandboxed_command_digest(view, sandbox_backend)
                if approve_sandboxed_commands
                else None
            )
            digest = (
                web_digest
                or download_digest
                or audio_digest
                or image_digest
                or workspace_image_digest
                or browser_interaction_digest
                or command_digest
            )
            if digest is None:
                unreviewed_digest = (
                    reviewed_unreviewed_denial_digest(view) if deny_unreviewed_actions else None
                )
                if unreviewed_digest is not None:
                    reviewed_unreviewed_denials += 1
                    view = await components.service.resume(
                        view.state.run_id,
                        ApprovalDecision.DENY,
                        action_digest=unreviewed_digest,
                        denial_reason=reviewed_unreviewed_denial_reason(view, workspace),
                    )
                    continue
                break
            reviewed_web_approvals += int(web_digest is not None)
            reviewed_download_approvals += int(download_digest is not None)
            reviewed_audio_approvals += int(audio_digest is not None)
            reviewed_image_approvals += int(
                image_digest is not None or workspace_image_digest is not None
            )
            reviewed_command_approvals += int(command_digest is not None)
            view = await components.service.resume(
                view.state.run_id,
                ApprovalDecision.APPROVE,
                action_digest=digest,
            )
    finally:
        await components.close()

    final_model_text = next(
        (
            event.payload.get("final_text")
            for event in reversed(view.events)
            if event.type.value == "model.completed"
            and isinstance(event.payload.get("final_text"), str)
        ),
        None,
    )
    answer = extract_final_answer(
        view.state.output,
        structured_final_text=final_model_text,
    )
    status = view.state.status.value
    correct = (
        status == "completed" and answer is not None and gaia_answer_matches(answer, case.answer)
    )
    result: dict[str, object] = {
        "task_id": case.task_id,
        "level": case.level,
        "status": status,
        "model": settings.resolved_model,
        "correct": correct,
        "format_ok": answer is not None,
        "run_id": str(view.state.run_id),
        "input_tokens": view.state.usage.input_tokens,
        "output_tokens": view.state.usage.output_tokens,
        "duration_ms": round((perf_counter() - started) * 1_000, 2),
        "approval_required": status == "paused",
        "reviewed_web_approvals": reviewed_web_approvals,
        "reviewed_download_approvals": reviewed_download_approvals,
        "reviewed_web_denials": reviewed_web_denials,
        "reviewed_unreviewed_denials": reviewed_unreviewed_denials,
        "reviewed_audio_approvals": reviewed_audio_approvals,
        "reviewed_image_approvals": reviewed_image_approvals,
        "reviewed_command_approvals": reviewed_command_approvals,
        "reviewed_benchmark_source_denials": reviewed_benchmark_source_denials,
    }
    if status == "failed" and any(
        event.type.value == "model.failed"
        and "AccountQuotaExceeded" in str(event.payload.get("error", ""))
        for event in view.events
    ):
        result["external_blocker"] = "provider_quota"
    prediction = {"task_id": case.task_id, "model_answer": answer or ""}
    return result, prediction


async def sandbox_python_inventory(sandbox: SandboxBackend, cwd: Path) -> dict[str, object]:
    """Record versions inside the actual sandbox, never host credentials or pip URLs."""
    result = await sandbox.execute(
        CommandRequest(
            executable="python3",
            cwd=cwd,
            workspace_access="read",
            timeout_seconds=10,
            arguments=[
                "-c",
                "import sys,json,importlib.metadata as m; "
                "print(json.dumps({'python':sys.version,'packages':dict(sorted("
                "(d.metadata['Name'],d.version) for d in m.distributions()))}))",
            ],
        )
    )
    if result.exit_code != 0 or result.timed_out or result.truncated:
        raise RuntimeError("Sandbox Python inventory could not be recorded.")
    try:
        parsed: object = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("Sandbox Python inventory was invalid.") from None
    if not isinstance(parsed, dict):
        raise RuntimeError("Sandbox Python inventory was invalid.")
    data = cast(dict[str, object], parsed)
    packages = data.get("packages")
    if not isinstance(data.get("python"), str) or not isinstance(packages, dict):
        raise RuntimeError("Sandbox Python inventory was invalid.")
    package_items = cast(dict[object, object], packages)
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in package_items.items()):
        raise RuntimeError("Sandbox Python inventory was invalid.")
    return {"python": data["python"], "packages": packages}


async def run(arguments: argparse.Namespace) -> int:
    deny_web_reads = bool(getattr(arguments, "deny_web_reads", False))
    deny_unreviewed_actions = bool(getattr(arguments, "deny_unreviewed_actions", False))
    if deny_web_reads and bool(arguments.approve_web_reads):
        raise ValueError("--deny-web-reads cannot be combined with --approve-web-reads.")
    sandbox_backend = cast(
        Literal["local", "container", "wsl_bubblewrap"],
        getattr(arguments, "sandbox_backend", "local"),
    )
    approve_sandboxed_commands = bool(getattr(arguments, "approve_sandboxed_commands", False))
    python_inventory: dict[str, object] | None = None
    if approve_sandboxed_commands and sandbox_backend == "local":
        raise ValueError("Benchmark command approval requires an isolated sandbox backend.")
    if approve_sandboxed_commands and sandbox_backend == "container":
        docker_check = await asyncio.to_thread(
            subprocess.run,
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if docker_check.returncode != 0:
            raise RuntimeError("Benchmark command approval requires a running Docker daemon.")
    if approve_sandboxed_commands and sandbox_backend == "wsl_bubblewrap":
        import tempfile

        with tempfile.TemporaryDirectory(prefix="my-agent-sandbox-check-") as temporary:
            probe = WslBubblewrapSandbox(
                Path(temporary),
                python_environment=getattr(arguments, "sandbox_wsl_python_environment", None),
            )
            check = await probe.execute(
                CommandRequest(
                    executable="python3",
                    arguments=[
                        "-c",
                        "import os,socket; assert not os.path.exists('/mnt/c'); "
                        "assert not os.path.exists('/home'); "
                        "assert 'WSL_INTEROP' not in os.environ; "
                        "assert os.statvfs('/workspace').f_flag & os.ST_RDONLY; "
                        "assert socket.socket().connect_ex(('1.1.1.1',80)) != 0; "
                        "print('isolated')",
                    ],
                    cwd=Path(temporary),
                    workspace_access="read",
                    timeout_seconds=10,
                )
            )
            if check.exit_code != 0 or check.stdout.strip() != "isolated":
                raise RuntimeError("WSL Bubblewrap isolation preflight failed.")
            python_inventory = await sandbox_python_inventory(probe, Path(temporary))
    root = cast(Path, arguments.dataset_root).resolve()
    metadata = cast(Path, arguments.metadata).resolve()
    # Validate attachment presence only after filtering to the requested level/task
    # subset. A Level 1 run must not require Level 2/3 files.
    loaded = load_gaia_cases(metadata, root, require_attachments=False)
    requested_ids = set(cast(list[str], getattr(arguments, "task_id", [])))
    if requested_ids:
        available_ids = {case.task_id for case in loaded}
        if missing := requested_ids - available_ids:
            raise ValueError(f"Unknown GAIA task IDs: {', '.join(sorted(missing))}")
        loaded = [case for case in loaded if case.task_id in requested_ids]
    explicit_limit = cast(int | None, arguments.limit)
    effective_limit = (
        explicit_limit if explicit_limit is not None else len(requested_ids) if requested_ids else 5
    )
    cases = select_gaia_cases(
        loaded,
        limit=effective_limit,
        levels=set(cast(list[int], arguments.level)) if arguments.level else None,
        without_attachments=bool(arguments.without_attachments),
    )
    if not cases:
        raise ValueError("No GAIA validation cases matched the selection.")
    missing = [case.task_id for case in cases if case.attachment and not case.attachment.is_file()]
    if missing:
        raise ValueError(f"Missing GAIA attachments for selected tasks: {', '.join(missing)}")
    selected_ids = [case.task_id for case in cases]
    network_domains = list(cast(list[str], arguments.network_domain))
    web_search_backend = cast(SEARCH_BACKEND | None, getattr(arguments, "web_search_backend", None))
    web_search_endpoint = cast(str | None, getattr(arguments, "web_search_endpoint", None))
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_directory = (
        cast(Path, arguments.output_directory).resolve()
        if arguments.output_directory is not None
        else PROJECT_ROOT / "workspace" / "public-benchmarks" / "gaia" / timestamp
    )
    manifest_settings = Settings(
        provider=cast(PROVIDER, arguments.provider),
        model=cast(str | None, arguments.model),
        web_search_backend=web_search_backend,
        web_search_endpoint=web_search_endpoint,
    )
    output_directory.mkdir(parents=True, exist_ok=False)
    manifest = {
        "schema_version": 1,
        "benchmark": "GAIA validation local subset",
        "official_leaderboard_score": False,
        "dataset_root": str(root),
        "metadata": str(metadata),
        "metadata_sha256": hashlib.sha256(metadata.read_bytes()).hexdigest(),
        "selected_task_ids": selected_ids,
        "without_attachments": bool(arguments.without_attachments),
        "provider": arguments.provider,
        "model": manifest_settings.resolved_model,
        "max_turns": arguments.max_turns,
        "max_seconds": arguments.max_seconds,
        "terminal_synthesis_enabled": False,
        "network_allowed_domains": network_domains,
        "web_search_backend": manifest_settings.resolved_web_search_backend,
        "web_search_configured": manifest_settings.resolved_web_search_backend is not None,
        "approve_web_reads": bool(arguments.approve_web_reads),
        "deny_web_reads": deny_web_reads,
        "deny_unreviewed_actions": deny_unreviewed_actions,
        "benchmark_source_guard": "explicit_queries_and_filtered_search_hits_v3",
        "approve_attachment_audio": bool(getattr(arguments, "approve_attachment_audio", False)),
        "approve_attachment_image_analysis": bool(
            getattr(arguments, "approve_attachment_image_analysis", False)
        ),
        "approve_workspace_image_analysis": bool(
            getattr(arguments, "approve_workspace_image_analysis", False)
        ),
        "approve_readonly_browser_interactions": bool(
            getattr(arguments, "approve_readonly_browser_interactions", False)
        ),
        "approve_sandboxed_commands": approve_sandboxed_commands,
        "sandbox_backend": sandbox_backend,
        "sandbox_wsl_python_environment": getattr(
            arguments, "sandbox_wsl_python_environment", None
        ),
        "sandbox_python_inventory": python_inventory,
        "sandbox_dependency_spec_sha256": hashlib.sha256(
            (PROJECT_ROOT / "scripts" / "wsl-sandbox-requirements.txt").read_bytes()
        ).hexdigest()
        if python_inventory is not None
        else None,
        "git_commit": _git_commit(),
        "code_snapshot_sha256": _code_snapshot_sha256(),
        "started_at": datetime.now(UTC).isoformat(),
        "dry_run": bool(arguments.dry_run),
    }
    (output_directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if arguments.dry_run:
        print(
            json.dumps({"manifest": str(output_directory / "manifest.json"), "count": len(cases)})
        )
        return 0

    results: list[dict[str, object]] = []
    predictions: list[dict[str, str]] = []
    interrupted_reason: str | None = None
    for case in cases:
        try:
            result, prediction = await _run_case(
                case,
                output_directory=output_directory,
                provider=cast(PROVIDER, arguments.provider),
                model=cast(str | None, arguments.model),
                max_turns=cast(int, arguments.max_turns),
                max_seconds=cast(float, arguments.max_seconds),
                network_domains=network_domains,
                web_search_backend=web_search_backend,
                web_search_endpoint=web_search_endpoint,
                approve_web_reads=bool(arguments.approve_web_reads),
                deny_web_reads=deny_web_reads,
                deny_unreviewed_actions=deny_unreviewed_actions,
                sandbox_backend=sandbox_backend,
                sandbox_wsl_python_environment=getattr(
                    arguments, "sandbox_wsl_python_environment", None
                ),
                approve_attachment_audio=bool(
                    getattr(arguments, "approve_attachment_audio", False)
                ),
                approve_attachment_image_analysis=bool(
                    getattr(arguments, "approve_attachment_image_analysis", False)
                ),
                approve_workspace_image_analysis=bool(
                    getattr(arguments, "approve_workspace_image_analysis", False)
                ),
                approve_readonly_browser_interactions=bool(
                    getattr(arguments, "approve_readonly_browser_interactions", False)
                ),
                approve_sandboxed_commands=approve_sandboxed_commands,
            )
        except Exception as exc:
            result: dict[str, object] = {
                "task_id": case.task_id,
                "level": case.level,
                "status": "harness_error",
                "correct": False,
                "error_type": type(exc).__name__,
            }
            safe_detail = safe_harness_error_detail(exc)
            if safe_detail is not None:
                result["error_detail"] = safe_detail
            result["error_sites"] = safe_harness_error_sites(exc)
            prediction = {"task_id": case.task_id, "model_answer": ""}
        results.append(result)
        predictions.append(prediction)
        _write_progress(output_directory, results, predictions)
        if result.get("external_blocker") == "provider_quota":
            # A multi-hour account quota cannot be cleared inside a bounded
            # case run. Preserve the partial batch instead of scoring all
            # subsequent tasks as failures from the same external condition.
            interrupted_reason = "provider_quota"
            break

    summary = {
        "selected": len(cases),
        "recorded": len(results),
        "correct": sum(result["correct"] is True for result in results),
        "paused": sum(result["status"] == "paused" for result in results),
        "harness_errors": sum(result["status"] == "harness_error" for result in results),
        "interrupted_reason": interrupted_reason,
        "report": str(output_directory / "results.json"),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["harness_errors"] == 0 and interrupted_reason is None else 1


def _write_progress(
    output_directory: Path,
    results: list[dict[str, object]],
    predictions: list[dict[str, str]],
) -> None:
    (output_directory / "results.json").write_text(
        json.dumps({"cases": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output_directory / "predictions.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in predictions),
        encoding="utf-8",
    )


def _git_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _code_snapshot_sha256() -> str:
    """Fingerprint local executable sources even when Git has uncommitted changes."""

    sources = sorted(
        path
        for path in (PROJECT_ROOT / "src" / "my_agent").rglob("*")
        if path.is_file() and path.suffix in {".py", ".md"}
    )
    sources.extend(
        [
            PROJECT_ROOT / "scripts" / "run_gaia_eval.py",
            PROJECT_ROOT / "pyproject.toml",
            PROJECT_ROOT / "uv.lock",
        ]
    )
    digest = hashlib.sha256()
    for path in sorted(sources):
        digest.update(path.relative_to(PROJECT_ROOT).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def main() -> None:
    raise SystemExit(asyncio.run(run(parse_args())))


if __name__ == "__main__":
    main()
