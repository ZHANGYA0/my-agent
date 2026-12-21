import asyncio
import base64
import json
import re
import shlex
import shutil
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from my_agent.tools import managed_jobs_worker as worker
from my_agent.tools.managed_terminal import ManagedTerminalJobs, TerminalWaitTool
from my_agent.tools.protocol import ToolExecutionContext


async def linux_terminal(request):
    argv = shlex.split(request["command"])
    # Avoid platform-specific quoting of multiline source through wsl.exe.
    source = base64.b64encode(argv[2].encode()).decode()
    loader = f"exec(__import__('base64').b64decode('{source}'))"
    command = ["python3", "-c", loader, *argv[3:]]
    if sys.platform == "win32":
        command = ["wsl", "-d", "Ubuntu", "--exec", *command]
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    return {"stdout": stdout.decode(), "stderr": stderr.decode(), "exit_code": process.returncode}


linux_available = sys.platform == "linux" or bool(shutil.which("wsl"))


@pytest.mark.asyncio
@pytest.mark.skipif(not linux_available, reason="Needs Linux assigned environment")
async def test_real_managed_process_exit_logs_replay_identity_and_scope(tmp_path):
    jobs = ManagedTerminalJobs(linux_terminal)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path, idempotency_key=str(uuid4()))
    first = await jobs.start({"command": "printf first; sleep 0.8; printf last; exit 7"}, context)
    assert len(first["job_id"]) == 32
    repeated_start = await jobs.start({"command": "echo must-not-execute"}, context)
    assert first["job_id"] == repeated_start["job_id"]
    assert first["pid"] == repeated_start["pid"]
    result = await jobs.wait(
        {"job_id": first["job_id"], "max_wait_seconds": 5, "cursor": first["next_cursor"]}, context
    )
    assert result["status"] == "exited"
    assert result["exit_code"] == 7 and result["running"] is False
    assert first["new_output"] + result["new_output"] == "firstlast"
    replay = await jobs.wait({"job_id": first["job_id"], "max_wait_seconds": 1}, context)
    assert replay["new_output"] == "firstlast" and replay["exit_code"] == 7
    other_run = context.model_copy(update={"run_id": uuid4()})
    unavailable = await jobs.wait({"job_id": first["job_id"], "max_wait_seconds": 1}, other_run)
    assert unavailable["status"] == "unavailable" and unavailable["running"] is None
    changed = await jobs.wait(
        {
            "job_id": first["job_id"],
            "max_wait_seconds": 1,
            "cursor": first["next_cursor"].replace(first["job_id"], "0" * 32),
        },
        context,
    )
    assert changed["status"] == "unknown" and changed["exit_code"] is None


@pytest.mark.asyncio
@pytest.mark.skipif(not linux_available, reason="Needs Linux assigned environment")
async def test_real_timeout_pattern_across_observations_cancel_and_recover(tmp_path):
    jobs = ManagedTerminalJobs(linux_terminal)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path, idempotency_key=str(uuid4()))
    first = await jobs.start(
        {"command": "printf BE; sleep 2; printf GIN; sleep 1; printf END"}, context
    )
    timed = await jobs.wait(
        {"job_id": first["job_id"], "max_wait_seconds": 0.5, "cursor": first["next_cursor"]},
        context,
    )
    assert timed["status"] == "timeout" and timed["running"] in (True, None)
    assert timed["exit_code"] is None
    # A pattern may begin before the supplied cursor. Worker retains bounded overlap.
    matched = await jobs.wait(
        {
            "job_id": first["job_id"],
            "max_wait_seconds": 5,
            "cursor": timed["next_cursor"],
            "until_pattern": "BEGIN",
        },
        context,
    )
    assert matched["status"] == "matched" and matched["matched"]
    wait = asyncio.create_task(
        jobs.wait(
            {"job_id": first["job_id"], "max_wait_seconds": 5, "cursor": matched["next_cursor"]},
            context,
        )
    )
    await asyncio.sleep(0.02)
    wait.cancel()
    with pytest.raises(asyncio.CancelledError):
        await wait
    # Cancelled observation leaves the actual job running; a fresh adapter can recover.
    recovered = ManagedTerminalJobs(linux_terminal)
    final = await recovered.wait({"job_id": first["job_id"], "max_wait_seconds": 5}, context)
    assert final["status"] == "exited" and final["exit_code"] == 0
    assert final["new_output"] == "BEGINEND"


