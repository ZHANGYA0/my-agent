"""Public GDPval inputs and local delivery evidence, separate from quality grading.

Expert files and rubrics are evaluator-only data. A valid file is not a GDPval win.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

PUBLIC_FIELDS = frozenset({"task_id", "sector", "occupation", "prompt", "reference_files"})
ADAPTER_INSTRUCTIONS = (
    "Complete the original occupational task using the supplied reference files and "
    "available tools. Reference paths are listed in the user input. Create actual final "
    "deliverable files under output_files/ in the workspace; finish with their relative "
    "paths and a brief description. Work locally: do not send messages, upload deliverables "
    "to external services or modify external systems. Research independent primary sources "
    "if needed; do not seek GDPval dataset copies, expert deliverables, rubrics, benchmark "
    "answers or evaluation records. No clarification response is available in this one-shot "
    "evaluation. State material assumptions when necessary."
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def public_case(row: dict[str, Any]) -> dict[str, Any]:
    """An allowlist, never a denylist of known answer-field spellings."""
    result = {k: row[k] for k in PUBLIC_FIELDS}
    if not isinstance(result["prompt"], str) or not result["prompt"].strip():
        raise ValueError("Empty original task prompt")
    for name in result["reference_files"]:
        reference_path(name)
    return result


def reference_path(value: str) -> PurePosixPath:
    p = PurePosixPath(value)
    if (
        p.is_absolute()
        or ".." in p.parts
        or "\\" in value
        or len(p.parts) != 3
        or p.parts[0] != "reference_files"
    ):
        raise ValueError("Reference must be a relative original reference_files path")
    return p


def task_prompt(case: dict[str, Any]) -> str:
    case = public_case(case)
    paths = "\n".join("- " + n for n in case["reference_files"]) or "(No attached reference files.)"
    return case["prompt"] + "\n\nAvailable reference files in this workspace:\n" + paths


def benchmark_source(value: str, task_id: str) -> bool:
    text = value.casefold()
    return (
        "gdpval" in text
        or task_id.casefold() in text
        or "deliverable_files/" in text
        or "rubric_json" in text
    )


def exclusive_claim(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump({"claimed_at": datetime.now(UTC).isoformat(), **payload}, stream, indent=2)


def provider_blocker(result: dict[str, Any]) -> str | None:
    """Account-level provider failures stop a batch; task/tool errors do not.

    String fallbacks support historical SDK402 and structured subscription
    errors. Untrusted task or tool text is not scanned.
    """
    for event in result.get("failure_events", []):
        if event.get("type") not in {"model.failed", "run.failed"}:
            continue
        payload = event.get("payload", {})
        if payload.get("category") == "account_quota":
            return "provider_account_quota"
        message = str(payload.get("error", "")).casefold()
        if (
            "modelprovidererror" in message
            and "error code: 400" in message
            and re.search(r"['\"]code['\"]\s*:\s*['\"]invalidsubscription['\"]", message)
        ):
            return "provider_subscription"
        if "modelprovidererror" in message and (
            "error code: 402" in message or "insufficient_balance_error" in message
        ):
            return "provider_account_quota"
    return None


def inspect_delivery(path: Path, workspace: Path) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_relative_to(workspace.resolve()) or path.is_symlink():
        raise ValueError("Delivery escapes case workspace")
    result: dict[str, Any] = {
        "path": path.relative_to(workspace).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": digest(path),
        "format_valid": None,
        "quality_grade": None,
        "official_GDPval_grade": None,
    }
    if path.stat().st_size > 64 * 1024**2:
        return {**result, "inspection_limit": "file larger than64MiB; not parsed"}
    suffix = path.suffix.casefold()
    try:
        if suffix in {".xlsx", ".docx", ".pptx"}:
            with zipfile.ZipFile(path) as archive:
                entries = archive.infolist()
                if len(entries) > 20000 or sum(e.file_size for e in entries) > 128 * 1024**2:
                    raise ValueError("Office archive expansion cap")
                required = {
                    ".xlsx": "xl/workbook.xml",
                    ".docx": "word/document.xml",
                    ".pptx": "ppt/presentation.xml",
                }[suffix]
                if required not in archive.namelist() or archive.testzip() is not None:
                    raise ValueError("Invalid office archive")
            if suffix == ".xlsx":
                from openpyxl import load_workbook

                book = load_workbook(path, read_only=True, data_only=False)
                result["sheets"] = [
                    {"name": s.title, "rows": s.max_row, "columns": s.max_column}
                    for s in book.worksheets
                ]
                result["formulas_in_bounded_scan"] = sum(
                    1
                    for s in book
                    for row in s.iter_rows(
                        max_row=min(s.max_row or 0, 5000), max_col=min(s.max_column or 0, 100)
                    )
                    for c in row
                    if c.data_type == "f"
                )
                result["spreadsheet_scan_cap"] = {"rows_per_sheet": 5000, "columns": 100}
                book.close()
            elif suffix == ".docx":
                from docx import Document

                doc = Document(str(path))
                result.update(
                    paragraphs=len(doc.paragraphs),
                    tables=len(doc.tables),
                    extracted_text="\n".join(p.text for p in doc.paragraphs)[:60000],
                )
            else:
                from pptx import Presentation

                pres = Presentation(str(path))
                result.update(
                    slides=len(pres.slides),
                    extracted_text="\n".join(
                        text
                        for slide in pres.slides
                        for sh in slide.shapes
                        if isinstance(text := getattr(sh, "text", None), str)
                    )[:60000],
                )
            result["format_valid"] = True
        elif suffix == ".pdf":
            from pypdf import PdfReader

            pdf = PdfReader(path)
            result.update(
                format_valid=len(pdf.pages) > 0,
                pages=len(pdf.pages),
                extracted_text="\n".join(p.extract_text() or "" for p in pdf.pages)[:60000],
            )
        elif suffix in {".png", ".jpg", ".jpeg", ".bmp"}:
            from PIL import Image

            with Image.open(path) as im:
                result.update(image_size=list(im.size), image_mode=im.mode)
                im.verify()
            result["format_valid"] = True
        elif suffix in {".txt", ".md", ".csv", ".json", ".html", ".svg"}:
            text = path.read_text(encoding="utf-8-sig")
            if suffix == ".json":
                json.loads(text)
            result.update(format_valid=bool(text.strip()), extracted_text=text[:60000])
    except Exception as exc:
        result.update(format_valid=False, parse_error=type(exc).__name__ + ": " + str(exc)[:500])
    return result


def delivery_inventory(workspace: Path) -> list[dict[str, Any]]:
    directory = workspace / "output_files"
    if not directory.exists():
        return []
    return [inspect_delivery(p, workspace) for p in sorted(directory.rglob("*")) if p.is_file()]
