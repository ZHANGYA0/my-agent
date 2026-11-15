"""Verify PDF computation and isolation in the actual optional WSL sandbox.

No LLM, benchmark question, answer, network source, or credential is used.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from pypdf import PdfWriter

from my_agent.sandbox.protocol import CommandRequest
from my_agent.sandbox.wsl_bubblewrap import WslBubblewrapSandbox
from scripts.run_gaia_eval import sandbox_python_inventory


async def run(directory: Path, environment: str) -> None:
    directory = await asyncio.to_thread(directory.resolve)
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=False)
    fixture = directory / "fixture.pdf"

    def create_fixture() -> None:
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=300)
        writer.add_blank_page(width=400, height=500)
        writer.write(fixture)

    await asyncio.to_thread(create_fixture)
    sandbox = WslBubblewrapSandbox(directory, python_environment=environment)
    inventory = await sandbox_python_inventory(sandbox, directory)
    result = await sandbox.execute(
        CommandRequest(
            executable="python3",
            cwd=directory,
            workspace_access="read",
            timeout_seconds=10,
            arguments=[
                "-c",
                "import os,socket,json;from pypdf import PdfReader; "
                "assert not os.path.exists('/mnt/c');assert not os.path.exists('/home'); "
                "assert 'WSL_INTEROP' not in os.environ; "
                "assert os.statvfs('/workspace').f_flag & os.ST_RDONLY; "
                "assert os.statvfs('/opt/my-agent-python').f_flag & os.ST_RDONLY; "
                "assert socket.socket().connect_ex(('1.1.1.1',80)) != 0; "
                "p=PdfReader('/workspace/fixture.pdf');assert len(p.pages)==2; "
                "assert float(p.pages[1].mediabox.width)==400; "
                "assert p.pages[0].extract_text()==''; "
                "print(json.dumps({'isolation':True,'pdf_pages':len(p.pages),"
                "'second_page_width':float(p.pages[1].mediabox.width)}))",
            ],
        )
    )
    success = result.exit_code == 0 and not result.timed_out and not result.truncated
    record = {
        "created_at": datetime.now(UTC).isoformat(),
        "llm_called": False,
        "status": "success" if success else "failed",
        "inventory": inventory,
        "fixture_sha256": hashlib.sha256(await asyncio.to_thread(fixture.read_bytes)).hexdigest(),
        "dependency_spec_sha256": hashlib.sha256(
            await asyncio.to_thread(Path("scripts/wsl-sandbox-requirements.txt").read_bytes)
        ).hexdigest(),
        "result": json.loads(result.stdout) if success else {"exit_code": result.exit_code},
    }
    await asyncio.to_thread(
        (directory / "probe.json").write_text,
        json.dumps(record, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"status": record["status"], "record": str(directory / "probe.json")}))
    if not success:
        raise RuntimeError("Sandbox PDF/isolation verification failed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--python-environment", required=True)
    args = parser.parse_args()
    asyncio.run(run(args.output_directory, args.python_environment))


if __name__ == "__main__":
    main()
