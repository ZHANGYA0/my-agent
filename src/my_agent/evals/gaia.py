"""Offline GAIA dataset loading and answer grading for local benchmark runs.

The official dataset is gated. This module never downloads or republishes it.
"""

from __future__ import annotations

import json
import math
import re
import string
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import cast


@dataclass(frozen=True, slots=True)
class GaiaCase:
    task_id: str
    question: str
    answer: str
    level: int
    attachment: Path | None


def load_gaia_cases(
    metadata: Path, dataset_root: Path, *, require_attachments: bool = True
) -> list[GaiaCase]:
    """Load validation data, rejecting unsafe paths and required missing files."""

    root = dataset_root.resolve()
    source = metadata.resolve()
    if not source.is_file() or not source.is_relative_to(root):
        raise ValueError("GAIA metadata must be a file inside the dataset root.")
    if "validation" not in source.parts:
        raise ValueError("Only the GAIA validation split has local ground-truth answers.")

    rows = _read_rows(source)
    cases: list[GaiaCase] = []
    seen: set[str] = set()
    for row in rows:
        task_id = _required_text(row, "task_id")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task_id):
            raise ValueError(f"Unsafe GAIA task_id: {task_id}")
        if task_id in seen:
            raise ValueError(f"Duplicate GAIA task_id: {task_id}")
        seen.add(task_id)
        question = _required_text(row, "Question")
        answer = _required_text(row, "Final answer")
        level_value = row.get("Level")
        if not isinstance(level_value, (int, str)) or isinstance(level_value, bool):
            raise ValueError(f"Invalid GAIA level for {task_id}.")
        level = int(level_value)
        if level not in (1, 2, 3):
            raise ValueError(f"Invalid GAIA level for {task_id}: {level}")

        attachment: Path | None = None
        file_path = row.get("file_path")
        raw_path = file_path or row.get("file_name")
        if raw_path:
            relative = Path(str(raw_path))
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"Unsafe GAIA attachment path for {task_id}.")
            base = root if file_path else source.parent
            candidate = (base / relative).resolve()
            if not candidate.is_relative_to(root) or (
                require_attachments and not candidate.is_file()
            ):
                raise ValueError(f"Missing or escaping GAIA attachment for {task_id}.")
            attachment = candidate
        cases.append(GaiaCase(task_id, question, answer, level, attachment))
    return cases


def select_gaia_cases(
    cases: Iterable[GaiaCase],
    *,
    limit: int,
    levels: set[int] | None = None,
    without_attachments: bool = False,
) -> list[GaiaCase]:
    """Select before running, with a stable order independent of source row order."""

    if limit < 1:
        raise ValueError("GAIA limit must be positive.")
    selected = [
        case
        for case in cases
        if (levels is None or case.level in levels)
        and (not without_attachments or case.attachment is None)
    ]
    return sorted(selected, key=lambda case: case.task_id)[:limit]


def extract_final_answer(
    output: str | None, *, structured_final_text: str | None = None
) -> str | None:
    """Accept an explicit text marker or a verified structured terminal answer.

    The latter must be the exact answer emitted by the runtime, not incidental
    JSON quoted in a model's prose or an earlier tool result.
    """

    if not output:
        return None
    matches = list(re.finditer(r"FINAL ANSWER\s*:\s*", output, flags=re.IGNORECASE))
    if matches:
        answer = output[matches[-1].end() :].strip()
        return answer or None
    if structured_final_text is None:
        return None
    try:
        parsed = cast(object, json.loads(structured_final_text))
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    terminal = cast(dict[str, object], parsed)
    if set(terminal) != {"final_answer"}:
        return None
    answer = terminal["final_answer"]
    if not isinstance(answer, str) or not answer.strip():
        return None
    return answer.strip() if answer.strip() == output.strip() else None


def gaia_answer_matches(model_answer: str | None, ground_truth: str) -> bool:
    """Match GAIA's published numeric, list, and string normalization rules."""

    answer = model_answer if model_answer is not None else "None"
    if _is_float(ground_truth):
        return _number(answer) == float(ground_truth)
    if "," in ground_truth or ";" in ground_truth:
        expected = re.split(r"[,;]", ground_truth)
        actual = re.split(r"[,;]", answer)
        if len(expected) != len(actual):
            return False
        return all(
            _number(got) == float(want)
            if _is_float(want)
            else _normalize(got, remove_punctuation=False)
            == _normalize(want, remove_punctuation=False)
            for got, want in zip(actual, expected, strict=True)
        )
    return _normalize(answer) == _normalize(ground_truth)


def _read_rows(path: Path) -> list[dict[str, object]]:
    if path.suffix == ".jsonl":
        rows: list[dict[str, object]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                parsed = cast(object, json.loads(line))
                if not isinstance(parsed, dict):
                    raise ValueError("GAIA metadata rows must be JSON objects.")
                rows.append(cast(dict[str, object], parsed))
        return rows
    if path.suffix == ".parquet":
        try:
            import pyarrow.parquet as parquet  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "GAIA Parquet loading requires optional dependency pyarrow."
            ) from exc
        return cast(
            list[dict[str, object]],
            parquet.read_table(path).to_pylist(),  # type: ignore[reportUnknownMemberType]
        )
    raise ValueError("GAIA metadata must be metadata.jsonl or metadata.parquet.")


def _required_text(row: dict[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"GAIA metadata has missing {key}.")
    return value


def _is_float(value: str) -> bool:
    try:
        float(value)
    except ValueError:
        return False
    return True


def _number(value: str) -> float | None:
    cleaned = value.replace("$", "").replace("%", "").replace(",", "")
    try:
        number = float(cleaned)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _normalize(value: str, *, remove_punctuation: bool = True) -> str:
    compact = re.sub(r"\s", "", value).lower()
    if remove_punctuation:
        return compact.translate(str.maketrans("", "", string.punctuation))
    return compact