@pytest.mark.asyncio
async def test_restored_deadline_and_unconfirmed_timeout_do_not_claim_running(tmp_path):
    calls = []

    async def timeout(request):
        calls.append(request)
        return {"timed_out": True, "exit_code": None}

    jobs = ManagedTerminalJobs(timeout)
    context = ToolExecutionContext(
        run_id=uuid4(),
        workspace=tmp_path,
        wait_deadline_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    result = await jobs.wait({"job_id": "a" * 32, "max_wait_seconds": 590}, context)
    assert len(calls) == 1
    assert result["status"] == "unknown" and result["running"] is None
    assert result["exit_code"] is None
    assert result["waited_seconds"] < 1


def test_pattern_validation_and_expected_wait_contract():
    tool = TerminalWaitTool(ManagedTerminalJobs(linux_terminal))
    assert tool.spec.repetition_observation == "expected_wait"
    assert not tool.spec.has_side_effects
    with pytest.raises(ValueError):
        tool.validate_arguments({"until_exit": False})
    with pytest.raises(re.error):
        tool.validate_arguments({"until_pattern": "["})


def test_log_rotation_truncation_regrowth_and_pid_reuse_are_unknown(tmp_path, monkeypatch):
    log = tmp_path / "output.log"
    log.write_bytes(b"original")
    stat = log.stat()
    state = {
        "pid": 123,
        "identity": ["boot", "start"],
        "started_at": 1,
        "log_identity": [stat.st_dev, stat.st_ino],
    }
    (tmp_path / "state.json").write_text(json.dumps(state))
    monkeypatch.setattr(worker, "identity", lambda pid: ["boot", "different-start"])
    request = {"job_id": "a" * 32}
    original = worker.snapshot(request, tmp_path)
    assert original["status"] == "unknown" and original["running"] is None
    assert original["exit_code"] is None and original["new_output"] == "original"
    state["identity"] = None
    (tmp_path / "state.json").write_text(json.dumps(state))
    monkeypatch.setattr(worker, "identity", lambda pid: None)
    unobservable = worker.snapshot(request, tmp_path)
    assert unobservable["status"] == "unknown" and unobservable["running"] is None
    request["cursor"] = original["next_cursor"]
    log.write_bytes(b"x")
    assert worker.snapshot(request, tmp_path)["reason"] == "log_identity_changed_or_truncated"
    log.write_bytes(b"replacement-longer-than-original")
    assert worker.snapshot(request, tmp_path)["reason"] == "log_prefix_changed"
    replacement = tmp_path / "replacement.log"
    replacement.write_bytes(b"rotated")
    replacement.replace(log)
    assert worker.snapshot(request, tmp_path)["reason"] == "log_identity_changed"


def test_utf8_read_boundaries_and_final_exit_keep_all_text(tmp_path, monkeypatch):
    log = tmp_path / "output.log"
    text = "a" * 999_999 + "中文最终日志"
    log.write_bytes(text.encode())
    stat = log.stat()
    state = {
        "pid": 123,
        "identity": ["boot", "start"],
        "started_at": 1,
        "log_identity": [stat.st_dev, stat.st_ino],
        "exit_code": 0,
    }
    (tmp_path / "state.json").write_text(json.dumps(state))
    # An exit record is reliable even when the supervising PID has disappeared.
    monkeypatch.setattr(worker, "identity", lambda pid: None)
    first = worker.snapshot({"job_id": "a" * 32}, tmp_path)
    second = worker.snapshot({"job_id": "a" * 32, "cursor": first["next_cursor"]}, tmp_path)
    assert first["new_output"] + second["new_output"] == text
    assert second["status"] == "exited" and second["exit_code"] == 0
    assert second["running"] is False


@pytest.mark.asyncio
async def test_transport_stall_respects_observation_deadline(tmp_path):
    async def stalled(request):
        await asyncio.sleep(10)
        raise AssertionError("Should be cancelled by the observation deadline")

    jobs = ManagedTerminalJobs(stalled)
    context = ToolExecutionContext(run_id=uuid4(), workspace=tmp_path)
    result = await asyncio.wait_for(
        jobs.wait({"job_id": "b" * 32, "max_wait_seconds": 0.02}, context), timeout=1
    )
    assert result["status"] == "timeout" and result["running"] is None
    assert result["exit_code"] is None
