from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from my_agent.domain.models import ToolCall
from my_agent.tools.adapters import arquivo_search, exa_contents, exa_search
from my_agent.tools.adapters.exa_contents import ExaContentsClient
from my_agent.tools.builtin.exa_contents import ExaContentsTool
from my_agent.tools.executor import DefaultToolExecutor, ToolExecutionError, _public_error_summary
from my_agent.tools.protocol import ToolExecutionContext
from my_agent.tools.registry import ToolRegistry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,expected",
    [
        ("401", "authentication_failed"),
        ("429", "rate_limited"),
        ("503", "service_unavailable"),
        ("extract", "extraction_unavailable"),
        ("invalid", "invalid_response"),
        ("connection", "connection_failed"),
    ],
)
async def test_extraction_failure_is_actionable_without_echoing_remote_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str,
    expected: str,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        del args, kwargs

    monkeypatch.setattr(exa_contents, "validate_network_target", allow)
    secret = "TEST-SECRET-MUST-NOT-APPEAR"
    target = "https://example.org/data"

    def respond(request: httpx.Request) -> httpx.Response:
        if failure == "connection":
            raise httpx.ConnectError(secret, request=request)
        if failure.isdigit():
            return httpx.Response(int(failure), text=secret)
        if failure == "invalid":
            return httpx.Response(200, text=secret)
        return httpx.Response(
            200,
            json={
                "statuses": [{"id": target, "status": "error", "error": secret}],
                "results": [],
            },
        )

    executor = DefaultToolExecutor(
        ToolRegistry(
            [
                ExaContentsTool(
                    ExaContentsClient(
                        secret,
                        allowed_domains=("*",),
                        transport=httpx.MockTransport(respond),
                    )
                )
            ]
        )
    )
    with pytest.raises(ToolExecutionError) as caught:
        await executor.execute(
            ToolCall(call_id="probe", name="exa_contents", arguments={"url": target}),
            ToolExecutionContext(run_id=uuid4(), workspace=tmp_path),
        )
    assert expected in caught.value.public_summary
    assert secret not in caught.value.public_summary
    assert target not in caught.value.public_summary
    if failure == "extract":
        assert "does not prove" not in caught.value.public_summary
        assert "web_fetch/web_download" in caught.value.public_summary


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ["search", "archive"])
@pytest.mark.parametrize(
    "failure,expected",
    [
        ("401", "authentication_failed"),
        ("403", "access_denied"),
        ("429", "rate_limited"),
        ("503", "service_unavailable"),
        ("invalid", "invalid_response"),
        ("connection", "connection_failed"),
    ],
)
async def test_search_adapters_use_the_same_safe_failure_contract(
    monkeypatch: pytest.MonkeyPatch,
    adapter: str,
    failure: str,
    expected: str,
) -> None:
    async def allow(*args: object, **kwargs: object) -> None:
        del args, kwargs

    monkeypatch.setattr(exa_search, "validate_network_target", allow)
    monkeypatch.setattr(arquivo_search, "validate_network_target", allow)
    secret = "TEST-SECRET-MUST-NOT-APPEAR"

    def respond(request: httpx.Request) -> httpx.Response:
        if failure == "connection":
            raise httpx.ConnectError(secret, request=request)
        return httpx.Response(int(failure) if failure.isdigit() else 200, text=secret)

    transport = httpx.MockTransport(respond)
    with pytest.raises(RuntimeError) as caught:
        if adapter == "search":
            await exa_search.ExaSearchClient(
                secret,
                allowed_domains=("*",),
                transport=transport,
            ).search("neutral probe", max_results=2, language=None, timeout_seconds=1)
        else:
            await arquivo_search.ArquivoSearchClient(
                allowed_domains=("*",),
                transport=transport,
            ).search(
                "neutral probe",
                site=None,
                from_date=None,
                to_date=None,
                max_results=2,
                timeout_seconds=1,
            )
    summary = _public_error_summary(caught.value)
    assert expected in summary
    assert secret not in summary
    if failure.isdigit():
        assert f"HTTP {failure}" in summary


def test_untrusted_errors_stay_generic_and_fixed_errors_ignore_exception_args() -> None:
    from my_agent.tools.failures import PublicToolError, ToolFailureCode

    secret = "TEST-SECRET-MUST-NOT-APPEAR"
    assert secret not in _public_error_summary(RuntimeError(secret))
    trusted = PublicToolError(ToolFailureCode.EXTRACTION_UNAVAILABLE)
    trusted.args = (secret,)
    assert "extraction_unavailable" in _public_error_summary(trusted)
    assert secret not in _public_error_summary(trusted)
