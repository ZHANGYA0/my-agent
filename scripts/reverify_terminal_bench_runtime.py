"""Versioned replay composition: add a verifier-only Python bootstrap runtime.

The reviewed v1 runner and dependency helper remain byte-identical. Only its
prepare-dependencies operation is extended; original test execution is unchanged.
All runtime preparation consumes the same remaining official verifier budget.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from scripts import reverify_terminal_bench as original
from scripts.prepare_terminal_bench import CommandJournal


class JournalRun(Protocol):
    def __call__(self, name: str, argv: list[str], *, timeout: float = 20) -> dict[str, Any]: ...


RUNTIME = "/tmp/tb-verifier-bootstrap-runtime"
RUNTIME_PATH = RUNTIME + "/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
GUARD = 'test "$TB_VERIFIER_ISOLATED" = 1 && test -f /.dockerenv'
PROBE = (
    "for candidate in python python3; do "
    'if command -v "$candidate" >/dev/null 2>&1 && '
    '"$candidate" -c "import venv,ensurepip" >/dev/null 2>&1; then '
    'command -v "$candidate"; exit 0; fi; done; exit 1'
)


def prepare_runtime(
    run: JournalRun,
    docker: str,
    container: str,
    budget: float,
    clock: Callable[[], float] = time.monotonic,
) -> float:
    """Only isolated verifier containers; no shell text comes from task outputs."""
    if not re.fullmatch(r"tb-verifier-envfix-[a-z0-9-]+", container):
        raise ValueError("Runtime preparation is restricted to owned verifier containers")
    start = clock()

    def execute(label: str, command: str, *, allowed: tuple[int, ...] = (0,)) -> dict[str, Any]:
        remaining = budget - (clock() - start)
        if remaining <= 0:
            raise TimeoutError("Official verifier budget exhausted by bootstrap runtime")
        result = run(
            label,
            [docker, "exec", "--user", "root", container, "sh", "-c", command],
            timeout=remaining,
        )
        if result["timed_out"] or result["exit_code"] not in allowed:
            raise RuntimeError(f"Verifier bootstrap runtime failed: {label}")
        return result

    execute("runtime-isolation-guard", GUARD)
    probe = execute("runtime-python-probe", PROBE, allowed=(0, 1))
    if probe["exit_code"] == 1:
        options = (
            "-o APT::Update::Error-Mode=any -o Acquire::Retries=1 "
            "-o Acquire::https::Verify-Peer=true -o Acquire::https::Verify-Host=true"
        )
        execute("runtime-signed-apt-update", "apt-get " + options + " update")
        execute(
            "runtime-python-package-install",
            "apt-get " + options + " install -y python3 python3-venv",
        )
        python = "/usr/bin/python3"
    else:
        python = probe["stdout"].strip()
        if not re.fullmatch(r"/[A-Za-z0-9_./+\-]+", python):
            raise ValueError("Invalid observed Python executable path")
    execute("runtime-venv-create", f"{python} -m venv {RUNTIME}")
    execute(
        "runtime-versions",
        f"{RUNTIME}/bin/python --version && {RUNTIME}/bin/python -m pip --version",
    )
    return budget - (clock() - start)


class RuntimeJournal(CommandJournal):
    def run(self, name: str, argv: list[str], *, timeout: float = 20) -> dict[str, Any]:
        if not name.endswith("-prepare-dependencies"):
            return super().run(name, argv, timeout=timeout)
        if len(argv) < 5 or argv[1] != "exec" or argv[3:5] != ["python", "/verifier_env.py"]:
            raise ValueError("Unexpected original dependency operation; refusing to adapt")
        tick = time.monotonic()
        remaining = prepare_runtime(super().run, argv[0], argv[2], timeout)
        if remaining <= 0:
            raise TimeoutError("No official verifier budget remains after runtime setup")
        changed = [
            argv[0],
            "exec",
            "--user",
            "root",
            argv[2],
            "env",
            "PATH=" + RUNTIME_PATH,
            RUNTIME + "/bin/python",
            *argv[4:],
        ]
        index = changed.index("--budget") + 1
        original_sub_budget = float(argv[argv.index("--budget") + 1])
        changed[index] = str(min(original_sub_budget, remaining))
        result = super().run(name, changed, timeout=remaining)
        # This operation's wall duration includes the preceding runtime operations.
        # They also retain separate complete command receipts in the same journal.
        result["runtime_setup_included_seconds"] = time.monotonic() - tick
        return result


def main() -> None:
    if "--output" not in sys.argv:
        raise ValueError("Explicit independent output required")
    output = Path(sys.argv[sys.argv.index("--output") + 1]).resolve()
    if output.exists():
        raise FileExistsError("Existing output must not be overwritten")
    original.CommandJournal = RuntimeJournal
    try:
        original.main()
    finally:
        if output.is_dir():
            record = {
                "mode": "verifier_runtime_bootstrap_composition",
                "source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "original_runner_sha256": original.digest(Path(original.__file__)),
                "changes": (
                    "Only prepare-dependencies adds isolated temporary Python/venv; "
                    "original test command, answers, resources and total budget unchanged"
                ),
                "model_calls": 0,
            }
            (output / "runtime-composition.json").write_text(
                json.dumps(record, indent=2), encoding="utf-8"
            )


if __name__ == "__main__":
    main()
