"""Summarize existing evidence and source hashes; never rerun network/model calls."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "workspace/verification/browser-session-20261018"
FILES = [
    "context/tool_delivery.py",
    "application/service.py",
    "apps/cli.py",
    "composition/bootstrap.py",
    "domain/events.py",
    "domain/models.py",
    "runtime/invariants.py",
    "runtime/loop.py",
    "runtime/protocol.py",
    "runtime/reducer.py",
    "tools/adapters/browser_sessions.py",
    "tools/adapters/cdp_browser.py",
    "tools/adapters/chromium_interaction.py",
    "tools/adapters/session_browser.py",
    "tools/builtin/browser.py",
    "tools/builtin/browser_interact.py",
    "tools/builtin/browser_handoff.py",
    "tools/builtin/results.py",
    "tools/executor.py",
    "tools/external_protocol.py",
    "tools/protocol.py",
]


def digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def main() -> None:
    static_checks: list[dict[str, Any]] = []
    for command in (
        [
            str(ROOT / ".venv/Scripts/ruff.exe"),
            "check",
            *[str(ROOT / "src/my_agent" / name) for name in FILES],
        ],
        [
            str(ROOT / ".venv/Scripts/pyright.exe"),
            *[str(ROOT / "src/my_agent" / name) for name in FILES],
        ],
    ):
        check = subprocess.run(
            command,
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
        )
        static_checks.append(
            {
                "program": Path(command[0]).name,
                "exit_code": check.returncode,
                "stdout": check.stdout,
                "stderr": check.stderr,
            }
        )
    tests: list[dict[str, Any]] = []
    for path in sorted(EVIDENCE.glob("*.xml")):
        suites = ET.parse(path).getroot()
        cases = list(suites.iter("testcase"))
        tests.append(
            {
                "file": path.name,
                "total": len(cases),
                "failed": [
                    case.attrib.get("name")
                    for case in cases
                    if case.find("failure") is not None or case.find("error") is not None
                ],
                "skipped": [
                    case.attrib.get("name") for case in cases if case.find("skipped") is not None
                ],
                "sha256": digest(path),
            }
        )
    sources = [
        {
            "file": "src/my_agent/" + name,
            "before_sha256": digest(EVIDENCE / "before-src/src/my_agent" / name),
            "after_sha256": digest(ROOT / "src/my_agent" / name),
        }
        for name in FILES
    ]
    reports = [
        json.loads(path.read_text("utf-8"))
        for path in sorted((EVIDENCE / "sciencedirect").glob("*-report.json"))
    ]
    settings = "my_agent/composition/settings.py"
    record = {
        "recorded_at": datetime.now(UTC).isoformat(),
        "static_checks_modified_source": static_checks,
        "source_hashes": sources,
        "test_reports": tests,
        "local": json.loads((EVIDENCE / "local-final/report.json").read_text("utf-8")),
        "sciencedirect": {
            "reports": reports,
            "user_feedback": "仍无法通过验证",
            "catalog_access_passed": False,
            "pagination_filter_tested": False,
        },
        "whole_project_typecheck_existing_settings_unchanged": (
            digest(ROOT / "src" / settings) == digest(EVIDENCE / "baseline-src" / settings)
        ),
        "note": "Null before hash means no pre-edit snapshot for this file; do not infer a clean "
        "HEAD baseline. SDK baseline shadow used schema 21 and reproduced the timeout. "
        "Intermediate failures are intentionally retained. No commit/push or GAIA rerun.",
    }
    (EVIDENCE / "final-audit.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "audit": str(EVIDENCE / "final-audit.json"),
                "test_reports": len(tests),
                "source_files": len(sources),
                "sciencedirect_access_passed": False,
            }
        )
    )


if __name__ == "__main__":
    main()
