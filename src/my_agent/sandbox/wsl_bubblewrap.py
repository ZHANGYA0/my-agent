"""Opt-in, networkless Bubblewrap sandbox in a WSL distribution.

Only the selected workspace is mounted from Windows. This is a Linux sandbox,
not an alternative spelling for the unrestricted local process backend.
"""

from __future__ import annotations

import asyncio
import math
import os
import subprocess
from pathlib import Path, PurePosixPath

from my_agent.sandbox.capture import capture_process_output
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from my_agent.tools.results import LocalToolResultStore

_OFFICE_EXECUTABLES = frozenset(
    {
        "libreoffice",
        "/usr/bin/libreoffice",
        "soffice",
        "/usr/bin/soffice",
        "/usr/lib/libreoffice/program/soffice.bin",
    }
)

# Desktop libraries need a resolvable uid and writable home even when headless.
# Supply synthetic identity files from anonymous, read-only FDs; never expose the
# host passwd/group files, home directory, or a whole host /etc mount.
_OFFICE_IDENTITY_LAUNCHER = """
import os, sys
command = sys.argv[1:]
uid, gid = os.getuid(), os.getgid()
files = {
    'passwd': f'root:x:0:0:root:/tmp:/bin/sh\\nsandbox:x:{uid}:{gid}:Sandbox:/tmp:/bin/sh\\n',
    'group': f'root:x:0:\\nsandbox:x:{gid}:\\n',
    'nsswitch.conf': 'passwd: files\\ngroup: files\\nhosts: files\\n',
    'hosts': '127.0.0.1 localhost\\n::1 localhost\\n',
}
extra = ['--setenv', 'HOME', '/tmp']
for name, content in files.items():
    fd = os.memfd_create('sandbox-' + name, 0)
    os.write(fd, content.encode())
    os.lseek(fd, 0, os.SEEK_SET)
    os.set_inheritable(fd, True)
    extra.extend(['--ro-bind-data', str(fd), '/etc/' + name])
index = command.index('--', command.index('bwrap'))
command[index:index] = extra
os.execvp(command[0], command)
"""


