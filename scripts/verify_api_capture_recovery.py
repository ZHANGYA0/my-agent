"""Kill an owned synthetic worker after a committed chunk and verify recovery."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from my_agent.observability.api_capture import ApiCaptureStore


def verify(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=False)
    archive = output.resolve() / "archive"
    payload = b'data: {"delta":"received before abrupt worker termination"}\n\n'
    source = f"""
import json,os,time
from pathlib import Path
from my_agent.observability.api_capture import ApiCaptureStore
s=ApiCaptureStore(Path({str(archive)!r}))
w=s.begin(method='POST',url='https://synthetic.test/responses',headers={{}},body=b'request',provider='crash-test')
w.received({payload!r})
print(json.dumps({{'pid':os.getpid(),'id':w.metadata['id']}}),flush=True)
time.sleep(300)
"""
    worker = subprocess.Popen(
        [sys.executable, "-c", source], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    assert worker.stdout is not None
    ready = json.loads(worker.stdout.readline())
    # On Windows a venv launcher can be a different PID. The owned worker
    # reports its actual PID; never terminate unrelated Python processes.
    os.kill(int(ready["pid"]), signal.SIGTERM)
    worker.wait(timeout=10)
    reopened = ApiCaptureStore(archive)
    row = reopened.get(ready["id"])
    body = reopened.read(row["id"], "response")
    result = {
        "worker_exit_code": worker.returncode,
        "actual_worker_pid": ready["pid"],
        "exchange_id": row["id"],
        "state_after_kill": row["state"],
        "response_complete": row["response_complete"],
        "committed_body_survived": body["content"].encode() == payload,
        "no_fabricated_completion": row["ended_at"] is None,
    }
    reopened.close()
    (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))
    assert result["committed_body_survived"] and result["no_fabricated_completion"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    verify(parser.parse_args().output)
