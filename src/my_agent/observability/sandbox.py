"""Sandbox observability adapter without command, path, or output capture."""

from __future__ import annotations

from pathlib import Path

from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from my_agent.observability.protocol import Observability
from my_agent.observability.semantics import (
    SANDBOX_BACKEND,
    SANDBOX_EXIT_CODE,
    SANDBOX_SPAN,
    SANDBOX_TIMED_OUT,
)
from my_agent.sandbox.protocol import CommandRequest, CommandResult, SandboxBackend


class ObservedSandboxBackend:
    """Add safe execution metadata while preserving the Sandbox port."""

    def __init__(
        self,
        inner: SandboxBackend,
        *,
        backend_name: str,
        observability: Observability,
    ) -> None:
        self._inner = inner
        self._backend_name = backend_name
        self._observability = observability

    def workspace_path(self, path: Path) -> str:
        return self._inner.workspace_path(path)

    async def execute(self, request: CommandRequest) -> CommandResult:
        with self._observability.start_span(
            SANDBOX_SPAN,
            {SANDBOX_BACKEND: self._backend_name},
        ) as span:
            carrier: dict[str, str] = {}
            TraceContextTextMapPropagator().inject(carrier)
            propagated_request = request.model_copy(
                update={"environment": {**request.environment, **carrier}}
            )
            result = await self._inner.execute(propagated_request)
            span.set_attribute(SANDBOX_EXIT_CODE, result.exit_code)
            span.set_attribute(SANDBOX_TIMED_OUT, result.timed_out)
            if result.timed_out:
                span.set_error("SandboxTimeout")
            return result
