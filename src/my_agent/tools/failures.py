"""Fixed, actionable failure messages; never forward remote exception text."""

from __future__ import annotations

import json
import re
from enum import StrEnum
from typing import Literal, cast
from urllib.parse import quote, quote_plus

from pydantic import BaseModel, ConfigDict


class ToolFailureCode(StrEnum):
    DESTINATION_ALREADY_EXISTS = "destination_already_exists"
    UNSUPPORTED_FILE_FORMAT = "unsupported_file_format"
    BINARY_TEXT_READ = "binary_text_read"
    INVALID_TEXT_ENCODING = "invalid_text_encoding"
    AUTHENTICATION_FAILED = "authentication_failed"
    ACCESS_DENIED = "access_denied"
    RATE_LIMITED = "rate_limited"
    SERVICE_UNAVAILABLE = "service_unavailable"
    REQUEST_REJECTED = "request_rejected"
    CONNECTION_FAILED = "connection_failed"
    INVALID_RESPONSE = "invalid_response"
    RESPONSE_TOO_LARGE = "response_too_large"
    SOURCE_RESPONSE_TRUNCATED = "source_response_truncated"
    DOWNLOAD_BYTE_LIMIT = "download_byte_limit"
    EXTRACTION_UNAVAILABLE = "extraction_unavailable"
    PDF_BYTE_LIMIT = "pdf_byte_limit"
    PDF_PAGE_LIMIT = "pdf_page_limit"
    PDF_ENCRYPTED = "pdf_encrypted"
    BROWSER_ACTION_FAILED = "BROWSER_ACTION_FAILED"
    MEDIA_NOT_FOUND = "MEDIA_NOT_FOUND"
    MEDIA_METADATA_TIMEOUT = "MEDIA_METADATA_TIMEOUT"
    MEDIA_UNAVAILABLE = "MEDIA_UNAVAILABLE"
    MEDIA_PLAY_FAILED = "MEDIA_PLAY_FAILED"
    MEDIA_TIME_OUT_OF_RANGE = "MEDIA_TIME_OUT_OF_RANGE"
    MEDIA_SEEK_TIMEOUT = "MEDIA_SEEK_TIMEOUT"
    MEDIA_FRAME_TIMEOUT = "MEDIA_FRAME_TIMEOUT"
    MEDIA_POSITION_MISMATCH = "MEDIA_POSITION_MISMATCH"


