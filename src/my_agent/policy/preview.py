"""可信动作预览: 审批绑定实际参数与当下工作区状态。"""

from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path
from typing import Any, cast

from my_agent.domain.models import ActionPreview, ToolCall, ToolSpec
from my_agent.tools.builtin.files import resolve_workspace_path


class ActionPreviewBuilder:
    """为内建与扩展工具生成保守、确定性的具体动作预览。"""

    def build(self, spec: ToolSpec, call: ToolCall, workspace: Path) -> ActionPreview:
        details: dict[str, Any] = {
            "tool": spec.name,
            "version": spec.version,
            "risk_level": spec.risk_level.value,
            "resource_scopes": sorted(spec.resource_scopes),
            "arguments": call.arguments,
        }
        diff: str | None = None
        summary = f"Execute {spec.name} with the displayed arguments."
        if spec.name == "write_text_file":
            requested = str(call.arguments.get("path", ""))
            target = resolve_workspace_path(workspace, requested)
            before = target.read_text(encoding="utf-8") if target.is_file() else ""
            before_bytes = target.read_bytes() if target.is_file() else None
            after = str(call.arguments.get("content", ""))
            diff = "".join(
                difflib.unified_diff(
                    before.splitlines(keepends=True),
                    after.splitlines(keepends=True),
                    fromfile=f"a/{requested}",
                    tofile=f"b/{requested}",
                )
            )
            summary = f"Write workspace file {requested}."
            details["target_exists"] = target.exists()
            details["target_sha256"] = (
                hashlib.sha256(before_bytes).hexdigest() if before_bytes is not None else "<absent>"
            )
        elif spec.name in {"run_command", "run_high_risk_command"}:
            executable = str(call.arguments.get("executable", ""))
            arguments = [str(item) for item in call.arguments.get("arguments", [])]
            details["argv"] = [executable, *arguments]
            details["cwd"] = str(call.arguments.get("cwd", "."))
            summary = f"Run {executable} inside the workspace sandbox."
        elif spec.name in {"web_fetch", "browser_render"}:
            summary = f"Access {call.arguments.get('url', '')}."
        elif spec.name == "web_batch_check":
            urls = call.arguments.get("urls", [])
            summary = (
                f"Check {len(cast(list[Any], urls)) if isinstance(urls, list) else 0} "
                "public Web pages for the displayed literal strings."
            )
        elif spec.name == "browser_interact":
            steps = call.arguments.get("steps", [])
            summary = (
                f"Perform {len(cast(list[Any], steps)) if isinstance(steps, list) else 0} "
                "approved browser "
                f"steps at {call.arguments.get('url', '')}."
            )
        elif spec.name == "web_download":
            summary = (
                f"Download {call.arguments.get('url', '')} to {call.arguments.get('path', '')}."
            )
        elif spec.name == "web_search":
            query = (
                call.arguments.get("query")
                or " ".join(
                    str(call.arguments.get(key, "")) for key in ("work_title", "work_author")
                ).strip()
            )
            summary = f"Search the Web for {query}."
        elif spec.name in {"mcp_list_tools", "mcp_call"}:
            summary = f"Use configured MCP server {call.arguments.get('server', '')}."

        digest_input = {
            "call": call.model_dump(mode="json"),
            "contract": {
                "name": spec.name,
                "version": spec.version,
                "risk_level": spec.risk_level.value,
                "resource_scopes": sorted(spec.resource_scopes),
            },
            "details": details,
            "diff": diff,
        }
        digest = hashlib.sha256(
            json.dumps(digest_input, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return ActionPreview(summary=summary, details=details, diff=diff, action_digest=digest)
