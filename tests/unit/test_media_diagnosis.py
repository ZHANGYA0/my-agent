import json
from pathlib import Path

import pytest

from my_agent.sandbox.local import LocalProcessSandbox
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.adapters.chromium_interaction import _NODE_SCRIPT
from scripts.diagnose_media_seek import InstrumentedSandbox


@pytest.mark.asyncio
async def test_media_diagnostic_instruments_without_relaxing_frame_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[str] = []

    async def execute(_self: object, request: CommandRequest) -> CommandResult:
        captured.append(request.stdin or "")
        return CommandResult(exit_code=1, stdout=json.dumps({
            "error_code": "MEDIA_POSITION_MISMATCH",
            "media_state": {"actual_seconds": 1, "paused": 0},
            "diagnostic_network": [{"host": "example.com", "status": 200}],
        }), stderr="")

    monkeypatch.setattr(LocalProcessSandbox, "execute", execute)
    script = _NODE_SCRIPT + "media_state:error.mediaState}"
    sandbox = InstrumentedSandbox(tmp_path, 30000)
    result = await sandbox.execute(CommandRequest(
        executable="node", cwd=tmp_path, stdin=script,
    ))
    assert "Network.enable" in captured[0]
    assert "30000,'MEDIA_SEEK_TIMEOUT'" in captured[0]
    assert "!state.paused" in captured[0]
    assert ("observation.frame_time_seconds<=state.time && "
            "state.time<observation.frame_end_seconds") in captured[0]
    assert "state.frameTime!==observation.frame_time_seconds" in captured[0]
    assert "observation.requested_seconds<observation.frame_end_seconds" in captured[0]
    assert sandbox.network == [{"host": "example.com", "status": 200}]
    assert sandbox.media_state == {"actual_seconds": 1, "paused": 0}
    assert "diagnostic_network" not in json.loads(result.stdout)


@pytest.mark.asyncio
async def test_media_diagnostic_refuses_changed_production_anchors(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="anchor changed"):
        await InstrumentedSandbox(tmp_path, 15000).execute(CommandRequest(
            executable="node", cwd=tmp_path, stdin="unrecognized script",
        ))
