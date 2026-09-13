"""通过既有 SandboxBackend 运行真实 headless Chromium。"""

from __future__ import annotations

from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.external_protocol import BrowserPage
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext


class SandboxedChromiumBrowser:
    def __init__(
        self,
        sandbox: SandboxBackend,
        executable: str,
        *,
        allow_private_networks: bool = False,
    ) -> None:
        self._sandbox = sandbox
        self._executable = executable
        self._allow_private_networks = allow_private_networks

    async def render(
        self,
        url: str,
        *,
        timeout_seconds: float,
        context: ToolExecutionContext,
    ) -> BrowserPage:
        await validate_network_target(
            url,
            allow_private_networks=self._allow_private_networks,
        )
        profile = context.workspace / ".my-agent" / "browser" / str(context.run_id)
        profile.mkdir(parents=True, exist_ok=True)
        sandbox_profile = self._sandbox.workspace_path(profile)
        result = await self._sandbox.execute(
            CommandRequest(
                executable=self._executable,
                arguments=[
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--no-default-browser-check",
                    f"--user-data-dir={sandbox_profile}",
                    "--dump-dom",
                    url,
                ],
                cwd=context.workspace,
                timeout_seconds=timeout_seconds,
            )
        )
        if result.timed_out:
            raise TimeoutError("Headless browser exceeded its timeout.")
        if result.exit_code != 0:
            raise RuntimeError(f"Headless browser exited with code {result.exit_code}.")
        return BrowserPage(
            url=url,
            html=result.stdout,
            stderr=result.stderr,
            truncated=result.truncated,
        )
