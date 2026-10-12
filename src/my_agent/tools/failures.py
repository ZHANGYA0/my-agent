"""Fixed, actionable failure messages; never forward remote exception text."""

from __future__ import annotations

from enum import StrEnum


class ToolFailureCode(StrEnum):
    AUTHENTICATION_FAILED = "authentication_failed"
    ACCESS_DENIED = "access_denied"
    RATE_LIMITED = "rate_limited"
    SERVICE_UNAVAILABLE = "service_unavailable"
    REQUEST_REJECTED = "request_rejected"
    CONNECTION_FAILED = "connection_failed"
    INVALID_RESPONSE = "invalid_response"
    RESPONSE_TOO_LARGE = "response_too_large"
    EXTRACTION_UNAVAILABLE = "extraction_unavailable"
    PDF_BYTE_LIMIT = "pdf_byte_limit"
    PDF_PAGE_LIMIT = "pdf_page_limit"
    PDF_ENCRYPTED = "pdf_encrypted"


_GUIDANCE = {
    ToolFailureCode.AUTHENTICATION_FAILED: (
        "The external service rejected authentication. Check configuration; "
        "do not retry unchanged requests or request secrets in conversation."
    ),
    ToolFailureCode.ACCESS_DENIED: (
        "The external service denied access. Use an accessible authorized source; "
        "do not bypass access controls."
    ),
    ToolFailureCode.RATE_LIMITED: (
        "The external service rate-limited this request. Wait or report the limit; "
        "avoid immediate unchanged retries."
    ),
    ToolFailureCode.SERVICE_UNAVAILABLE: (
        "The external service is temporarily unavailable. Retry later or use another "
        "authorized retrieval method; this is not evidence about source content."
    ),
    ToolFailureCode.REQUEST_REJECTED: (
        "The external service rejected the request. Check supported parameters before retrying."
    ),
    ToolFailureCode.CONNECTION_FAILED: (
        "The external service request failed at the transport layer. Check connectivity or use "
        "another authorized retrieval method; this does not prove that the source does not exist."
    ),
    ToolFailureCode.INVALID_RESPONSE: (
        "The external service did not return a valid expected response. "
        "Do not interpret this as empty source content."
    ),
    ToolFailureCode.RESPONSE_TOO_LARGE: (
        "The external response exceeded the size limit. Use bounded direct download "
        "and local paged reads where available; "
        "do not repeatedly request the same oversized result."
    ),
    ToolFailureCode.EXTRACTION_UNAVAILABLE: (
        "Exa could not extract the requested URL. This does not prove the source is "
        "unavailable or empty. Try an authorized direct fetch/download or browser read; "
        "avoid unchanged extraction retries."
    ),
    ToolFailureCode.PDF_BYTE_LIMIT: (
        "PDF exceeds max_bytes; retry with a higher bound if allowed, or use "
        "web_download followed by inspect_file/search_workspace_text for bounded local reads. "
        "Do not keep increasing beyond the tool's byte limit."
    ),
    ToolFailureCode.PDF_PAGE_LIMIT: (
        "Web PDF reading is limited to 100 pages. Use web_download to save the approved "
        "public PDF, then inspect_file or search_workspace_text for bounded, paginated reads. "
        "This is a reading limit, not evidence that the source is unavailable."
    ),
    ToolFailureCode.PDF_ENCRYPTED: "Encrypted Web PDFs are not supported.",
}


class PublicToolError(RuntimeError):
    """A trusted adapter selects a fixed category, not an arbitrary public message."""

    def __init__(self, code: ToolFailureCode, *, http_status: int | None = None) -> None:
        self.code = ToolFailureCode(code)
        if http_status is not None and (
            type(http_status) is not int or not 100 <= http_status <= 599
        ):
            raise ValueError("Public HTTP status must be an integer between 100 and 599.")
        self.http_status = http_status
        super().__init__(self.public_summary)

    @property
    def public_summary(self) -> str:
        # Rebuild from the enum, rather than trusting mutable Exception.args.
        http_status = self.http_status
        status = (f"HTTP {http_status}. " if type(http_status) is int
                  and 100 <= http_status <= 599 else "")
        return f"[{self.code.value}] {status}{_GUIDANCE[self.code]}"


class PublicToolValueError(PublicToolError, ValueError):
    """Keep the adapter's ValueError contract for known, safe reading-limit errors."""


def http_failure(status: int) -> PublicToolError:
    if status == 401:
        code = ToolFailureCode.AUTHENTICATION_FAILED
    elif status == 403:
        code = ToolFailureCode.ACCESS_DENIED
    elif status == 429:
        code = ToolFailureCode.RATE_LIMITED
    elif 500 <= status <= 599:
        code = ToolFailureCode.SERVICE_UNAVAILABLE
    else:
        code = ToolFailureCode.REQUEST_REJECTED
    return PublicToolError(code, http_status=status)
