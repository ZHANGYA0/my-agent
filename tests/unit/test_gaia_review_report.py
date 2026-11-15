from __future__ import annotations

import json
import sqlite3
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.build_gaia_review_report import build

TASK = "11111111-1111-1111-1111-111111111111"


def fixture(tmp_path: Path) -> Namespace:
    root = tmp_path / "dataset"
    validation = root / "validation"
    validation.mkdir(parents=True)
    metadata = validation / "metadata.jsonl"
    metadata.write_text(
        json.dumps(
            {
                "task_id": TASK,
                "Question": "What is six times seven?",
                "Final answer": "42",
                "Level": 1,
            }
        ),
        encoding="utf-8",
    )
    batch = tmp_path / "batch"
    case = batch / "cases" / TASK
    case.mkdir(parents=True)
    (batch / "manifest.json").write_text(
        json.dumps({"code_snapshot_sha256": "synthetic"}),
        encoding="utf-8",
    )
    (batch / "results.json").write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "task_id": TASK,
                        "model": "synthetic",
                        "correct": False,
                        "status": "completed",
                        "duration_ms": 2500,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (batch / "predictions.jsonl").write_text(
        json.dumps(
            {
                "task_id": TASK,
                "model_answer": "41",
            }
        ),
        encoding="utf-8",
    )
    with sqlite3.connect(case / "events.db") as db:
        db.execute("CREATE TABLE agent_events (sequence INTEGER, type TEXT, payload TEXT)")
        db.executemany(
            "INSERT INTO agent_events VALUES (?,?,?)",
            [
                (1, "model.completed", json.dumps({"reasoning": "PRIVATE_REASONING"})),
                (2, "run.completed", json.dumps({"output": "FINAL ANSWER: 41"})),
            ],
        )
    notes = tmp_path / "notes.json"
    notes.write_text(
        json.dumps(
            {
                "opening": "A same-input repeat, not a new full score.",
                "findings": ["The public result differs."],
                "boundaries": "Offline review only.",
                "cases": [
                    {
                        "task_id": TASK,
                        **{
                            k: k
                            for k in (
                                "title",
                                "question_zh",
                                "phenomenon",
                                "cause",
                                "attempts",
                                "result",
                                "next",
                                "confidence",
                                "short_cause",
                                "short_result",
                            )
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return Namespace(
        dataset_root=root,
        metadata=metadata,
        run_directory=[batch],
        notes=notes,
        scenes_directory=tmp_path / "scenes",
        output_directory=tmp_path / "review",
    )


def test_report_preserves_original_question_actual_answer_and_review(tmp_path: Path) -> None:
    args = fixture(tmp_path)
    before = args.metadata.read_bytes()
    assert build(args) == {"cases": 1, "strict_correct": 0, "models_called": 0}
    text = (args.output_directory / f"{TASK}.md").read_text(encoding="utf-8")
    assert "six times seven" in text and "| 41 | 42 |" in text
    assert "FINAL ANSWER: 41" in text and "PRIVATE_REASONING" not in text
    assert "2.5" in text and args.metadata.read_bytes() == before
    assert "cause" in text and "attempts" in text
    with pytest.raises(FileExistsError):
        build(args)


def test_report_rejects_duplicate_or_missing_review_and_dataset_output(tmp_path: Path) -> None:
    args = fixture(tmp_path)
    args.run_directory *= 2
    with pytest.raises(ValueError, match="canonical"):
        build(args)
    args.run_directory = args.run_directory[:1]
    saved = json.loads(args.notes.read_text(encoding="utf-8"))
    saved["cases"] = []
    args.notes.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(ValueError, match="match executed"):
        build(args)
    args.output_directory = args.dataset_root / "report"
    with pytest.raises(ValueError, match="outside dataset"):
        build(args)


def test_report_only_requires_attachments_of_reviewed_tasks(tmp_path: Path) -> None:
    args = fixture(tmp_path)
    original = args.metadata.read_text(encoding="utf-8")
    unrelated = {
        "task_id": "22222222-2222-2222-2222-222222222222",
        "Question": "Unselected attachment task",
        "Final answer": "unused",
        "Level": 3,
        "file_name": "not-downloaded.png",
    }
    args.metadata.write_text(original + "\n" + json.dumps(unrelated), encoding="utf-8")
    assert build(args)["cases"] == 1
    args.output_directory = tmp_path / "review-two"
    selected = json.loads(original)
    selected["file_name"] = "missing-selected.png"
    args.metadata.write_text(json.dumps(selected), encoding="utf-8")
    with pytest.raises(ValueError, match="reviewed task attachment"):
        build(args)
