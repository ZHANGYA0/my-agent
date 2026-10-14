"""Safe service-specific retrieval diagnostics, never arbitrary upstream text."""

from __future__ import annotations

from enum import StrEnum

import httpx

from my_agent.tools.failures import HttpErrorEvidence, PublicToolError, ToolFailureCode


class RetrievalService(StrEnum):
    EXA = "Exa"
    ARQUIVO = "Arquivo.pt"


class RetrievalStage(StrEnum):
    CONNECT_TIMEOUT = "connection_setup_timeout"
    READ_TIMEOUT = "response_read_timeout"
    OTHER_TIMEOUT = "transport_timeout"
    TRANSPORT = "transport_failure"
    EXTRACTION = "url_extraction"


# Only controls trusted automatic explanations, never retention of source data.
_EXPLAINED_TAGS = frozenset({
    "CRAWL_UNKNOWN_ERROR", "CONTENT_NOT_CACHED", "CRAWL_LIVECRAWL_TIMEOUT", "CRAWL_NOT_FOUND",
})


class PublicRetrievalError(PublicToolError):
    def __init__(
        self, service: RetrievalService, stage: RetrievalStage,
        *, tag: object = None, provider_status: object = None,
        evidence: HttpErrorEvidence | None = None,
    ) -> None:
        self.service = RetrievalService(service)
        self.stage = RetrievalStage(stage)
        self.tag = tag if isinstance(tag, str) and tag in _EXPLAINED_TAGS else "unknown"
        self.provider_status = (provider_status if type(provider_status) is int
                                and 100 <= provider_status <= 599 else None)
        self.source_response = evidence
        super().__init__(ToolFailureCode.EXTRACTION_UNAVAILABLE
                         if self.stage == RetrievalStage.EXTRACTION
                         else ToolFailureCode.CONNECTION_FAILED)

    @property
    def public_summary(self) -> str:
        # Revalidate public details as well as ignoring mutable Exception.args.
        service, stage = RetrievalService(self.service), RetrievalStage(self.stage)
        details = f"Service={service.value}; stage={stage.value}. "
        if stage == RetrievalStage.EXTRACTION:
            tag = self.tag if self.tag in _EXPLAINED_TAGS else "unknown"
            details += f"Exa API HTTP 200; per-URL status=non-success; provider_tag={tag}. "
            if tag == "CRAWL_LIVECRAWL_TIMEOUT":
                details += ("Exa reports a live-crawl timeout, not a local tool timeout. "
                            "The underlying cause and origin response are unverified. "
                            "This does not establish that query parameters or scope are wrong. ")
            elif tag == "CONTENT_NOT_CACHED":
                details += ("Exa reports a cache miss; this does not establish that the source "
                            "does not exist. Use an authorized live retrieval method. ")
            elif tag == "CRAWL_NOT_FOUND":
                details += ("Exa reports that this exact URL was not found by its crawler. "
                            "Verify the URL and actual capture metadata for archive links. "
                            "This does not prove all snapshots or related pages are absent; "
                            "do not invent timestamps or repeatedly re-encode the URL. ")
            elif tag == "unknown":
                details += ("The provider category is not recognized; do not guess its cause. "
                            "Consult the untrusted source_response if present. ")
            status = self.provider_status
            if type(status) is int and 100 <= status <= 599:
                details += (f"Provider-reported httpStatusCode={status}; "
                            "this is not a verified origin HTTP status. ")
        elif stage == RetrievalStage.CONNECT_TIMEOUT:
            details += ("Connection setup timed out; no HTTP response was received. "
                        "This alone does not identify DNS, TCP, TLS, or the responsible network. ")
        elif stage == RetrievalStage.READ_TIMEOUT:
            details += "Reading the response timed out; source content was not verified. "
        if stage != RetrievalStage.EXTRACTION:
            details += "Changing query encoding is not an established fix for this failure. "
        details += ("Do not infer an empty source. Avoid unchanged retries; "
                    "check connectivity or use an authorized "
                    "publisher download, alternate archive, or browser session. ")
        return details + super().public_summary


class PublicRetrievalTimeoutError(PublicRetrievalError, TimeoutError):
    """Preserve the timeout contract while retaining safe service attribution."""


def retrieval_transport_error(
    service: RetrievalService, error: httpx.RequestError,
) -> PublicRetrievalError:
    if isinstance(error, httpx.ConnectTimeout):
        stage = RetrievalStage.CONNECT_TIMEOUT
    elif isinstance(error, httpx.ReadTimeout):
        stage = RetrievalStage.READ_TIMEOUT
    elif isinstance(error, httpx.TimeoutException):
        stage = RetrievalStage.OTHER_TIMEOUT
    else:
        stage = RetrievalStage.TRANSPORT
    error_type = (PublicRetrievalTimeoutError if isinstance(error, httpx.TimeoutException)
                  else PublicRetrievalError)
    return error_type(service, stage)