_GUIDANCE = {
    ToolFailureCode.BROWSER_ACTION_FAILED: (
        "Browser execution failed. Read the separately labelled original diagnostics and "
        "failure phase/step before choosing the next action. Inspect the current page and "
        "verify selectors, loading state or output paths as appropriate; do not retry "
        "unchanged blindly. Earlier steps, or the failing action before its verification, "
        "may already have taken effect. No conclusion about source content follows from "
        "this failure. A new browser_interact call uses a new temporary browser profile."
    ),
    ToolFailureCode.DESTINATION_ALREADY_EXISTS: (
        "The local destination already exists. Inspect the existing path/file and verify "
        "format, completeness and checksum before reusing it. A previous timed-out call "
        "may already have saved the file. Do not overwrite it or repeat the download "
        "without checking local state; choose a new destination only if another copy is needed."
    ),
    ToolFailureCode.UNSUPPORTED_FILE_FORMAT: (
        "Unsupported file format for inspect_file. Supported formats are UTF-8 "
        "text, Markdown, JSON/JSON-LD, CSV, PDF, DOCX, XLSX and PPTX. For legacy Office "
        "files such as XLS/DOC/PPT, use read_document for selected rendered pages when "
        "an authorized renderer is available, or an appropriate sandboxed parser. "
        "For images/audio use the dedicated tools. Do not rename an extension to force "
        "parsing, retry unchanged, or interpret this failure as empty content."
    ),
    ToolFailureCode.BINARY_TEXT_READ: (
        "The file contains binary data, not raw UTF-8 text. Use inspect_file for "
        "supported PDF/Office files, read_document for selected page images, or an "
        "appropriate format-specific reader. No bytes were replaced or ignored. "
        "Do not retry the same raw-text read or infer that the file is empty."
    ),
    ToolFailureCode.INVALID_TEXT_ENCODING: (
        "The file cannot be decoded as UTF-8 text. Confirm the actual format; for "
        "PDF/Office use inspect_file/read_document rather than a text decoder. For "
        "text, identify the source encoding and use an authorized conversion to UTF-8. "
        "No bytes were replaced or ignored; do not silently discard undecodable bytes."
    ),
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
        "Check the requested format or use another authorized retrieval method; "
        "do not interpret this as empty source content."
    ),
    ToolFailureCode.RESPONSE_TOO_LARGE: (
        "The request or external response exceeded a size limit. For paginated data, reduce "
        "per_page/page_size or the service's equivalent (normally 500 records, never more "
        "than 2000; honor smaller service limits), or narrow the date/field/entity range. "
        "If even 500 records are too large, reduce further. Follow source page numbers or "
        "continuation tokens until coverage is complete. For a non-paginated document, use "
        "an authorized bounded download and local reads where available. Do not repeat "
        "the same oversized request or treat failed capture as recoverable local pagination."
    ),
    ToolFailureCode.SOURCE_RESPONSE_TRUNCATED: (
        "The source response/body exceeded the retrieval or extraction limit and was cut. "
        "This is not local display pagination: omitted content was not captured and cannot "
        "be recovered with tool_result_read. For paginated data, reduce per_page/page_size "
        "or its documented equivalent (normally 500 records, never more than 2000; honor "
        "smaller service limits), or narrow the date/field/entity range; reduce further if "
        "needed and follow source continuation metadata. For non-paginated documents use "
        "an authorized bounded download and local inspection, or increase the declared "
        "retrieval byte budget only within the tool's supported limit. Do not retry unchanged "
        "or use the partial body as complete evidence."
    ),
    ToolFailureCode.DOWNLOAD_BYTE_LIMIT: (
        "Download exceeds the configured byte limit; no file was written. For paginated "
        "data reduce the source page size (normally 500 records, at most 2000 and subject "
        "to smaller service limits) or narrow the query, then follow source continuation "
        "metadata. For a non-paginated file, request a higher max_bytes only within the "
        "tool's declared limit or use a smaller authorized source. Do not retry unchanged."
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
    ToolFailureCode.PDF_ENCRYPTED: (
        "Encrypted Web PDFs are not supported. Use an authorized unencrypted copy or report "
        "the limitation; do not bypass document access controls."
    ),
    ToolFailureCode.MEDIA_NOT_FOUND: (
        "No media element matched the selector within the bounded wait. "
        "Check the selector and whether the player loaded before retrying."
    ),
    ToolFailureCode.MEDIA_METADATA_TIMEOUT: (
        "Media metadata did not load in time. Check player availability; "
        "no requested frame was verified."
    ),
    ToolFailureCode.MEDIA_UNAVAILABLE: (
        "The player reported a media error. Check whether the media is accessible; "
        "do not bypass access controls or treat this as evidence about its content."
    ),
    ToolFailureCode.MEDIA_PLAY_FAILED: (
        "The player could not start playback. Inspect player state or use another "
        "authorized retrieval method; no requested frame was verified."
    ),
    ToolFailureCode.MEDIA_TIME_OUT_OF_RANGE: (
        "The requested position is outside the loaded media interval [0, duration). "
        "Check the media identity and time before retrying."
    ),
    ToolFailureCode.MEDIA_SEEK_TIMEOUT: (
        "The player did not finish seeking within the bounded wait. "
        "Check loading state or retry later; no requested frame was verified."
    ),
    ToolFailureCode.MEDIA_FRAME_TIMEOUT: (
        "The frame covering the exact requested time and its end boundary could not be "
        "verified within bounded probes, or frame callbacks are unsupported. Retry when "
        "the player is ready or use another authorized frame reader. "
        "Do not treat a nearby or stale frame as the requested evidence."
    ),
    ToolFailureCode.MEDIA_POSITION_MISMATCH: (
        "Media position, selected frame interval, or captured-frame binding did not match. "
        "Re-seek and verify the frame before using a screenshot as evidence; "
        "do not silently shift the requested timestamp."
    ),
}


class PublicToolError(RuntimeError):
    """A trusted adapter selects a fixed category, not an arbitrary public message."""

    # Optional, separately labelled external diagnostics. Subclasses must never
    # interpolate these data into the trusted public_summary.
    source_response: HttpErrorEvidence | None = None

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


class PublicFileExistsError(PublicToolError, FileExistsError):
    """Known create-only guard, preserving the original FileExistsError contract."""


