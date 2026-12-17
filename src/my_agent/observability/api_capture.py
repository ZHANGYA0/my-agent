"""Durable, credential-redacted HTTP exchanges; never part of model history."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import quote, quote_plus, unquote_plus, urlsplit, urlunsplit
from uuid import UUID, uuid4

_LOG = logging.getLogger(__name__)
_CONTEXT: ContextVar[Mapping[str, str | int]] = ContextVar(
    "api_capture_context",
    default=MappingProxyType({}),
)
_STORE: ContextVar[ApiCaptureStore | None] = ContextVar("api_capture_store", default=None)
_PRIVATE_HEADER = re.compile(
    r"^(?!access-control-).*(?:authorization|cookie|api.?key|secret|credential|signature|"
    r"(?:^|[-_])(?:access[-_]?token|refresh[-_]?token|session[-_]?token|auth[-_]?token|token)"
    r"(?:$|[-_]))",
    re.I,
)
_PRIVATE_FIELD = re.compile(
    rb'("(?:api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|cookie|'
    rb'password|client[_-]?secret)"\s*:\s*)"(?:[^"\\]|\\.)*"',
    re.I,
)
_PRIVATE_QUERY = re.compile(
    rb"([?&](?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|client[_-]?secret)=)"
    rb'[^&#\s"<>]*',
    re.I,
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


@contextmanager
def api_capture_scope(
    *,
    store: ApiCaptureStore | None = None,
    **fields: str | int | None,
) -> Generator[None, None, None]:
    """Bound only around awaited work, never across async-generator yields."""
    context_token = _CONTEXT.set(
        {
            **_CONTEXT.get(),
            **{key: value for key, value in fields.items() if value is not None},
        }
    )
    store_token = _STORE.set(store or _STORE.get())
    try:
        yield
    finally:
        _STORE.reset(store_token)
        _CONTEXT.reset(context_token)


def current_capture_store() -> ApiCaptureStore | None:
    return _STORE.get()


def current_capture_run_id() -> str | None:
    run_id = _CONTEXT.get().get("run_id")
    return run_id if isinstance(run_id, str) else None


class SecretFilter:
    """Remove configured/transport credentials, including split and escaped echoes."""

    def __init__(self, secrets: Sequence[str]) -> None:
        self.patterns: list[bytes] = []
        self.changed = False
        self.include(secrets)

    def include(self, secrets: Sequence[str]) -> None:
        variants: set[bytes] = set(self.patterns)
        for value in secrets:
            if not value:
                continue
            for item in (
                value,
                quote(value, safe=""),
                quote_plus(value),
                json.dumps(value, ensure_ascii=True)[1:-1],
                json.dumps(value, ensure_ascii=False)[1:-1],
                base64.b64encode(value.encode()).decode(),
            ):
                variants.add(item.encode())
        self.patterns = sorted(variants, key=len, reverse=True)

    def clean(self, content: bytes) -> bytes:
        result = content
        for value in self.patterns:
            result = result.replace(value, b"[REDACTED]")
        result = _PRIVATE_FIELD.sub(rb'\1"[REDACTED]"', result)
        result = _PRIVATE_QUERY.sub(rb"\1[REDACTED]", result)
        self.changed |= result != content
        return result

    def headers(self, headers: Mapping[str, str]) -> dict[str, str]:
        self.changed |= any(_PRIVATE_HEADER.search(key) for key in headers)
        return {
            key: self.clean(value.encode()).decode("utf-8", "replace")
            for key, value in headers.items()
            if not _PRIVATE_HEADER.search(key)
        }


class StreamSecretFilter:
    """Keep only possible credential prefixes until the next chunk, not whole streams."""

    def __init__(self, redactor: SecretFilter) -> None:
        self.redactor = redactor
        self.pending = b""

    def feed(self, chunk: bytes, *, final: bool = False) -> bytes:
        content = self.redactor.clean(self.pending + chunk)
        keep = 0
        if not final:
            for pattern in self.redactor.patterns:
                for size in range(1, min(len(pattern), len(content) + 1)):
                    if size > keep and content.endswith(pattern[:size]):
                        keep = size
        self.pending = content[-keep:] if keep else b""
        return self.redactor.clean(content[:-keep] if keep else content)


class CredentialFieldFilter:
    """Incremental JSON credential-field masking, including keys split across reads.

    Ordinary string values pass through without whole-answer buffering. Only a
    possible field name (at most 256 bytes) waits for its closing quote. This also
    works on JSON inside SSE records, independent of HTTP chunk boundaries.
    """

    def __init__(self, redactor: SecretFilter) -> None:
        self.redactor = redactor
        self.mode = "normal"
        self.key = bytearray()
        self.escaped = False
        self.previous = 0

    def feed(self, data: bytes, *, final: bool = False) -> bytes:
        output = bytearray()
        for byte in data:
            if self.mode in {"string", "hidden_string"}:
                if self.mode == "string":
                    output.append(byte)
                if self.escaped:
                    self.escaped = False
                elif byte == 92:
                    self.escaped = True
                elif byte == 34:
                    if self.mode == "hidden_string":
                        output.append(34)
                    self.mode = "normal"
                    self.previous = 34
                continue
            if self.mode == "key":
                self.key.append(byte)
                if len(self.key) > 256:
                    output.extend(self.key)
                    self.key.clear()
                    self.mode = "string"
                    self.escaped = False
                elif self.escaped:
                    self.escaped = False
                elif byte == 92:
                    self.escaped = True
                elif byte == 34:
                    try:
                        name = json.loads(self.key).casefold().replace("_", "").replace("-", "")
                    except (ValueError, AttributeError):
                        name = ""
                    output.extend(self.key)
                    self.key.clear()
                    self.mode = (
                        "private_colon"
                        if name
                        in {
                            "apikey",
                            "accesstoken",
                            "refreshtoken",
                            "authorization",
                            "cookie",
                            "password",
                            "clientsecret",
                            "token",
                        }
                        else "normal"
                    )
                    self.previous = 34
                continue
            if self.mode == "private_colon":
                if byte in b" \t\r\n":
                    output.append(byte)
                    continue
                self.mode = "private_value" if byte == 58 else "normal"
                output.append(byte)
                self.previous = byte
                continue
            if self.mode == "private_value":
                if byte in b" \t\r\n":
                    output.append(byte)
                    continue
                if byte == 34:
                    output.extend(b'"[REDACTED]')
                    self.mode = "hidden_string"
                    self.escaped = False
                    self.redactor.changed = True
                    continue
                # Tool schemas can have credential-named object properties;
                # keep those structures, not a guessed secret value.
                if byte not in b"{[":
                    output.extend(b'"[REDACTED]"')
                    self.mode = "hidden_scalar"
                    self.redactor.changed = True
                    continue
                self.mode = "normal"
            if self.mode == "hidden_scalar":
                if byte not in b",}] \r\n\t":
                    continue
                self.mode = "normal"
            if byte == 34:
                if self.previous in b"{,":
                    self.key = bytearray(b'"')
                    self.mode = "key"
                else:
                    output.append(byte)
                    self.mode = "string"
                    self.escaped = False
            else:
                output.append(byte)
                if byte not in b" \t\r\n":
                    self.previous = byte
        if final and self.key:
            output.extend(self.key)
            self.key.clear()
        return bytes(output)


class ApiCaptureStore:
    """SQLite WAL journal shared by CLI, evaluation workers and the workbench.

    Each response chunk commits before delivery to the SDK. A killed process leaves
    an unfinished exchange, not a fabricated completion. Credential-prefix buffering
    can withhold a suffix until close; such an exchange remains explicitly incomplete.
    """

    def __init__(self, root: Path, *, secrets: Sequence[str] = ()) -> None:
        self.root = root
        self.secrets = list(secrets)
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None
        self.capture_errors = 0
        self.last_error_type: str | None = None
        self.clients: list[Any] = []
        self._last_sync = 0.0

    def _db(self) -> sqlite3.Connection:
        if self._connection is None:
            self.root.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(
                self.root / "exchanges.sqlite3",
                timeout=30,
                check_same_thread=False,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS exchanges (
                    position INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE,
                    conversation_id TEXT,
                    run_id TEXT,
                    metadata TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS exchange_conversation
                    ON exchanges(conversation_id, position);
                CREATE TABLE IF NOT EXISTS chunks (
                    exchange_id TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    received_at TEXT NOT NULL,
                    content BLOB NOT NULL,
                    PRIMARY KEY(exchange_id, direction, sequence)
                );
            """)
            self._connection = connection
        return self._connection

    def failure(self, error: BaseException) -> None:
        self.capture_errors += 1
        self.last_error_type = type(error).__name__
        _LOG.error(
            "API capture failed (%s); exchange evidence may be incomplete", type(error).__name__
        )

    def begin(
        self,
        *,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes,
        provider: str,
    ) -> CaptureWriter:
        transport_secrets: list[str] = []
        for key, value in headers.items():
            if _PRIVATE_HEADER.search(key):
                transport_secrets.append(value)
                if key.casefold() in {"authorization", "proxy-authorization"}:
                    transport_secrets.append(value.partition(" ")[2])
                if "cookie" in key.casefold():
                    transport_secrets.extend(
                        part.partition("=")[2].strip() for part in value.split(";") if "=" in part
                    )
        parts = urlsplit(url)
        safe_segments: list[str] = []
        for segment in parts.query.split("&"):
            key, separator, value = segment.partition("=")
            if _PRIVATE_HEADER.search(unquote_plus(key)):
                transport_secrets.append(unquote_plus(value))
                segment = key + separator + "[REDACTED]"
            safe_segments.append(segment)
        transport_secrets.extend(value for value in (parts.username, parts.password) if value)
        redactor = SecretFilter([*self.secrets, *transport_secrets])
        # Keep the original URL spelling/order except credential-bearing portions.
        safe_query = "&".join(safe_segments)
        safe_url = urlunsplit(
            (parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, safe_query, "")
        )
        metadata: dict[str, Any] = {
            "id": str(uuid4()),
            "started_at": _now(),
            "state": "started",
            **_CONTEXT.get(),
            "provider": provider,
            "method": method,
            "url": redactor.clean(safe_url.encode()).decode("utf-8", "replace"),
            "request_headers": redactor.headers(headers),
            "omitted_request_header_names": [key for key in headers if _PRIVATE_HEADER.search(key)],
            "response_headers": {},
            "status_code": None,
            "ended_at": None,
            "elapsed_seconds": None,
            "request_bytes": 0,
            "response_bytes": 0,
            "request_sha256": hashlib.sha256(b"").hexdigest(),
            "response_sha256": hashlib.sha256(b"").hexdigest(),
            "response_complete": False,
            "redacted": False,
            "capture_error": None,
            "body_representation": (
                "HTTP entity bytes; decoded content encoding; credentials redacted"
            ),
        }
        writer = CaptureWriter(self, metadata, redactor)
        try:
            with self._lock:
                db = self._db()
                db.execute(
                    "INSERT INTO exchanges(id, conversation_id, run_id, metadata) VALUES(?,?,?,?)",
                    (
                        metadata["id"],
                        metadata.get("conversation_id"),
                        metadata.get("run_id"),
                        json.dumps(metadata),
                    ),
                )
                db.commit()
            writer.append("request", redactor.clean(body))
            self.flush()
        except Exception as error:
            writer.disabled = True
            self.failure(error)
        return writer

    def update(self, metadata: dict[str, Any]) -> None:
        with self._lock:
            db = self._db()
            db.execute(
                "UPDATE exchanges SET metadata=? WHERE id=?", (json.dumps(metadata), metadata["id"])
            )
            db.commit()
            self.flush()

    def flush(self) -> None:
        """Sync the WAL at request/response boundaries and bounded intervals.

        Each chunk is a committed transaction before SDK delivery (survives a
        worker crash). Checkpointing also synchronizes to disk without forcing
        a disk barrier for every tiny token frame. Abrupt OS/power loss can lose
        the most recent interval; do not claim zero-loss power-failure capture.
        """
        with self._lock:
            self._db().execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            self._last_sync = time.monotonic()

    def append_chunk(self, writer: CaptureWriter, direction: str, content: bytes) -> None:
        with self._lock:
            db = self._db()
            db.execute(
                "INSERT INTO chunks VALUES(?,?,?,?,?)",
                (
                    writer.metadata["id"],
                    direction,
                    writer.sequence[direction],
                    _now(),
                    content,
                ),
            )
            writer.sequence[direction] += 1
            writer.metadata[f"{direction}_bytes"] += len(content)
            writer.digests[direction].update(content)
            writer.metadata[f"{direction}_sha256"] = writer.digests[direction].hexdigest()
            writer.metadata["redacted"] = writer.redactor.changed
            db.execute(
                "UPDATE exchanges SET metadata=? WHERE id=?",
                (json.dumps(writer.metadata), writer.metadata["id"]),
            )
            db.commit()
            if time.monotonic() - self._last_sync >= 0.25:
                self.flush()

    def list(
        self,
        *,
        conversation_id: str | None = None,
        after: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        with self._lock:
            query = "SELECT position,metadata FROM exchanges WHERE position>?"
            parameters: list[Any] = [after]
            if conversation_id is not None:
                query += " AND conversation_id=?"
                parameters.append(conversation_id)
            query += " ORDER BY position LIMIT ?"
            rows = self._db().execute(query, (*parameters, limit + 1)).fetchall()
        return {
            "items": [
                dict(json.loads(row["metadata"]), position=row["position"]) for row in rows[:limit]
            ],
            "has_more": len(rows) > limit,
            "next_after": rows[limit - 1]["position"] if len(rows) > limit else None,
            "capture_errors_in_process": self.capture_errors,
            "last_capture_error_type": self.last_error_type,
        }

    def get(self, exchange_id: str) -> dict[str, Any]:
        UUID(exchange_id)
        with self._lock:
            row = (
                self._db()
                .execute(
                    "SELECT metadata FROM exchanges WHERE id=?",
                    (exchange_id,),
                )
                .fetchone()
            )
        if row is None:
            raise KeyError("API exchange was not found.")
        return json.loads(row["metadata"])

    def read(
        self,
        exchange_id: str,
        direction: str,
        *,
        offset: int = 0,
        limit: int = 65_536,
    ) -> dict[str, Any]:
        metadata = self.get(exchange_id)
        if direction not in {"request", "response"} or offset < 0 or not 1 <= limit <= 1_048_576:
            raise ValueError("Invalid API body range.")
        result = bytearray()
        total = int(metadata[f"{direction}_bytes"])
        timings: list[dict[str, Any]] = []
        with self._lock:
            # SQLite slices only intersecting BLOB ranges; a 64 KiB page must
            # not load a multi-megabyte request or all prior chunks into Python.
            end = min(offset + limit, total)
            for row in self._db().execute(
                """
                WITH ranges AS (
                    SELECT sequence, received_at, length(content) AS size,
                        coalesce(sum(length(content)) OVER (
                            ORDER BY sequence ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
                        ), 0) AS start
                    FROM chunks WHERE exchange_id=? AND direction=?
                )
                SELECT r.*, substr(c.content, max(?, r.start)-r.start+1,
                                   min(?, r.start+r.size)-max(?, r.start)) AS part
                FROM ranges r JOIN chunks c ON c.exchange_id=? AND c.direction=?
                     AND c.sequence=r.sequence
                WHERE r.start+r.size>? AND r.start<? ORDER BY r.sequence
                """,
                (exchange_id, direction, offset, end, offset, exchange_id, direction, offset, end),
            ):
                result.extend(row["part"])
                timings.append(
                    {
                        "sequence": row["sequence"],
                        "received_at": row["received_at"],
                        "offset_bytes": row["start"],
                        "bytes": row["size"],
                    }
                )
        raw = bytes(result)
        return {
            "content": raw.decode("utf-8", "replace"),
            "content_base64": base64.b64encode(raw).decode(),
            "offset_bytes": offset,
            "returned_bytes": len(raw),
            "total_bytes": total,
            "has_more": offset + len(raw) < total,
            "next_offset_bytes": offset + len(raw) if offset + len(raw) < total else None,
            "chunks": timings,
        }

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self.flush()
                self._connection.close()
                self._connection = None


class CaptureWriter:
    def __init__(
        self,
        store: ApiCaptureStore,
        metadata: dict[str, Any],
        redactor: SecretFilter,
    ) -> None:
        self.store = store
        self.metadata = metadata
        self.redactor = redactor
        self.filter = StreamSecretFilter(redactor)
        self.fields = CredentialFieldFilter(redactor)
        self.sequence = {"request": 0, "response": 0}
        self.digests = {"request": hashlib.sha256(), "response": hashlib.sha256()}
        self.started = time.monotonic()
        self.disabled = False
        self.finished = False

    def append(self, direction: str, content: bytes) -> None:
        if not content or self.disabled:
            return
        try:
            self.store.append_chunk(self, direction, content)
        except Exception as error:
            self.disabled = True
            self.store.failure(error)

    def received(self, content: bytes) -> None:
        self.append("response", self.filter.feed(self.fields.feed(content)))

    def headers(self, status: int, headers: Mapping[str, str]) -> None:
        extra_secrets: list[str] = []
        for key, value in headers.items():
            if _PRIVATE_HEADER.search(key):
                if key.casefold() == "set-cookie":
                    extra_secrets.append(value.split(";", 1)[0].partition("=")[2])
                else:
                    extra_secrets.append(value)
        self.redactor.include(extra_secrets)
        self.metadata.update(
            status_code=status,
            response_headers=self.redactor.headers(headers),
            omitted_response_header_names=[key for key in headers if _PRIVATE_HEADER.search(key)],
            response_started_at=_now(),
        )
        self._update()

    def finish(self, state: str, error: BaseException | None = None) -> None:
        if self.finished:
            return
        self.append("response", self.filter.feed(self.fields.feed(b"", final=True), final=True))
        self.metadata.update(
            state=state,
            ended_at=_now(),
            elapsed_seconds=time.monotonic() - self.started,
            response_complete=state == "completed",
            redacted=self.redactor.changed,
        )
        if error is not None:
            self.metadata["error_type"] = type(error).__name__
            self.metadata["error"] = self.redactor.clean(str(error).encode()).decode(
                "utf-8", "replace"
            )
        self._update()
        self.finished = True

    def _update(self) -> None:
        if not self.disabled:
            try:
                self.store.update(self.metadata)
            except Exception as error:
                self.disabled = True
                self.store.failure(error)
