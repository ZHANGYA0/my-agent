from __future__ import annotations

import json
import sqlite3
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.export_gaia_review import export


def _fixture(tmp_path: Path) -> Namespace:
    task = "11111111-1111-1111-1111-111111111111"
    dataset = tmp_path / "dataset"
    validation = dataset / "validation"
    validation.mkdir(parents=True)
    metadata = validation / "metadata.jsonl"
    metadata.write_text(
        json.dumps(
            {
                "task_id": task,
                "Question": "What is six times seven?",
                "Final answer": "42",
                "Level": 1,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    handoff = tmp_path / "handoff.md"
    handoff.write_text(task, encoding="utf-8")
    batch = tmp_path / "batch"
    case = batch / "cases" / task
    case.mkdir(parents=True)
    (batch / "manifest.json").write_text("{}", encoding="utf-8")
    (batch / "results.json").write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "task_id": task,
                        "model": "synthetic",
                        "correct": False,
                        "status": "completed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with sqlite3.connect(case / "events.db") as db:
        db.execute("CREATE TABLE agent_events (sequence INTEGER, type TEXT, payload TEXT)")
        db.executemany(
            "INSERT INTO agent_events VALUES (?,?,?)",
            [
                (
                    1,
                    "model.completed",
                    json.dumps(
                        {
                            "final_text": "FINAL ANSWER: 41",
                            "reasoning": "PRIVATE_REASONING",
                        }
                    ),
                ),
                (2, "run.completed", json.dumps({"output": "FINAL ANSWER: 41"})),
            ],
        )
    return Namespace(
        dataset_root=dataset,
        metadata=metadata,
        handoff=handoff,
        run_directory=[batch],
        output_directory=tmp_path / "review",
    )


def test_export_preserves_sources_and_separates_answer_key_from_public_trace(
    tmp_path: Path,
) -> None:
    args = _fixture(tmp_path)
    original = args.metadata.read_bytes()
    result = export(args)
    assert result == {"cases": 1, "models_called": 0, "raw_sources_unchanged": True}
    document = (args.output_directory / "11111111-1111-1111-1111-111111111111.md").read_text(
        encoding="utf-8",
    )
    assert "six times seven" in document
    assert "42" in document and "FINAL ANSWER: 41" in document
    assert "PRIVATE_REASONING" not in document
    assert args.metadata.read_bytes() == original
    assert (args.output_directory / "manifest.json").is_file()
    with pytest.raises(FileExistsError):
        export(args)


def test_export_rejects_output_in_dataset_and_unknown_cases(tmp_path: Path) -> None:
    args = _fixture(tmp_path)
    args.output_directory = args.dataset_root / "review"
    with pytest.raises(ValueError, match="outside dataset"):
        export(args)
    args.output_directory = tmp_path / "review"
    args.handoff.write_text("22222222-2222-2222-2222-222222222222", encoding="utf-8")
    with pytest.raises(ValueError, match="original validation"):
        export(args)


@pytest.mark.parametrize("status", ["failed", "paused", "completed"])
def test_export_marks_runs_without_final_delivery_as_unscored(
    tmp_path: Path,
    status: str,
) -> None:
    args = _fixture(tmp_path)
    batch = args.run_directory[0]
    path = batch / "results.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["cases"][0]["status"] = status
    path.write_text(json.dumps(data), encoding="utf-8")
    db_path = batch / "cases" / data["cases"][0]["task_id"] / "events.db"
    with sqlite3.connect(db_path) as db:
        db.execute("DELETE FROM agent_events WHERE type='run.completed'")
    export(args)
    document = (args.output_directory / f"{data['cases'][0]['task_id']}.md").read_text(
        encoding="utf-8",
    )
    assert "未形成可评分的最终交付" in document
    assert "- 原始严格评分: 未通过" not in document


def test_export_explicitly_marks_case_missing_from_run_results(tmp_path: Path) -> None:
    args = _fixture(tmp_path)
    (args.run_directory[0] / "results.json").write_text('{"cases": []}', encoding="utf-8")
    export(args)
    document = (args.output_directory / "11111111-1111-1111-1111-111111111111.md").read_text(
        encoding="utf-8",
    )
    assert "所选批次没有本题执行记录" in document
