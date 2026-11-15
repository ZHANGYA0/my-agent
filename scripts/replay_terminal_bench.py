"""Read retained container commands and native delivery without re-executing work."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any


def replay(agent_directory: Path) -> int:
    database = agent_directory / "terminal-commands.db"
    if not database.is_file():
        raise FileNotFoundError("No terminal command journal at this agent directory")
    uri = "file:" + database.resolve().as_posix() + "?mode=ro"
    count = 0
    with sqlite3.connect(uri, uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        for number, start, end, request_json, result_json, error_type in db.execute(
            "SELECT * FROM commands ORDER BY rpc_id",
        ):
            count += 1
            request = json.loads(request_json)
            result: dict[str, Any] = json.loads(result_json) if result_json else {}
            print(
                f"\n#{number} {start} -> {end} exit={result.get('exit_code')} "
                f"error={error_type or result.get('error_type')}"
            )
            print("cwd:", request.get("cwd"), "run:", request.get("run_id"))
            print("command:\n" + request["command"])
            print("stdout:\n" + result.get("stdout", ""))
            print("stderr:\n" + result.get("stderr", ""))
            if not result_json:
                print("No completion result was recorded; not assumed successful.")
    final = agent_directory / "native/final.json"
    if final.is_file():
        print("\nNative final:\n" + final.read_text(encoding="utf-8"))
    print(f"\nRead-only replay: {count} recorded commands; zero re-execution/model calls.")
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("agent_directory", type=Path)
    args = parser.parse_args()
    replay(args.agent_directory)


if __name__ == "__main__":
    main()
