"""Self-contained Linux assigned-environment worker (stdlib only).

Shipped through the existing terminal port; never executed on the agent host.
The durable exit record is written by the supervising process after wait().
"""

import base64
import codecs
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def identity(pid: int) -> list[str] | None:
    try:
        # comm may contain spaces or parentheses; fields after its LAST ')' are stable.
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if stat[0] == "Z":
            return None
        return [Path("/proc/sys/kernel/random/boot_id").read_text().strip(), stat[19]]
    except (OSError, IndexError):
        return None


def save(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def snapshot(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    record = directory / "state.json"
    if not record.exists():
        return {
            "status": "unknown" if directory.exists() else "unavailable",
            "running": None,
            "exit_code": None,
            "new_output": "",
            "next_cursor": request.get("cursor"),
            "matched": False,
        }
    state = json.loads(record.read_text())
    path = directory / "output.log"
    with path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        log_id = f"{request['job_id']}:{stat.st_dev}:{stat.st_ino}"
        if state.get("log_identity") != [stat.st_dev, stat.st_ino]:
            return {
                "status": "unknown",
                "running": None,
                "exit_code": None,
                "new_output": "",
                "next_cursor": request.get("cursor"),
                "matched": False,
                "reason": "log_identity_changed",
            }
        cursor = request.get("cursor")
        fingerprint = ""
        offset = 0
        if cursor:
            prefix, position, fingerprint = cursor.rsplit(":", 2)
            offset = int(position)
            if prefix != log_id or offset > stat.st_size or offset < 0:
                return {
                    "status": "unknown",
                    "running": None,
                    "exit_code": None,
                    "new_output": "",
                    "next_cursor": cursor,
                    "matched": False,
                    "reason": "log_identity_changed_or_truncated",
                }
        # Bounded overlap supports patterns crossing polling/read boundaries.
        stream.seek(max(0, offset - 4096))
        prefix_bytes = stream.read(offset - stream.tell())
        if cursor and hashlib.sha256(prefix_bytes).hexdigest() != fingerprint:
            return {
                "status": "unknown",
                "running": None,
                "exit_code": None,
                "new_output": "",
                "next_cursor": cursor,
                "matched": False,
                "reason": "log_prefix_changed",
            }
        body = stream.read(1_000_000)
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        body_text = decoder.decode(
            body,
            final="exit_code" in state and stream.tell() >= os.fstat(stream.fileno()).st_size,
        )
        pending_bytes = len(decoder.getstate()[0])
        if pending_bytes:
            body = body[:-pending_bytes]
        end = offset + len(body)
        has_more = end < os.fstat(stream.fileno()).st_size
        next_fingerprint = hashlib.sha256((prefix_bytes + body)[-4096:]).hexdigest()
    pattern = request.get("until_pattern")
    matched = False
    match_span = None
    pattern_error = None
    if pattern and sys.platform == "linux":

        def expired(*_: object) -> None:
            raise TimeoutError("pattern computation limit")

        previous = signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, 0.05)
        try:
            text = (prefix_bytes + body).decode("utf-8", errors="replace")
            boundary = len(prefix_bytes.decode("utf-8", errors="replace"))
            match = next(
                (match for match in re.finditer(pattern, text) if match.end() > boundary), None
            )
            if match is not None:
                matched = True
                match_span = [match.start(), match.end()]
        except (TimeoutError, re.error) as error:
            pattern_error = type(error).__name__
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
    exited = "exit_code" in state
    observed_identity = identity(state["pid"])
    running = (
        False
        if exited
        else (
            True
            if observed_identity is not None and observed_identity == state["identity"]
            else None
        )
    )
    if pattern_error:
        status = "unknown"
    elif matched:
        status = "matched"
    elif exited and not has_more:
        status = "exited"
    elif running is True or has_more:
        status = "timeout"
    else:
        status = "unknown"
    return {
        "status": status,
        "running": running,
        "exit_code": state.get("exit_code"),
        "new_output": body_text,
        "next_cursor": f"{log_id}:{end}:{next_fingerprint}",
        "matched": matched,
        "match_span": match_span,
        "match_position_unit": "decoded_characters_in_window",
        "match_window_byte_offset": max(0, offset - 4096),
        "has_more": has_more,
        "process_identity": state["identity"],
        "pid": state["pid"],
        "started_at": state["started_at"],
        **({"pattern_error": pattern_error} if pattern_error else {}),
    }


def main(request: dict[str, Any]) -> dict[str, Any] | None:
    if sys.platform != "linux":
        return {
            "status": "unavailable",
            "running": None,
            "exit_code": None,
            "new_output": "",
            "next_cursor": None,
            "matched": False,
        }
    if not re.fullmatch(r"[a-f0-9]{64}", request["scope"]):
        raise ValueError("Invalid scope")
    if not re.fullmatch(r"[a-f0-9]{32}", request["job_id"]):
        raise ValueError("Invalid job identity")
    directory = Path("/tmp/my-agent-managed") / request["scope"] / request["job_id"]
    operation = request["operation"]
    if operation == "worker":
        log = directory / "output.log"
        with log.open("ab", buffering=0) as output:
            stat = os.fstat(output.fileno())
            state: dict[str, Any] = {
                "pid": os.getpid(),
                "identity": identity(os.getpid()),
                "started_at": time.time(),
                "job_id": request["job_id"],
                "log_identity": [stat.st_dev, stat.st_ino],
            }
            save(directory / "state.json", state)
            try:
                process = subprocess.Popen(
                    ["bash", "-lc", request["command"]],
                    cwd=request.get("cwd"),
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=output,
                )
                state["exit_code"] = process.wait()
            except Exception as error:
                output.write((type(error).__name__ + ": " + str(error)).encode())
                state["exit_code"] = 127
            save(directory / "state.json", state)
        return None
    if operation == "start":
        directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass  # A reserved identity is never launched twice, even after a crash.
        else:
            worker_request = {**request, "operation": "worker"}
            encoded = base64.b64encode(json.dumps(worker_request).encode()).decode()
            subprocess.Popen(
                [sys.executable, "-c", request["worker_source"], encoded],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        for _ in range(100):
            if (directory / "state.json").exists():
                break
            time.sleep(0.01)
    return {"job_id": request["job_id"], **snapshot(request, directory)}


if __name__ == "__main__":
    try:
        value = main(json.loads(base64.b64decode(sys.argv[1])))
    except Exception as error:
        value = {
            "status": "unknown",
            "running": None,
            "exit_code": None,
            "new_output": "",
            "next_cursor": None,
            "matched": False,
            "reason": type(error).__name__,
        }
    if value is not None:
        print(json.dumps(value))
