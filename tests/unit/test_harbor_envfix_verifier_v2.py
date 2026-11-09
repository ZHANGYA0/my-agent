import asyncio
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from pydantic import BaseModel


class HarborExecResult(BaseModel):
    stdout: str | None = None
    stderr: str | None = None
    return_code: int


@pytest.fixture
def setup_verifier(tmp_path, monkeypatch):
    class OfficialVerifier:
        def __init__(self, *, environment, script, **kwargs):
            self.environment = environment
            self.script = script
            self.step_name = None
            self._skip_tests_upload = False
            self.task = SimpleNamespace(
                config=SimpleNamespace(verifier=SimpleNamespace(timeout_sec=90))
            )
            self.trial_paths = SimpleNamespace(verifier_dir=tmp_path)

        def _resolve_tests(self):
            return [], self.script.parent, self.script

        async def verify(self):
            self.environment.calls.append("original-official-verify")
            return SimpleNamespace(rewards={"reward": 1})

    for name in ["harbor", "harbor.verifier", "harbor.verifier.verifier"]:
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    sys.modules["harbor.verifier.verifier"].Verifier = OfficialVerifier
    path = Path(__file__).resolve().parents[2] / "integrations/harbor_envfix_verifier_v2.py"
    spec = importlib.util.spec_from_file_location("tested_envfix_adapter", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Environment:
        capabilities = SimpleNamespace(mounted=True)

        def __init__(self):
            self.calls = []
            self.failure = None
            self.missing_python = False
            self.limits = []

        async def upload_file(self, **kwargs):
            self.calls.append(("upload", kwargs))

        async def exec(self, *, command, env, user, timeout_sec):
            self.calls.append(command)
            self.limits.append(timeout_sec)
            assert env == {"TB_VERIFIER_ISOLATED": "1"} and user == "root"
            if self.failure and self.failure in command:
                return HarborExecResult(return_code=5, stdout="", stderr="fixture failure")
            probe = command.startswith("for candidate")
            return HarborExecResult(
                return_code=1 if probe and self.missing_python else 0,
                stdout="/usr/bin/python3\n" if probe else "",
                stderr="",
            )

    env = Environment()
    script = tmp_path / "test.sh"
    script.write_text("original tests\n")
    bootstrap = tmp_path / "bootstrap.py"
    bootstrap.write_text("original dependency preparer\n")
    obj = module.EnvironmentPreparedVerifier(
        environment=env,
        script=script,
        bootstrap_path=str(bootstrap),
        bootstrap_sha256=hashlib.sha256(bootstrap.read_bytes()).hexdigest(),
    )
    return module, obj, env


def test_preparation_only_precedes_unchanged_official_verifier(setup_verifier):
    _, obj, env = setup_verifier
    result = asyncio.run(obj.verify())
    assert result.rewards == {"reward": 1}
    assert env.calls[-1] == "original-official-verify"
    data = json.loads((obj.trial_paths.verifier_dir / "envfix-control/manifest.json").read_text())
    assert data["model_calls"] == 0 and data["status"] == "finished"
    assert data["official_script_sha256_before"] == data["official_script_sha256_after"]


def test_missing_python_runtime_is_generic_and_after_verifier_entry(setup_verifier):
    _, obj, env = setup_verifier
    env.missing_python = True
    asyncio.run(obj.verify())
    commands = "\n".join(c for c in env.calls if isinstance(c, str))
    assert "install -y python3 python3-venv" in commands
    assert "Verify-Peer=true" in commands
    assert "original-official-verify" == env.calls[-1]


def test_failed_preparation_never_runs_official_tests(setup_verifier):
    _, obj, env = setup_verifier
    env.failure = "test -f /.dockerenv"
    with pytest.raises(RuntimeError):
        asyncio.run(obj.verify())
    assert "original-official-verify" not in env.calls


def test_modified_helper_blocks_before_any_environment_write(setup_verifier):
    _, obj, env = setup_verifier
    obj.bootstrap_path.write_text("modified")
    with pytest.raises(ValueError):
        asyncio.run(obj.verify())
    assert env.calls == []


def test_requires_explicit_supported_environment(setup_verifier):
    _, obj, env = setup_verifier
    env.capabilities = SimpleNamespace(mounted=False)
    with pytest.raises(ValueError):
        asyncio.run(obj.verify())
    assert env.calls == []


def test_official_timeout_not_increased_and_remaining_time_decreases(setup_verifier, monkeypatch):
    module, obj, env = setup_verifier
    ticks = iter(range(100))
    monkeypatch.setattr(module.time, "monotonic", lambda: next(ticks))
    asyncio.run(obj.verify())
    assert env.limits == sorted(env.limits, reverse=True)
    assert max(env.limits) < 90


def test_cancelled_preparation_propagates_to_original_outer_timeout(setup_verifier):
    _, obj, env = setup_verifier

    async def cancelled(**kwargs):
        raise asyncio.CancelledError()

    env.exec = cancelled
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(obj.verify())
    data = json.loads((obj.trial_paths.verifier_dir / "envfix-control/manifest.json").read_text())
    assert data["error_type"] == "CancelledError"


def test_parent_timeout_encloses_preparation_without_extra_allowance(setup_verifier):
    _, obj, env = setup_verifier

    async def blocked(**kwargs):
        await asyncio.sleep(60)

    env.exec = blocked

    async def call_under_parent_deadline():
        await asyncio.wait_for(obj.verify(), timeout=0.01)

    with pytest.raises(TimeoutError):
        asyncio.run(call_under_parent_deadline())
    assert "original-official-verify" not in env.calls
    data = json.loads((obj.trial_paths.verifier_dir / "envfix-control/manifest.json").read_text())
    assert data["error_type"] == "CancelledError"


def test_existing_bootstrap_tools_are_preserved_before_bootstrap(setup_verifier):
    _, obj, env = setup_verifier
    asyncio.run(obj.verify())
    commands = [c for c in env.calls if isinstance(c, str)]
    backup = next(i for i, c in enumerate(commands) if "envfix-prior-bootstrap" in c)
    prepare = next(i for i, c in enumerate(commands) if "--test-script" in c)
    assert backup < prepare
    assert "for name in uv uvx env" in commands[backup]
    assert 'mv -- "$path" "$backup/$name"' in commands[backup]
    assert "rm " not in commands[backup]


def test_failed_tool_preservation_stops_before_bootstrap_or_tests(setup_verifier):
    _, obj, env = setup_verifier
    env.failure = "backup=/logs/verifier/envfix-prior-bootstrap"
    with pytest.raises(RuntimeError):
        asyncio.run(obj.verify())
    assert not any("--test-script" in c for c in env.calls if isinstance(c, str))
    assert "original-official-verify" not in env.calls
