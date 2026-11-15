"""Public exports resolved on first access."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from my_agent._lazy_exports import resolve_export

if TYPE_CHECKING:
    from my_agent.tools.builtin.browser_interact import BrowserInteractTool
    from my_agent.tools.builtin.command import RunCommandTool
    from my_agent.tools.builtin.echo import EchoTool
    from my_agent.tools.builtin.files import InspectFileTool, ReadTextFileTool, WriteTextFileTool
    from my_agent.tools.builtin.git import InspectGitChangesTool
    from my_agent.tools.builtin.workspace import ListWorkspaceFilesTool, SearchWorkspaceTextTool

_EXPORTS = {
    "BrowserInteractTool": "my_agent.tools.builtin.browser_interact",
    "EchoTool": "my_agent.tools.builtin.echo",
    "InspectFileTool": "my_agent.tools.builtin.files",
    "InspectGitChangesTool": "my_agent.tools.builtin.git",
    "ListWorkspaceFilesTool": "my_agent.tools.builtin.workspace",
    "ReadTextFileTool": "my_agent.tools.builtin.files",
    "RunCommandTool": "my_agent.tools.builtin.command",
    "SearchWorkspaceTextTool": "my_agent.tools.builtin.workspace",
    "WriteTextFileTool": "my_agent.tools.builtin.files",
}

__all__ = [
    "BrowserInteractTool",
    "EchoTool",
    "InspectFileTool",
    "InspectGitChangesTool",
    "ListWorkspaceFilesTool",
    "ReadTextFileTool",
    "RunCommandTool",
    "SearchWorkspaceTextTool",
    "WriteTextFileTool",
]


def __getattr__(name: str) -> Any:
    return resolve_export(__name__, name, _EXPORTS, globals())
