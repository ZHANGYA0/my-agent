from types import SimpleNamespace

import pytest

from scripts.reverify_terminal_bench_runtime import prepare_runtime


def fake_run(probe_code=0, probe_stdout="/usr/bin/python3\n", failure=None):
    calls = []

    def run(name, argv, *, timeout):
        calls.append((name, argv, timeout))
        code = probe_code if name == "runtime-python-probe" else 0
        if failure == name:
            code = 1
        return {
            "exit_code": code,
            "timed_out": False,
            "stdout": probe_stdout if name == "runtime-python-probe" else "",
        }

    return SimpleNamespace(run=run, calls=calls)


def test_existing_python_uses_isolated_venv_without_apt():
    fake = fake_run()
    assert prepare_runtime(fake.run, "docker", "tb-verifier-envfix-test-1", 100) > 0
    assert not any("apt" in name for name, _, _ in fake.calls)
    assert "/tmp/tb-verifier-bootstrap-runtime" in fake.calls[-2][1][-1]


def test_absent_python_installs_only_generic_runtime_dependencies():
    fake = fake_run(probe_code=1, probe_stdout="")
    prepare_runtime(fake.run, "docker", "tb-verifier-envfix-test-1", 100)
    commands = "\n".join(row[1][-1] for row in fake.calls)
    assert "python3 python3-venv" in commands
    assert "Verify-Peer=true" in commands and "Verify-Host=true" in commands
    assert "trusted=yes" not in commands
    assert "--break-system-packages" not in commands


def test_only_owned_isolated_verifier_containers():
    fake = fake_run()
    with pytest.raises(ValueError):
        prepare_runtime(fake.run, "docker", "original-agent-container", 100)
    assert fake.calls == []


def test_isolation_guard_failure_stops_before_modifications():
    fake = fake_run(failure="runtime-isolation-guard")
    with pytest.raises(RuntimeError):
        prepare_runtime(fake.run, "docker", "tb-verifier-envfix-test-1", 100)
    assert len(fake.calls) == 1


def test_python_path_cannot_inject_shell():
    fake = fake_run(probe_stdout="/usr/bin/python3; unexpected\n")
    with pytest.raises(ValueError):
        prepare_runtime(fake.run, "docker", "tb-verifier-envfix-test-1", 100)
    assert len(fake.calls) == 2


def test_every_operation_consumes_same_remaining_budget():
    fake = fake_run()
    ticks = iter(range(20))
    remaining = prepare_runtime(
        fake.run, "docker", "tb-verifier-envfix-test-1", 10, clock=lambda: next(ticks)
    )
    assert [row[2] for row in fake.calls] == [9, 8, 7, 6]
    assert remaining == 5


def test_exhausted_budget_cannot_begin_operation():
    fake = fake_run()
    ticks = iter([0, 10])
    with pytest.raises(TimeoutError):
        prepare_runtime(
            fake.run, "docker", "tb-verifier-envfix-test-1", 10, clock=lambda: next(ticks)
        )
    assert not fake.calls


def test_dependency_failure_does_not_continue():
    fake = fake_run(probe_code=1, failure="runtime-signed-apt-update")
    with pytest.raises(RuntimeError):
        prepare_runtime(fake.run, "docker", "tb-verifier-envfix-test-1", 100)
    assert fake.calls[-1][0] == "runtime-signed-apt-update"


def test_composition_does_not_expand_original_preparation_sub_budget(tmp_path, monkeypatch):
    from scripts import reverify_terminal_bench_runtime as module

    calls = []

    def recorded(self, name, argv, *, timeout):
        calls.append((name, argv, timeout))
        return {"exit_code": 0, "timed_out": False, "stdout": ""}

    monkeypatch.setattr(module.CommandJournal, "run", recorded)
    monkeypatch.setattr(module, "prepare_runtime", lambda *args: 850)
    journal = module.RuntimeJournal(tmp_path / "commands.db")
    journal.run(
        "task-prepare-dependencies",
        [
            "docker",
            "exec",
            "tb-verifier-envfix-a-1",
            "python",
            "/verifier_env.py",
            "--budget",
            "600",
        ],
        timeout=890,
    )
    assert calls[0][1][-1] == "600.0"
    assert calls[0][2] == 850


def test_original_verifier_command_not_adapted(tmp_path, monkeypatch):
    from scripts import reverify_terminal_bench_runtime as module

    calls = []

    def recorded(self, name, argv, *, timeout):
        calls.append((name, argv, timeout))
        return {"exit_code": 0}

    monkeypatch.setattr(module.CommandJournal, "run", recorded)
    journal = module.RuntimeJournal(tmp_path / "commands.db")
    argv = ["docker", "exec", "tb-verifier-envfix-a-1", "bash", "/tests/test.sh"]
    journal.run("task-original-verifier", argv, timeout=77)
    assert calls == [("task-original-verifier", argv, 77)]
