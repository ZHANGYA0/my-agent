from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest


def run_worker(phase: str, run_id: str, marker: Path) -> None:
    worker = Path(__file__).with_name("_postgres_recovery_worker.py")
    subprocess.run(
        [sys.executable, str(worker), phase, run_id, str(marker)],
        check=True,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )


@pytest.mark.skipif(
    "MY_AGENT_TEST_POSTGRES_URL" not in os.environ,
    reason="requires a real PostgreSQL URL",
)
def test_real_postgres_cross_process_recovery_does_not_repeat_side_effect(
    tmp_path: Path,
) -> None:
    approval_run = str(uuid4())
    approval_marker = tmp_path / "approved.marker"
    run_worker("prepare-approval", approval_run, approval_marker)
    assert not approval_marker.exists()

    run_worker("resume-approval", approval_run, approval_marker)
    assert approval_marker.read_text(encoding="utf-8").splitlines() == [
        f"{approval_run}:marker-call"
    ]

    uncertain_run = str(uuid4())
    uncertain_marker = tmp_path / "uncertain.marker"
    run_worker("prepare-uncertain", uncertain_run, uncertain_marker)
    run_worker("recover-uncertain", uncertain_run, uncertain_marker)
    assert not uncertain_marker.exists()