class HttpErrorEvidence(BaseModel):
    """External response data, never part of a trusted exception summary.

    The framework records complete redacted bodies; context assembly controls
    their model delivery. The legacy name 'excerpt' is retained for replay
    compatibility; it is not a cap. Old framework notice fields are accepted
    as ignored extras, never regenerated; source-owned notice text is untouched.
    """

    model_config = ConfigDict(frozen=True)
    trust: Literal["untrusted_external"] = "untrusted_external"
    selection: Literal[
        "json_error_fields_only", "text_status_message_only", "retrieval_diagnostics_only",
        "response_body",
    ] = "response_body"
    excerpt: str
    truncated: bool = False
    credentials_redacted: bool = False
    content_type: str = ""
    # Legacy framework "notice" is ignored on validation, not generated again.
    # A source body's own notice field stays verbatim inside excerpt.


class PublicHttpToolError(PublicToolError):
    def __init__(self, code: ToolFailureCode, status: int, evidence: HttpErrorEvidence) -> None:
        self.source_response = evidence
        super().__init__(code, http_status=status)


def external_error_evidence(
    body: str, *, content_type: str = "", secret_values: tuple[str, ...] = (),
    truncated: bool = False,
) -> HttpErrorEvidence:
    """Preserve received text verbatim except known credential values.

    Do not guess secrets from words such as 'api_key', or add request headers,
    environment variables, or exception dumps to a source response. Escaped
    forms cover common JSON/URL echoes of the same known value.
    """
    variants: set[str] = set()
    for secret in secret_values:
        if secret:
            variants.update((secret, json.dumps(secret, ensure_ascii=False)[1:-1],
                             json.dumps(secret, ensure_ascii=True)[1:-1],
                             quote(secret, safe=""), quote_plus(secret, safe="")))
            if secret.lower().startswith(("bearer ", "basic ")):
                token = secret.split(" ", 1)[1].strip()
                if token:
                    variants.add(token)
    pattern = "|".join(re.escape(value) for value in sorted(variants, key=len, reverse=True))
    cleaned = re.sub(pattern, "[REDACTED]", body) if pattern else body
    cleaned_type = re.sub(pattern, "[REDACTED]", content_type) if pattern else content_type
    return HttpErrorEvidence(
        excerpt=cleaned, content_type=cleaned_type, truncated=truncated,
        credentials_redacted=cleaned != body or cleaned_type != content_type,
    )


class PublicMediaToolError(PublicToolError):
    """Preserve fixed media failure codes and bounded numeric state, never page text."""

    def __init__(self, code: ToolFailureCode, state: dict[str, object]) -> None:
        self.media_state = dict(state)
        super().__init__(code)

    @property
    def public_summary(self) -> str:
        state: dict[str, int | float] = {}
        for key in (
            "requested_seconds", "actual_seconds", "duration_seconds",
            "ready_state", "network_state", "media_error", "seekable_end",
        ):
            value = self.media_state.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) \
                    and 0 <= value <= 86_400:
                state[key] = value
        return f"{super().public_summary} media_state={json.dumps(state)}."


def browser_error_evidence(
    diagnostics: dict[str, object], *, secret_values: tuple[str, ...] = (),
    truncated: bool = False,
) -> HttpErrorEvidence:
    """Label full browser diagnostics; redact before adding another JSON layer."""
    redacted = False

    def clean(value: object) -> object:
        nonlocal redacted
        if isinstance(value, str):
            evidence = external_error_evidence(value, secret_values=secret_values)
            redacted |= evidence.credentials_redacted
            return evidence.excerpt
        if isinstance(value, dict):
            return {str(clean(key)): clean(item)
                    for key, item in cast(dict[object, object], value).items()}
        if isinstance(value, list):
            return [clean(item) for item in cast(list[object], value)]
        return value

    return external_error_evidence(
        json.dumps(clean(diagnostics), ensure_ascii=False),
        content_type="application/json", truncated=truncated,
    ).model_copy(update={"credentials_redacted": redacted})


def http_failure(
    status: int, *, body: str = "", content_type: str = "", allow_source_details: bool = False,
    secret_values: tuple[str, ...] = (), truncated: bool = False,
) -> PublicToolError:
    if status == 401:
        code = ToolFailureCode.AUTHENTICATION_FAILED
    elif status == 403:
        code = ToolFailureCode.ACCESS_DENIED
    elif status == 429:
        code = ToolFailureCode.RATE_LIMITED
    elif status == 413:
        code = ToolFailureCode.RESPONSE_TOO_LARGE
    elif 500 <= status <= 599:
        code = ToolFailureCode.SERVICE_UNAVAILABLE
    else:
        code = ToolFailureCode.REQUEST_REJECTED
    if allow_source_details and body:
        return PublicHttpToolError(code, status, external_error_evidence(
            body, content_type=content_type, secret_values=secret_values, truncated=truncated,
        ))
    return PublicToolError(code, http_status=status)
