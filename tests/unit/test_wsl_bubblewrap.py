import asyncio
from pathlib import Path
from types import SimpleNamespace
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
        "python3",
        "sh",
        "/bin/bash",
        "libreoffice",
        "/usr/bin/libreoffice",
        "soffice",
        "/usr/bin/soffice",
        "/usr/lib/libreoffice/program/soffice.bin",
        "libreoffice-untrusted-name",
    ],
)
async def test_runtime_is_consistent_for_direct_and_wrapper_entry_points(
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
    assert "--as=1073741824" in captured
    for path in ("/etc/libreoffice", "/etc/fonts", "/var/lib/libreoffice", "/var/cache/fontconfig"):
        position = captured.index(path)
        assert captured[position - 1] == "--ro-bind-try"
        assert captured[position + 1] == path
    assert captured[4:6] == ["/usr/bin/python3", "-c"]
    assert captured[captured.index("HOME") - 1 : captured.index("HOME") + 2] == [
        "--setenv",
        "HOME",
        "/tmp",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("workspace_access", ["read", "write"])
async def test_python_runtime_and_requested_environment_are_inherited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    workspace_access: str,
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
        await WslBubblewrapSandbox(tmp_path, python_environment="/opt/approved-python").execute(
            CommandRequest.model_validate(
                {
                    "executable": "python3",
                    "arguments": ["child.py"],
                    "cwd": tmp_path,
                    "workspace_access": workspace_access,
                    "environment": {"HOME": "/workspace/custom-home"},
                }
            ),
        )
    mount = captured.index("/mnt/d/workspace")
    assert captured[mount - 1] == ("--ro-bind" if workspace_access == "read" else "--bind")
    env = captured.index("/opt/approved-python")
    assert captured[env - 1 : env + 2] == [
        "--ro-bind",
        "/opt/approved-python",
        "/opt/my-agent-python",
    ]
    assert captured[captured.index("PATH") + 1] == "/opt/my-agent-python/bin:/usr/bin:/bin"
    assert captured[-2:] == ["/opt/my-agent-python/bin/python", "child.py"]
    homes = [captured[i + 1] for i, value in enumerate(captured) if value == "HOME"]
    assert homes == ["/tmp", "/workspace/custom-home"]


def test_runtime_identity_is_synthetic_resolvable_and_preserves_command() -> None:
    import builtins

    from my_agent.sandbox.wsl_bubblewrap import _RUNTIME_IDENTITY_LAUNCHER

    command = [
        "prlimit",
        "--as=1073741824",
        "--",
        "bwrap",
        "--unshare-all",
        "--",
        "python3",
        "-c",
        "print('child')",
    ]
    content: dict[int, bytes] = {}
    executed: list[tuple[str, list[str]]] = []
    next_fd = 10

    def memfd(name: str, flags: int) -> int:
        nonlocal next_fd
        next_fd += 1
        content[next_fd] = b""
        return next_fd

    fake_os = SimpleNamespace(
        getuid=lambda: 1234,
        getgid=lambda: 5678,
        memfd_create=memfd,
        SEEK_SET=0,
        write=lambda fd, value: content.__setitem__(fd, value),
        lseek=lambda *args: None,
        set_inheritable=lambda *args: None,
        execvp=lambda executable, args: executed.append((executable, args)),
    )
    fake_sys = SimpleNamespace(argv=["launcher", *command])
    imports = {"os": fake_os, "sys": fake_sys}
    namespace = {
        "__builtins__": {**vars(builtins), "__import__": lambda name, *args: imports[name]},
    }
    exec(compile(_RUNTIME_IDENTITY_LAUNCHER, "<runtime-identity>", "exec"), namespace)
    assert len(content) == 4
    assert len(executed) == 1
    executable, args = executed[0]
    assert executable == "prlimit"
    delimiter = args.index("--", args.index("bwrap"))
    bindings = args[args.index("bwrap") + 2 : delimiter]
    bound = {bindings[i + 2]: content[int(bindings[i + 1])] for i in range(0, len(bindings), 3)}
    assert bound["/etc/passwd"].decode().splitlines() == [
        "root:x:0:0:root:/tmp:/bin/sh",
        "sandbox:x:1234:5678:Sandbox:/tmp:/bin/sh",
    ]
    assert bound["/etc/group"].decode().splitlines() == ["root:x:0:", "sandbox:x:5678:"]
    assert bound["/etc/nsswitch.conf"] == b"passwd: files\ngroup: files\nhosts: files\n"
    assert bound["/etc/hosts"] == b"127.0.0.1 localhost\n::1 localhost\n"
    assert args[delimiter + 1 :] == command[command.index("bwrap") + 3 :]


@pytest.mark.asyncio
async def test_bad_environment_is_rejected_before_launch(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="environment variable"):
        await WslBubblewrapSandbox(tmp_path).execute(
            CommandRequest(
                executable="python3",
                cwd=tmp_path,
                environment={"BAD-NAME": "value"},
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_runtime_wrapper_preserves_timeout_and_cancellation_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cancel: bool,
) -> None:
    import my_agent.sandbox.wsl_bubblewrap as module

    started = asyncio.Event()
    released = asyncio.Event()
    terminated: list[bool] = []

    class Process:
        returncode: int | None = None

        async def communicate(self, stdin: bytes | None = None) -> tuple[bytes, bytes]:
            started.set()
            await released.wait()
            return b"partial output", b"partial error"

    process = Process()

    async def mapped(self: Any) -> str:
        return "/mnt/d/workspace"

    async def create(*args: str, **kwargs: Any) -> Process:
        return process

    async def terminate(current: Any) -> None:
        assert current is process
        terminated.append(True)
        process.returncode = -9
        released.set()

    monkeypatch.setattr(WslBubblewrapSandbox, "_wsl_path", mapped)
    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", create)
    sandbox = WslBubblewrapSandbox(tmp_path)
    monkeypatch.setattr(sandbox, "_terminate_process_tree", terminate)
    task = asyncio.create_task(
        sandbox.execute(
            CommandRequest(
                executable="python3",
                cwd=tmp_path,
                timeout_seconds=30 if cancel else 0.01,
            )
        )
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        result = await task
        assert result.timed_out and result.exit_code == -9
        assert result.stdout == "partial output" and result.stderr == "partial error"
    assert terminated == [True]