class WslBubblewrapSandbox:
    def __init__(
        self,
        workspace: Path,
        *,
        distribution: str = "Ubuntu",
        python_environment: str | None = None,
        result_store: LocalToolResultStore | None = None,
    ) -> None:
        if not distribution or not all(
            character.isalnum() or character in "-_." for character in distribution
        ):
            raise ValueError("Invalid WSL distribution name.")
        self._workspace = workspace.resolve()
        self._distribution = distribution
        if python_environment is not None:
            path = PurePosixPath(python_environment)
            if not path.is_absolute() or ".." in path.parts:
                raise ValueError("WSL Python environment must be an absolute Linux path.")
        self._python_environment = python_environment
        self._result_store = result_store

    def workspace_path(self, path: Path) -> str:
        resolved = path.resolve()
        if not resolved.is_relative_to(self._workspace):
            raise PermissionError(f"Path escapes workspace: {resolved}")
        return PurePosixPath("/workspace", *resolved.relative_to(self._workspace).parts).as_posix()

    async def _wsl_path(self) -> str:
        process = await asyncio.create_subprocess_exec(
            "wsl.exe",
            "-d",
            self._distribution,
            "--exec",
            "wslpath",
            "-a",
            "-u",
            str(self._workspace),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        stdout, stderr = await process.communicate()
        converted = stdout.decode(errors="replace").strip()
        if process.returncode != 0 or not converted.startswith("/mnt/"):
            details = stderr.decode(errors="replace")[:500]
            raise RuntimeError(f"Unable to map workspace into WSL: {details}")
        return converted

    async def execute(self, request: CommandRequest) -> CommandResult:
        cwd = request.cwd.resolve()
        if not cwd.is_relative_to(self._workspace):
            raise PermissionError(f"Command cwd escapes workspace: {cwd}")
        for name in request.environment:
            if not name.isidentifier() or not name.isascii():
                raise ValueError(f"Invalid environment variable name: {name}")
        wsl_workspace = await self._wsl_path()
        mount_flag = "--ro-bind" if request.workspace_access == "read" else "--bind"
        is_office = request.executable in _OFFICE_EXECUTABLES
        # CJK font loading in Impress needs more virtual address space than the
        # ordinary command budget. Keep this bounded and specific to the renderer.
        address_space = 1073741824 if is_office else 536870912
        command = [
            "wsl.exe",
            "-d",
            self._distribution,
            "--exec",
            "prlimit",
            f"--cpu={math.ceil(request.timeout_seconds) + 5}",
            f"--as={address_space}",
            "--fsize=67108864",
            "--",
            "bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--clearenv",
            "--setenv",
            "PATH",
            "/usr/bin:/bin",
            "--ro-bind",
            "/usr",
            "/usr",
            "--ro-bind",
            "/bin",
            "/bin",
            "--ro-bind",
            "/lib",
            "/lib",
            "--ro-bind",
            "/lib64",
            "/lib64",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            mount_flag,
            wsl_workspace,
            "/workspace",
            "--chdir",
            self.workspace_path(cwd),
        ]
        if self._python_environment is not None:
            command.extend(
                [
                    "--ro-bind",
                    self._python_environment,
                    "/opt/my-agent-python",
                ]
            )
        if is_office:
            # Ubuntu's LibreOffice registry/font resources link outside /usr.
            # Bind only these non-secret runtime resources, read-only; never /etc
            # as a whole, the host home, or a shared network namespace.
            for runtime_path in (
                "/etc/libreoffice",
                "/etc/fonts",
                "/var/lib/libreoffice",
                "/var/cache/fontconfig",
            ):
                command.extend(["--ro-bind-try", runtime_path, runtime_path])
        for name, value in request.environment.items():
            command.extend(["--setenv", name, value])
        executable = request.executable
        if executable.casefold() in {"python", "python.exe", "py", "python3"}:
            executable = (
                "/opt/my-agent-python/bin/python"
                if self._python_environment is not None
                else "/usr/bin/python3"
            )
        command.extend(["--", executable, *request.arguments])
        if is_office:
            # Bootstrap creates only anonymous identity data. The application
            # still executes under the original prlimit and Bubblewrap options.
            command = [
                *command[:4],
                "/usr/bin/python3",
                "-c",
                _OFFICE_IDENTITY_LAUNCHER,
                *command[4:],
            ]
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE if request.stdin is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            if os.name == "nt"
            else 0,
        )
        stdout_writer = (
            self._result_store.open_capture(request.capture_run_id, "stdout.txt")
            if self._result_store is not None and request.capture_run_id is not None
            else None
        )
        stderr_writer = (
            self._result_store.open_capture(request.capture_run_id, "stderr.txt")
            if self._result_store is not None and request.capture_run_id is not None
            else None
        )
        try:
            stdout, stderr, timed_out = await capture_process_output(
                process,
                stdin=request.stdin.encode("utf-8") if request.stdin is not None else None,
                timeout_seconds=request.timeout_seconds,
                terminate=lambda: self._terminate_process_tree(process),
                stdout_sink=stdout_writer,
                stderr_sink=stderr_writer,
            )
        except BaseException:
            if stdout_writer is not None:
                stdout_writer.abort()
            if stderr_writer is not None:
                stderr_writer.abort()
            raise
        saved_stdout = stdout_writer.finish() if stdout_writer is not None else None
        saved_stderr = stderr_writer.finish() if stderr_writer is not None else None
        return CommandResult(
            exit_code=process.returncode if process.returncode is not None else -1,
            stdout=stdout.decode(errors="replace"),
            stderr=stderr.decode(errors="replace"),
            timed_out=timed_out,
            truncated=False,
            stdout_ref=saved_stdout.ref if saved_stdout is not None else None,
            stderr_ref=saved_stderr.ref if saved_stderr is not None else None,
            stdout_total_bytes=stdout_writer.total_bytes if stdout_writer is not None else None,
            stderr_total_bytes=stderr_writer.total_bytes if stderr_writer is not None else None,
            capture_error=(
                stdout_writer.error or stderr_writer.error
                if stdout_writer is not None and stderr_writer is not None
                else None
            ),
            recoverable=(
                stdout_writer.error is None and stderr_writer.error is None
                if stdout_writer is not None and stderr_writer is not None
                else True
            ),
        )

    @staticmethod
    async def _terminate_process_tree(process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            if os.name == "nt":
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                await killer.wait()
            else:
                process.kill()
