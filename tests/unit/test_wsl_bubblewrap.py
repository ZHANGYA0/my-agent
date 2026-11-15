from pathlib import Path
from typing import Any

import pytest

from my_agent.sandbox.protocol import CommandRequest
from my_agent.sandbox.wsl_bubblewrap import WslBubblewrapSandbox


def test_wsl_bubblewrap_rejects_workspace_escape_and_bad_distro(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="distribution"):
        WslBubblewrapSandbox(tmp_path, distribution="Ubuntu; rm")
    with pytest.raises(ValueError, match="absolute Linux path"):
        WslBubblewrapSandbox(tmp_path, python_environment="../private")
    sandbox = WslBubblewrapSandbox(tmp_path)
    assert sandbox.workspace_path(tmp_path / "child") == "/workspace/child"
    with pytest.raises(PermissionError, match="escapes workspace"):
        sandbox.workspace_path(tmp_path.parent)


@pytest.mark.asyncio
async def test_wsl_bubblewrap_rejects_command_cwd_escape(tmp_path: Path) -> None:
    sandbox = WslBubblewrapSandbox(tmp_path)
    with pytest.raises(PermissionError, match="escapes workspace"):
        await sandbox.execute(CommandRequest(executable="python", cwd=tmp_path.parent))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "executable",
    [
        "python",
        "libreoffice",
        "/usr/bin/libreoffice",
        "soffice",
        "/usr/bin/soffice",
        "/usr/lib/libreoffice/program/soffice.bin",
        "libreoffice-untrusted-name",
    ],
)
async def test_office_runtime_mounts_remain_narrow_read_only_and_networkless(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    executable: str,
) -> None:
    import my_agent.sandbox.wsl_bubblewrap as module

    captured: list[str] = []

    async def mapped(self: Any) -> str:
        return "/mnt/d/workspace"

    async def capture(*args: str, **kwargs: Any) -> None:
        captured.extend(args)
        raise RuntimeError("captured without executing")

    monkeypatch.setattr(WslBubblewrapSandbox, "_wsl_path", mapped)
    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", capture)
    with pytest.raises(RuntimeError, match="captured without executing"):
        await WslBubblewrapSandbox(tmp_path).execute(
            CommandRequest(
                executable=executable,
                cwd=tmp_path,
            )
        )
    assert "--unshare-all" in captured
    assert "--clearenv" in captured
    assert "--share-net" not in captured
    assert "/etc" not in captured
    assert "--fsize=67108864" in captured
    if executable in {
        "libreoffice",
        "/usr/bin/libreoffice",
        "soffice",
        "/usr/bin/soffice",
        "/usr/lib/libreoffice/program/soffice.bin",
    }:
        assert "--as=1073741824" in captured
        position = captured.index("/etc/libreoffice")
        assert captured[position - 1] == "--ro-bind-try"
        assert captured[position + 1] == "/etc/libreoffice"
        assert captured[4:6] == ["/usr/bin/python3", "-c"]
        bootstrap = captured[6]
        assert "os.memfd_create" in bootstrap and "--ro-bind-data" in bootstrap
        assert "os.getuid()" in bootstrap and "HOME" in bootstrap
        assert "open('/etc/passwd'" not in bootstrap
    else:
        assert "--as=536870912" in captured
        assert "/etc/libreoffice" not in captured
        assert "--ro-bind-data" not in captured
