"""通过既有 SandboxBackend 运行真实 headless Chromium。"""

from __future__ import annotations

from my_agent.sandbox.protocol import CommandRequest, SandboxBackend
from my_agent.tools.external_protocol import BrowserPage
from my_agent.tools.failures import PublicToolError, ToolFailureCode, browser_error_evidence
from my_agent.tools.network import validate_network_target
from my_agent.tools.protocol import ToolExecutionContext


class SandboxedChromiumBrowser:
    def __init__(
        self,
        sandbox: SandboxBackend,
        executable: str,
        *,
        allow_private_networks: bool = False,
        allowed_domains: tuple[str, ...] = (),
    ) -> None:
        self._sandbox = sandbox
        self._executable = executable
        self._allow_private_networks = allow_private_networks
        self._allowed_domains = allowed_domains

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
            allowed_domains=self._allowed_domains,
        )
        profile = context.workspace / ".my-agent" / "browser" / str(context.run_id)
        profile.mkdir(parents=True, exist_ok=True)
        sandbox_profile = self._sandbox.workspace_path(profile)
        try:
            result = await self._sandbox.execute(
                CommandRequest(
                    executable=self._executable,
                    arguments=[
                        "--headless=new",
                        "--disable-gpu",
                        "--no-first-run",
                        "--no-default-browser-check",
                        self._host_resolver_rule(url),
                        f"--user-data-dir={sandbox_profile}",
                        "--dump-dom",
                        url,
                    ],
                    cwd=context.workspace,
                    timeout_seconds=timeout_seconds,
                )
            )
        except Exception as cause:
            error = PublicToolError(ToolFailureCode.BROWSER_ACTION_FAILED)
            error.source_response = browser_error_evidence(
                {
                    "phase": "sandbox_execute",
                    "exception_type": type(cause).__name__,
                    "message": str(cause),
                }
            )
            raise error from cause
        if result.timed_out or result.exit_code != 0:
            error = PublicToolError(ToolFailureCode.BROWSER_ACTION_FAILED)
            error.source_response = browser_error_evidence(
                {
                    "phase": "browser_render",
                    "exit_code": result.exit_code,
                    "timed_out": result.timed_out,
                    "timeout_seconds": timeout_seconds,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "capture": {
                        "truncated": result.truncated,
                        "capture_error": result.capture_error,
                        "recoverable": result.recoverable,
                    },
                },
                truncated=result.truncated,
            )
            raise error
        return BrowserPage(
            url=url,
            html=result.stdout,
            stderr=result.stderr,
            truncated=result.truncated,
        )

    def _host_resolver_rule(self, url: str) -> str:
        """阻止页面重定向和子资源绕过同一域名白名单。"""

        del url
        if "*" in self._allowed_domains:
            return "--host-resolver-rules=EXCLUDE *"
        exclusions = ", ".join(
            f"EXCLUDE {domain}" for domain in self._allowed_domains if domain != "*"
        )
        rule = "MAP * ~NOTFOUND"
        if exclusions:
            rule = f"{rule}, {exclusions}"
        return f"--host-resolver-rules={rule}"
