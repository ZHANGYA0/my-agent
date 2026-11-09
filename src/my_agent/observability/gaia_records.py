"""Read-only discovery of existing GAIA archives, never a benchmark executor."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any, cast
from uuid import UUID

from my_agent.domain.events import AgentEvent

_SKIP = {".git", ".venv", "node_modules", "dataset", "__pycache__", ".my-agent", "artifacts"}
_MANIFEST_KEYS = {
    "benchmark",
    "provider",
    "model",
    "started_at",
    "selected_task_ids",
    "metadata_sha256",
    "code_snapshot_sha256",
    "git_commit",
    "max_turns",
    "max_seconds",
    "dry_run",
    "terminal_synthesis_enabled",
    "web_search_backend",
    "source",
    "experiment",
}
_RESULT_KEYS = {
    "task_id",
    "level",
    "status",
    "model",
    "correct",
    "format_ok",
    "run_id",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "approval_required",
    "external_blocker",
}
_LIFECYCLES = {
    "run.started": "unfinished",
    "run.completed": "completed",
    "run.failed": "failed",
    "run.cancelled": "cancelled",
    "run.paused": "paused",
    "run.resumed": "unfinished",
}


class GaiaRecordArchive:
    def __init__(self, roots: list[Path]) -> None:
        self.roots = tuple(dict.fromkeys(path.resolve() for path in roots))
        self.entries: dict[str, dict[str, Any]] = {}
        self.issues: list[dict[str, str]] = []
        self._cache: dict[str, tuple[tuple[int, ...], list[dict[str, Any]]]] = {}
        self._lock = RLock()

    def _checked(self, path: Path) -> Path:
        target = path.resolve()
        if not any(target.is_relative_to(root) for root in self.roots):
            raise PermissionError("Archive path is outside configured GAIA roots.")
        return target

    @contextmanager
    def _connect(self, path: Path) -> Generator[sqlite3.Connection]:
        target = self._checked(path)
        # Do not use immutable=1: completed and in-progress archives may have a WAL.
        connection = sqlite3.connect(
            target.as_uri() + "?mode=ro", uri=True, timeout=3, check_same_thread=False
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        try:
            yield connection
        finally:
            connection.close()

    def _json(self, path: Path) -> dict[str, Any]:
        value = json.loads(self._checked(path).read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError("Archive metadata must be a JSON object.")
        return cast(dict[str, Any], value)

    def refresh(self) -> None:
        with self._lock:
            self._refresh()

    def _refresh(self) -> None:
        entries: dict[str, dict[str, Any]] = {}
        issues: list[dict[str, str]] = []
        seen: set[Path] = set()
        for root_index, root in enumerate(self.roots):
            if not root.is_dir():
                continue
            for directory, names, files in os.walk(root, followlinks=False):
                names[:] = [
                    name
                    for name in names
                    if name not in _SKIP and not (Path(directory) / name).is_symlink()
                ]
                if "manifest.json" not in files:
                    continue
                batch = Path(directory)
                try:
                    manifest = self._json(batch / "manifest.json")
                    if not str(manifest.get("benchmark", "")).lower().startswith("gaia"):
                        continue
                    results_path = batch / "results.json"
                    raw_results: object = (
                        self._json(results_path).get("cases", []) if results_path.is_file() else []
                    )
                    if not isinstance(raw_results, list):
                        raise ValueError("Saved results.cases must be a JSON array.")
                    results = cast(list[Any], raw_results)
                    scores: dict[str, dict[str, Any]] = {
                        str(cast(dict[str, Any], row).get("task_id")): cast(dict[str, Any], row)
                        for row in results
                        if isinstance(row, dict)
                    }
                    cases = batch / "cases"
                    if not cases.is_dir():
                        continue
                    self._checked(cases)
                    for task in cases.iterdir():
                        database = task / "events.db"
                        if not database.is_file():
                            continue
                        try:
                            UUID(task.name)
                            resolved = self._checked(database)
                            if resolved in seen:
                                continue
                            seen.add(resolved)
                            paths = [
                                database,
                                Path(str(database) + "-wal"),
                                batch / "manifest.json",
                                results_path,
                            ]
                            signature = tuple(
                                number
                                for path in paths
                                for number in (
                                    (path.stat().st_mtime_ns, path.stat().st_size)
                                    if path.exists()
                                    else (0, 0)
                                )
                            )
                            key = str(resolved)
                            cached = self._cache.get(key)
                            if cached is not None and cached[0] == signature:
                                records = cached[1]
                            else:
                                records = self._inspect(
                                    resolved,
                                    task.name,
                                    manifest,
                                    scores.get(task.name, {}),
                                    f"{root_index}:{batch.relative_to(root).as_posix()}",
                                )
                                self._cache[key] = (signature, records)
                            for record in records:
                                entries[record["attempt_id"]] = record
                        except (OSError, ValueError, sqlite3.Error) as error:
                            issues.append(
                                {
                                    "source": str(database.relative_to(root)),
                                    "error_type": type(error).__name__,
                                }
                            )
                except (OSError, ValueError, sqlite3.Error) as error:
                    issues.append(
                        {"source": str(batch.relative_to(root)), "error_type": type(error).__name__}
                    )
        self.entries, self.issues = entries, issues
        self._cache = {key: value for key, value in self._cache.items() if Path(key) in seen}

    def _inspect(
        self,
        database: Path,
        task_id: str,
        manifest: dict[str, Any],
        result: dict[str, Any],
        batch_id: str,
    ) -> list[dict[str, Any]]:
        with self._connect(database) as connection:
            # The primary-key covering index avoids reading historical request bodies for the list.
            runs = connection.execute(
                "SELECT run_id, MIN(sequence) AS first, MAX(sequence) AS last, COUNT(*) AS total "
                "FROM agent_events GROUP BY run_id"
            ).fetchall()
            groups: dict[str, list[dict[str, Any]]] = {}
            for run in runs:
                start = connection.execute(
                    "SELECT * FROM agent_events WHERE run_id=? AND sequence=?",
                    (run["run_id"], run["first"]),
                ).fetchone()
                if start is None or start["type"] != "run.started":
                    continue
                data = dict(start)
                payload = json.loads(data["payload"])
                if not isinstance(payload, dict):
                    raise ValueError("Saved run.started payload must be an object.")
                payload = cast(dict[str, Any], payload)
                conversation = str(data.get("conversation_id") or run["run_id"])
                last = connection.execute(
                    "SELECT type,occurred_at FROM agent_events WHERE run_id=? AND type IN "
                    "('run.started','run.completed','run.failed','run.cancelled',"
                    "'run.paused','run.resumed') "
                    "ORDER BY sequence DESC LIMIT 1",
                    (run["run_id"],),
                ).fetchone()
                groups.setdefault(conversation, []).append(
                    {
                        "run_id": run["run_id"],
                        "input": str(payload.get("input", "")),
                        "model": str(payload.get("model", manifest.get("model", "unknown"))),
                        "started_at": data["occurred_at"],
                        "updated_at": last["occurred_at"] if last else data["occurred_at"],
                        "status": _LIFECYCLES.get(last["type"], "unknown") if last else "unknown",
                        "event_count": run["total"],
                    }
                )
            records: list[dict[str, Any]] = []
            for conversation, group in groups.items():
                ordered = sorted(group, key=lambda item: item["started_at"])
                first, latest = ordered[0], max(ordered, key=lambda item: item["updated_at"])
                score_matches = not result.get("run_id") or any(
                    row["run_id"] == result["run_id"] for row in ordered
                )
                records.append(
                    {
                        "attempt_id": hashlib.sha256(
                            f"{database}:{conversation}".encode()
                        ).hexdigest(),
                        "task_id": task_id,
                        "level": result.get("level"),
                        "batch": batch_id.partition(":")[2],
                        "batch_id": batch_id,
                        "conversation_id": conversation,
                        "run_id": latest["run_id"],
                        "question": first["input"],
                        "model": latest["model"],
                        "provider": manifest.get("provider", "unknown"),
                        "started_at": first["started_at"],
                        "updated_at": latest["updated_at"],
                        "status": latest["status"],
                        "original_score": result.get("correct") if score_matches else None,
                        "event_count": sum(row["event_count"] for row in ordered),
                        "run_count": len(ordered),
                        "database": str(database),
                        "manifest": {
                            key: value for key, value in manifest.items() if key in _MANIFEST_KEYS
                        },
                        "result": {
                            key: value for key, value in result.items() if key in _RESULT_KEYS
                        },
                    }
                )
            return records

    def list(
        self,
        *,
        query: str = "",
        level: int | None = None,
        batch: str = "",
        status: str = "",
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        self.refresh()
        needle = query.casefold().strip()
        records = [
            record
            for record in self.entries.values()
            if (level is None or record["level"] == level)
            and (not batch or record["batch_id"] == batch)
            and (not status or record["status"] == status)
            and (
                not needle
                or needle
                in " ".join(
                    str(record[key])
                    for key in ("question", "task_id", "batch", "model", "provider", "attempt_id")
                ).casefold()
            )
        ]
        records.sort(key=lambda item: (item["updated_at"], item["attempt_id"]), reverse=True)
        return {
            "items": [
                {
                    key: value
                    for key, value in record.items()
                    if key not in {"database", "manifest", "result"}
                }
                for record in records[offset : offset + limit]
            ],
            "total": len(records),
            "offset": offset,
            "has_more": offset + limit < len(records),
            "batches": sorted(
                {(item["batch_id"], item["batch"]) for item in self.entries.values()}
            ),
            "issues": self.issues,
        }

    def get(self, attempt_id: str) -> dict[str, Any]:
        if attempt_id not in self.entries:
            self.refresh()
        record = self.entries.get(attempt_id)
        if record is None:
            raise KeyError("GAIA archive attempt was not found.")
        self._checked(Path(record["database"]))
        return record

    def events(
        self,
        attempt_id: str,
        *,
        preview: bool = True,
        include_restricted: bool = False,
        event_id: UUID | None = None,
        types: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        record = self.get(attempt_id)
        with self._connect(Path(record["database"])) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(agent_events)")}
            predicate = (
                "COALESCE(conversation_id,run_id)=?" if "conversation_id" in columns else "run_id=?"
            )
            parameters: list[Any] = [record["conversation_id"]]
            if event_id is not None:
                predicate += " AND id=?"
                parameters.append(str(event_id))
            if types:
                predicate += f" AND type IN ({','.join('?' for _ in types)})"
                parameters.extend(types)
            if "sensitivity" in columns and not include_restricted:
                predicate += " AND sensitivity!='restricted'"
            # Keep small routing facts, defer bulky bodies until a step is selected.
            names = ",".join(f'"{column}"' for column in sorted(columns) if column != "payload")
            payload_sql = (
                (
                    "CASE WHEN length(payload)>24000 THEN json_remove(payload,"
                    "'$.request','$.output','$.final_text','$.reasoning',"
                    "'$.items','$.instructions') "
                    "ELSE payload END"
                )
                if preview
                else "payload"
            )
            rows = connection.execute(
                f"SELECT {names}, {payload_sql} AS payload, length(payload)>24000 AS deferred "
                f"FROM agent_events WHERE {predicate} ORDER BY occurred_at,run_id,sequence",
                parameters,
            ).fetchall()
        events: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            deferred = bool(data.pop("deferred")) and preview
            data["payload"] = json.loads(data["payload"])
            # Unknown future schemas stay visible as an explicit error, never silently migrated.
            event = AgentEvent.model_validate(data)
            events.append(dict(event.model_dump(mode="json"), archive_payload_deferred=deferred))
        return events

    def detail(self, attempt_id: str, *, include_restricted: bool = False) -> dict[str, Any]:
        record = self.get(attempt_id)
        events = self.events(attempt_id, include_restricted=include_restricted)
        return {
            "attempt": {
                key: value for key, value in record.items() if key not in {"manifest", "result"}
            },
            "manifest": record["manifest"],
            "result": record["result"],
            "events": events,
            "deferred_count": sum(event["archive_payload_deferred"] for event in events),
            "warnings": [
                "Read-only saved evidence. No model calls or regrading were performed.",
                "Original scores may describe diagnostic or reworded inputs; "
                "inspect the actual user input and batch.",
                "Large event payloads load on selection; "
                "the complete event download retains original payloads.",
                "Historical API exchanges and spans cannot be reconstructed "
                "if they were not captured.",
            ],
        }

    def snapshot(self, attempt_id: str) -> EventSnapshot:
        return EventSnapshot(
            [
                AgentEvent.model_validate(event)
                for event in self.events(
                    attempt_id,
                    preview=False,
                    include_restricted=True,
                    types=("artifact.created", "source.discovered", "source.read", "tool.failed"),
                )
            ]
        )

    def event_download(
        self, attempt_id: str, *, include_restricted: bool = False
    ) -> Iterator[bytes]:
        record = self.get(attempt_id)
        with self._connect(Path(record["database"])) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(agent_events)")}
            predicate = (
                "COALESCE(conversation_id,run_id)=?" if "conversation_id" in columns else "run_id=?"
            )
            if "sensitivity" in columns and not include_restricted:
                predicate += " AND sensitivity!='restricted'"
            cursor = connection.execute(
                f"SELECT * FROM agent_events WHERE {predicate} "
                "ORDER BY occurred_at,run_id,sequence",
                (record["conversation_id"],),
            )
            for row in cursor:
                data = dict(row)
                data["payload"] = json.loads(data["payload"])
                yield (AgentEvent.model_validate(data).model_dump_json() + "\n").encode("utf-8")

    def blob_root(self, attempt_id: str) -> Path:
        return self._checked(
            Path(self.get(attempt_id)["database"]).parent / "workspace" / ".my-agent" / "artifacts"
        )


class EventSnapshot:
    """Read-only EventStore implementation for existing source/artifact services."""

    def __init__(self, events: list[AgentEvent]) -> None:
        self.events = events

    async def append(self, *args: Any, **kwargs: Any) -> AgentEvent:
        raise PermissionError("GAIA review snapshots cannot execute or append events.")

    async def load_all(self) -> list[AgentEvent]:
        return list(self.events)

    async def load(self, run_id: UUID) -> list[AgentEvent]:
        return sorted(
            [event for event in self.events if event.run_id == run_id],
            key=lambda event: event.sequence,
        )

    async def load_after(self, run_id: UUID, sequence: int) -> list[AgentEvent]:
        return [event for event in await self.load(run_id) if event.sequence > sequence]

    async def load_latest(self, run_id: UUID) -> AgentEvent | None:
        return next(iter(reversed(await self.load(run_id))), None)

    async def load_conversation(self, conversation_id: UUID) -> list[AgentEvent]:
        return [event for event in self.events if event.resolved_conversation_id == conversation_id]

    async def close(self) -> None:
        pass
