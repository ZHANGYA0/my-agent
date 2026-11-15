"""Typed interface for the byte-preserved historical runner, exercised by its tests."""

import subprocess as subprocess
from pathlib import Path
from typing import Any

MODE: str
APPROVAL: str

def inside(path: str | Path, boundary: Path) -> Path: ...
def validate_selection(
    boundary: Path, proof_path: Path, tasks: list[str], output: Path
) -> dict[str, Any]: ...

class LaunchProxy:
    boundary: Path
    proof: Path
    tasks: list[str]
    solver: Path
    output: Path
    def __init__(
        self, boundary: Path, proof: Path, tasks: list[str], solver: Path, output: Path
    ) -> None: ...
    def Popen(self, argv: list[str], **kwargs: Any) -> subprocess.Popen[Any]: ...

def main() -> None: ...
