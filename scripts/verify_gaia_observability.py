"""Verify saved GAIA evidence read-only; never invokes a provider or modifies an archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from time import perf_counter
from uuid import UUID

from my_agent.observability.gaia_records import GaiaRecordArchive


def run(root: Path, output: Path) -> None:
    archive = GaiaRecordArchive([root])
    started = perf_counter()
    page = archive.list(limit=3)
    listed_at = perf_counter()
    checks: list[dict[str, object]] = []
    for row in page["items"]:
        identifier = row["attempt_id"]
        record = archive.get(identifier)
        database = Path(record["database"])
        before = hashlib.sha256(database.read_bytes()).hexdigest()
        detail = archive.detail(identifier, include_restricted=True)
        events = detail["events"]
        deferred = next((event for event in events if event["archive_payload_deferred"]), None)
        complete_matches_original = True
        payload_bytes = 0
        if deferred is not None:
            full = archive.events(
                identifier, preview=False, include_restricted=True, event_id=UUID(deferred["id"])
            )[0]
            with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
                raw = connection.execute(
                    "SELECT payload FROM agent_events WHERE id=?", (deferred["id"],)
                ).fetchone()[0]
            complete_matches_original = json.loads(raw) == full["payload"]
            payload_bytes = len(raw.encode("utf-8"))
        downloaded = 0
        for line in archive.event_download(identifier, include_restricted=True):
            json.loads(line)
            downloaded += 1
        after = hashlib.sha256(database.read_bytes()).hexdigest()
        checks.append(
            {
                "attempt_id": identifier,
                "task_id": row["task_id"],
                "batch": row["batch"],
                "event_count": len(events),
                "downloaded_events": downloaded,
                "deferred_count": detail["deferred_count"],
                "full_payload_bytes": payload_bytes,
                "full_payload_matches_original": complete_matches_original,
                "source_sha256_before": before,
                "source_sha256_after": after,
                "passed": before == after
                and complete_matches_original
                and downloaded == len(events),
            }
        )
    report = {
        "root": str(root.resolve()),
        "indexed_records": page["total"],
        "index_issues": page["issues"],
        "first_scan_seconds": round(listed_at - started, 3),
        "total_seconds": round(perf_counter() - started, 3),
        "checks": checks,
        "passed": bool(checks) and all(check["passed"] for check in checks),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("workspace"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.root.resolve(), args.output.resolve())
