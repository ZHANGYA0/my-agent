"""通过 Sandbox 执行固定只读 Git 命令并返回可审阅 diff。"""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

from my_agent.domain.models import RiskLevel, ToolSpec
from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.builtin.files import resolve_workspace_path
from my_agent.tools.protocol import ToolExecutionContext, ToolProgress


class InspectGitChangesTool:
    def __init__(self, sandbox: SandboxBackend) -> None:
        self._sandbox = sandbox

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="inspect_git_changes",
            description=(
                "Inspect Git status and a unified diff for the current workspace through the "
                "configured Sandbox. This never stages, commits, resets, or pushes changes."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 50,
                        "uniqueItems": True,
                    },
                    "include_untracked": {"type": "boolean", "default": True},
                    "max_chars": {
                        "type": "integer",
                        "minimum": 1_000,
                        "maximum": 100_000,
                        "default": 60_000,
                    },
                },
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "status": {"type": "array", "items": {"type": "object"}},
                    "diff": {"type": "string"},
                    "truncated": {"type": "boolean"},
                },
                "required": ["status", "diff", "truncated"],
                "additionalProperties": False,
            },
            risk_level=RiskLevel.R0_READ_ONLY,
            resource_scopes=["workspace:read", "version_control:read"],
            timeout_seconds=30,
            max_concurrency=2,
            max_result_bytes=150_000,
        )

    async def execute(
        self, arguments: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        root = context.workspace.resolve()
        paths = [self._validated_path(root, str(value)) for value in arguments.get("paths", [])]
        include_untracked = bool(arguments.get("include_untracked", True))
        max_chars = int(arguments.get("max_chars", 60_000))
        pathspec = ["--", *paths] if paths else []
        await context.report_progress(
            ToolProgress(completed=0, total=2, unit="git_command", message="status")
        )
        status_result = await self._sandbox.execute(
            CommandRequest(
                executable="git",
                arguments=[
                    "--no-pager",
                    "--no-optional-locks",
                    "--literal-pathspecs",
                    "-c",
                    "core.fsmonitor=false",
                    "-c",
                    "core.untrackedCache=false",
                    "status",
                    "--porcelain=v1",
                    "-z",
                    "--untracked-files=all",
                    *pathspec,
                ],
                cwd=root,
                environment={"GIT_TERMINAL_PROMPT": "0"},
                workspace_access="read",
                timeout_seconds=30,
            )
        )
        if status_result.exit_code != 0:
            raise RuntimeError(f"git status failed: {status_result.stderr.strip()[:500]}")
        all_status = [
            item for item in _parse_porcelain(status_result.stdout)
            if _status_path_allowed(root, item)
        ]
        status = all_status[:1_000]
        status_limited = len(all_status) > len(status)
        tracked_paths = [
            item["path"] for item in all_status if item["code"] != "??"
        ]
        diff_paths = tracked_paths[:200]
        diff_limited = len(tracked_paths) > len(diff_paths)
        await context.report_progress(
            ToolProgress(completed=1, total=2, unit="git_command", message="diff")
        )
        diff_output = ""
        diff_truncated = False
        if diff_paths:
            diff_result = await self._sandbox.execute(
                CommandRequest(
                    executable="git",
                    arguments=[
                        "--no-pager",
                        "--no-optional-locks",
                        "--literal-pathspecs",
                        "-c",
                        "core.fsmonitor=false",
                        "diff",
                        "--no-ext-diff",
                        "--no-textconv",
                        "--binary",
                        "--unified=3",
                        "--",
                        *diff_paths,
                    ],
                    cwd=root,
                    environment={"GIT_TERMINAL_PROMPT": "0"},
                    workspace_access="read",
                    timeout_seconds=30,
                )
            )
            if diff_result.exit_code != 0:
                raise RuntimeError(f"git diff failed: {diff_result.stderr.strip()[:500]}")
            diff_output = diff_result.stdout
            diff_truncated = diff_result.truncated
        pieces = [diff_output]
        if include_untracked:
            pieces.extend(_untracked_diffs(root, status, paths=paths, max_chars=max_chars))
        combined = "\n".join(piece for piece in pieces if piece)
        visible = combined[:max_chars]
        await context.report_progress(
            ToolProgress(completed=2, total=2, unit="git_command", message="finished")
        )
        return {
            "status": status,
            "diff": visible,
            "truncated": (
                len(combined) > len(visible)
                or status_limited
                or diff_limited
                or status_result.truncated
                or diff_truncated
            ),
        }

    @staticmethod
    def _validated_path(root: Path, requested: str) -> str:
        if requested.startswith("-"):
            raise ValueError("Git pathspec cannot start with '-'.")
        target = resolve_workspace_path(root, requested)
        return target.relative_to(root).as_posix()


def _parse_porcelain(output: str) -> list[dict[str, str]]:
    tokens = output.split("\0")
    status: list[dict[str, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        if len(token) < 4:
            raise ValueError("Git porcelain output is malformed.")
        code = token[:2]
        item = {"code": code, "path": token[3:]}
        if ("R" in code or "C" in code) and index < len(tokens):
            item["original_path"] = tokens[index]
            index += 1
        status.append(item)
    return status


def _status_path_allowed(root: Path, item: dict[str, str]) -> bool:
    try:
        resolve_workspace_path(root, item["path"])
        if "original_path" in item:
            resolve_workspace_path(root, item["original_path"])
    except (PermissionError, ValueError):
        return False
    return True


def _untracked_diffs(
    root: Path,
    status: list[dict[str, str]],
    *,
    paths: list[str],
    max_chars: int,
) -> list[str]:
    diffs: list[str] = []
    accumulated = 0
    for item in status:
        if item.get("code") != "??":
            continue
        relative = item["path"]
        if paths and not any(relative == path or relative.startswith(f"{path}/") for path in paths):
            continue
        target = resolve_workspace_path(root, relative)
        if not target.is_file():
            continue
        with target.open("rb") as stream:
            raw = stream.read(200_001)
        if len(raw) > 200_000 or b"\0" in raw:
            diffs.append(f"Binary or oversized untracked file: {relative}\n")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            diffs.append(f"Binary untracked file: {relative}\n")
            continue
        rendered = "".join(
            difflib.unified_diff(
                [],
                text.splitlines(keepends=True),
                fromfile="/dev/null",
                tofile=f"b/{relative}",
            )
        )
        diffs.append(rendered)
        accumulated += len(rendered)
        if accumulated >= max_chars:
            break
    return diffs
