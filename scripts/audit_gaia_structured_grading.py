"""Read-only regrade of a saved GAIA run after structured-terminal parsing changes.

Does not modify the original results or predictions and never prints answer keys.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any, cast

from my_agent.evals.gaia import extract_final_answer, gaia_answer_matches, load_gaia_cases


def audit(run_directory: Path) -> dict[str, object]:
    manifest = cast(dict[str, Any], json.loads((run_directory / "manifest.json").read_text()))
    results = cast(dict[str, Any], json.loads((run_directory / "results.json").read_text()))
    cases = {
        case.task_id: case
        for case in load_gaia_cases(
            Path(manifest["metadata"]),
            Path(manifest["dataset_root"]),
            require_attachments=False,
        )
    }
    changes: list[dict[str, object]] = []
    rescored_correct = 0
    for row in cast(list[dict[str, Any]], results["cases"]):
        task_id = str(row["task_id"])
        path = run_directory / "cases" / task_id / "events.db"
        with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as db:
            terminal = db.execute(
                "SELECT payload FROM agent_events WHERE type = 'run.completed' "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            model = db.execute(
                "SELECT payload FROM agent_events WHERE type = 'model.completed' "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
        output = json.loads(terminal[0]).get("output") if terminal else None
        final_text = json.loads(model[0]).get("final_text") if model else None
        answer = extract_final_answer(output, structured_final_text=final_text)
        correct = (
            row["status"] == "completed"
            and answer is not None
            and gaia_answer_matches(answer, cases[task_id].answer)
        )
        rescored_correct += int(correct)
        if correct != row["correct"] or (answer is not None) != row["format_ok"]:
            changes.append(
                {
                    "task_id": task_id,
                    "recorded_correct": row["correct"],
                    "rescored_correct": correct,
                    "recorded_format_ok": row["format_ok"],
                    "rescored_format_ok": answer is not None,
                }
            )
    return {
        "selected": len(manifest["selected_task_ids"]),
        "recorded": len(results["cases"]),
        "original_correct": sum(row["correct"] for row in results["cases"]),
        "rescored_correct": rescored_correct,
        "changes": changes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.run_directory), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
