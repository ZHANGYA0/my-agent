import json

import pytest

from scripts import run_terminal_bench_envfix_v2 as runner
from scripts.prepare_terminal_bench import digest


def test_launch_only_changes_environment_verifier_and_host_cwd(monkeypatch, tmp_path):
    solver, overlay = tmp_path / "solver", tmp_path / "overlay"
    monkeypatch.setattr(runner.original, "linux_path", lambda path: path.as_posix())
    argv = [
        "wsl",
        "-d",
        "Ubuntu",
        "--exec",
        "env",
        "PYTHONPATH=" + solver.as_posix(),
        runner.original.HARBOR,
        "run",
        "-p",
        "/tasks/example",
        "-n",
        "1",
        "-k",
        "1",
        "-a",
        "integrations.harbor_agent:MyAgent",
        "-m",
        "deepseek-v4.1-flash",
        "--ak",
        "runner_path=/frozen/scripts/run_terminal_bench_agent.py",
    ]
    result = runner.adapt_argv(argv, solver, overlay)
    assert result[:6] == ["wsl", "-d", "Ubuntu", "--cd", solver.as_posix(), "--exec"]
    assert result[8 : 8 + len(argv[6:])] == argv[6:]
    assert result[7] == "PYTHONPATH=" + overlay.as_posix() + ":" + solver.as_posix()
    assert "--verifier" in result and "--verifier-kwarg" in result
    assert "--verifier-import-path" not in result
    assert not any("timeout" in token or "oracle" in token for token in result)


@pytest.mark.parametrize("argv", [[], ["harbor", "run"], ["wsl", "-d", "Ubuntu"]])
def test_unknown_launch_rejected(argv, tmp_path):
    with pytest.raises(ValueError):
        runner.adapt_argv(argv, tmp_path, tmp_path)


def proof_file(tmp_path):
    path = tmp_path / "proof.json"
    path.write_text(
        json.dumps(
            {
                "mode": "candidate_selection_only_no_launch",
                "rows": [{"task": "example", "eligible_as_unexecuted": True}],
            }
        )
    )
    return path


@pytest.mark.parametrize(
    "pattern", ["agent/native/events.jsonl", "agent/native/events.db", "agent/bridge-launch.json"]
)
def test_any_prior_agent_evidence_blocks_even_empty_file(tmp_path, pattern):
    proof = proof_file(tmp_path)
    target = tmp_path / "20260101-old/tasks/example/jobs/trial/trial1" / pattern
    target.parent.mkdir(parents=True)
    target.touch()
    with pytest.raises(ValueError, match="already has Agent"):
        runner.validate_selection(tmp_path, proof, ["example"])


@pytest.mark.parametrize("tasks", [[], ["unknown"], ["example", "example"]])
def test_unaudited_or_duplicate_selection_rejected(tmp_path, tasks):
    with pytest.raises(ValueError):
        runner.validate_selection(tmp_path, proof_file(tmp_path), tasks)


def test_selection_does_not_accept_rerun_authorization_as_unexecuted_proof(tmp_path):
    proof = tmp_path / "rerun.json"
    proof.write_text('{"kind":"environment_repaired_independent_agent_attempts"}')
    with pytest.raises(ValueError, match="unexecuted"):
        runner.validate_selection(tmp_path, proof, ["example"])


def test_path_traversal_rejected(tmp_path):
    with pytest.raises(ValueError, match="directory name"):
        runner.execution_evidence(tmp_path, "../outside")


def test_stage_only_exact_frozen_files_and_separate_environment_overlay(tmp_path, monkeypatch):
    project, solver, output = [tmp_path / name for name in ("project", "solver", "output")]
    solver.mkdir()
    output.mkdir()
    for directory, name in (
        ("integrations", "harbor_envfix_verifier_v2.py"),
        ("scripts", "terminal_bench_verifier_env.py"),
    ):
        path = project / directory / name
        path.parent.mkdir(parents=True)
        path.write_text("environment only")
    dirty = project / "src/unrelated.py"
    dirty.parent.mkdir()
    dirty.write_text("user unrelated edits")
    pinned = solver / "src/pinned.py"
    pinned.parent.mkdir()
    pinned.write_text("frozen bytes")
    manifest = {"files_sha256": {"src/pinned.py": digest(pinned)}}
    (solver / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(runner, "validate_solver", lambda path: manifest)
    monkeypatch.setattr(
        runner, "ADAPTER_SHA", digest(project / "integrations/harbor_envfix_verifier_v2.py")
    )
    monkeypatch.setattr(
        runner, "BOOTSTRAP_SHA", digest(project / "scripts/terminal_bench_verifier_env.py")
    )
    result = runner.stage_sources(project, solver, output / "source-snapshot")
    assert result["consistent"]
    assert (output / "source-snapshot/src/pinned.py").read_bytes() == pinned.read_bytes()
    assert not (output / "source-snapshot/src/unrelated.py").exists()
    assert not (output / "source-snapshot/integrations/harbor_envfix_verifier_v2.py").exists()
    assert (output / "environment-overlay/harbor_envfix_verifier_v2.py").exists()


def test_wrong_solver_manifest_stops_before_copy(tmp_path):
    (tmp_path / "manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="approved frozen"):
        runner.validate_solver(tmp_path)


def test_scoped_subprocess_proxy_does_not_modify_process_wide_subprocess():
    import subprocess

    assert runner.original.subprocess is subprocess
    assert runner.LaunchProxy.Popen is not subprocess.Popen
