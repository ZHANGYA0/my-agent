from __future__ import annotations

import json
import sqlite3
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy.exc import OperationalError

from my_agent.application.service import RunView
from my_agent.composition.settings import Settings
from my_agent.evals.gaia import (
    GaiaCase,
    extract_final_answer,
    gaia_answer_matches,
    load_gaia_cases,
    select_gaia_cases,
)
from my_agent.runtime.loop import RunOptions
from my_agent.sandbox.protocol import CommandRequest, CommandResult
from scripts.run_gaia_eval import (
    parse_args,
    reviewed_attachment_audio_digest,
    reviewed_attachment_image_digest,
    reviewed_sandboxed_command_digest,
    reviewed_unreviewed_denial_digest,
    reviewed_web_denial_digest,
    reviewed_web_download_digest,
    reviewed_web_read_digest,
    run,
    safe_harness_error_detail,
    sandbox_python_inventory,
)


@pytest.mark.parametrize(
    ("overrides", "expected_turns", "expected_seconds"),
    [([], 200, 18000), (["--max-turns", "20", "--max-seconds", "600"], 20, 600)],
)
def test_gaia_budget_defaults_and_overrides_reach_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overrides: list[str],
    expected_turns: int,
    expected_seconds: float,
) -> None:
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_gaia_eval.py",
            "--dataset-root",
            str(tmp_path),
            "--metadata",
            str(tmp_path / "metadata.parquet"),
            *overrides,
        ],
    )
    arguments = parse_args()
    settings = Settings(
        provider="demo",
        workspace=tmp_path,
        max_turns=arguments.max_turns,
        max_wall_time_seconds=arguments.max_seconds,
    )
    options = RunOptions(
        workspace=tmp_path,
        max_turns=settings.max_turns,
        max_wall_time_seconds=settings.max_wall_time_seconds,
    )

    assert options.max_turns == expected_turns
    assert options.max_wall_time_seconds == expected_seconds


def test_harness_sqlite_error_detail_is_diagnostic_without_sql_or_secrets() -> None:
    locked = OperationalError(
        "SELECT secret FROM credentials", {}, sqlite3.OperationalError("database is locked")
    )
    assert safe_harness_error_detail(locked) == "database is locked"
    unknown = OperationalError(
        "SELECT secret FROM credentials", {}, sqlite3.OperationalError("secret value leaked")
    )
    assert safe_harness_error_detail(unknown) is None


@pytest.mark.asyncio
async def test_sandbox_inventory_is_readonly_and_records_actual_package_versions(
    tmp_path: Path,
) -> None:
    class Sandbox:
        def workspace_path(self, path: Path) -> str:
            return str(path)

        async def execute(self, request: CommandRequest) -> CommandResult:
            assert request.workspace_access == "read"
            assert request.environment == {}
            assert request.timeout_seconds == 10
            return CommandResult(
                exit_code=0,
                stdout=json.dumps(
                    {
                        "python": "controlled-python",
                        "packages": {"example-parser": "1.2"},
                    }
                ),
                stderr="",
            )

    assert await sandbox_python_inventory(Sandbox(), tmp_path) == {
        "python": "controlled-python",
        "packages": {"example-parser": "1.2"},
    }


@pytest.mark.asyncio
async def test_sandbox_inventory_rejects_invalid_output_without_echoing_it(tmp_path: Path) -> None:
    class Sandbox:
        def workspace_path(self, path: Path) -> str:
            return str(path)

        async def execute(self, request: CommandRequest) -> CommandResult:
            del request
            return CommandResult(exit_code=0, stdout="sensitive invalid output", stderr="")

    with pytest.raises(RuntimeError, match="inventory was invalid") as raised:
        await sandbox_python_inventory(Sandbox(), tmp_path)
    assert "sensitive" not in str(raised.value)


def _metadata(root: Path, rows: list[dict[str, object]]) -> Path:
    path = root / "validation" / "metadata.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def test_load_and_select_gaia_validation_cases(tmp_path: Path) -> None:
    attachment = tmp_path / "validation" / "answer.txt"
    attachment.parent.mkdir()
    attachment.write_text("42", encoding="utf-8")
    metadata = _metadata(
        tmp_path,
        [
            {
                "task_id": "b",
                "Question": "Read the file.",
                "Final answer": "42",
                "Level": 2,
                "file_name": "answer.txt",
            },
            {"task_id": "a", "Question": "What is two?", "Final answer": "2", "Level": 1},
        ],
    )
    cases = load_gaia_cases(metadata, tmp_path)
    assert cases[0].attachment == attachment
    assert [case.task_id for case in select_gaia_cases(cases, limit=1)] == ["a"]
    assert [case.task_id for case in select_gaia_cases(cases, limit=2, levels={2})] == ["b"]
    assert [
        case.task_id for case in select_gaia_cases(cases, limit=2, without_attachments=True)
    ] == ["a"]


def test_gaia_loader_rejects_escape_and_wrong_split(tmp_path: Path) -> None:
    metadata = _metadata(
        tmp_path,
        [
            {
                "task_id": "x",
                "Question": "Question",
                "Final answer": "answer",
                "Level": 1,
                "file_path": "../secret.txt",
            }
        ],
    )
    with pytest.raises(ValueError, match="Unsafe GAIA attachment"):
        load_gaia_cases(metadata, tmp_path)

    wrong_split = tmp_path / "test" / "metadata.jsonl"
    wrong_split.parent.mkdir()
    wrong_split.write_text(metadata.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(ValueError, match="validation split"):
        load_gaia_cases(wrong_split, tmp_path)


def test_text_only_selection_does_not_require_unselected_attachments(tmp_path: Path) -> None:
    metadata = _metadata(
        tmp_path,
        [
            {
                "task_id": "with-file",
                "Question": "Read the file.",
                "Final answer": "x",
                "Level": 1,
                "file_name": "not-downloaded.txt",
            },
            {"task_id": "text-only", "Question": "Question", "Final answer": "x", "Level": 1},
        ],
    )
    with pytest.raises(ValueError, match="Missing or escaping"):
        load_gaia_cases(metadata, tmp_path)
    cases = load_gaia_cases(metadata, tmp_path, require_attachments=False)
    assert [
        case.task_id for case in select_gaia_cases(cases, limit=5, without_attachments=True)
    ] == ["text-only"]


def test_gaia_answer_extraction_and_scoring() -> None:
    assert extract_final_answer("thinking\nFINAL ANSWER: $1,250") == "$1,250"
    assert extract_final_answer("no marker") is None
    assert (
        extract_final_answer("inference", structured_final_text='{"final_answer":"inference"}')
        == "inference"
    )
    assert (
        extract_final_answer("inference", structured_final_text='{"final_answer":"different"}')
        is None
    )
    assert (
        extract_final_answer(
            "inference", structured_final_text='{"final_answer":"inference","tool":"x"}'
        )
        is None
    )
    assert gaia_answer_matches("$1,250", "1250")
    assert gaia_answer_matches("New York", "new-york")
    assert gaia_answer_matches("Paris; 2", "paris,2")
    assert not gaia_answer_matches("Paris; 3", "paris,2")
    assert not gaia_answer_matches("answer plus explanation", "answer")


def test_benchmark_web_approval_is_narrowly_scoped() -> None:
    arguments = {"url": "https://example.org/page"}
    call = SimpleNamespace(name="web_fetch", arguments=arguments)
    preview = SimpleNamespace(
        details={
            "tool": "web_fetch",
            "arguments": arguments,
            "resource_scopes": ["network:http:read"],
        },
        action_digest="a" * 64,
    )
    state = SimpleNamespace(
        status=SimpleNamespace(value="paused"),
        pending_approval_stage="approval",
        pending_tool_call=call,
        pending_action_preview=preview,
    )
    view = cast(RunView, SimpleNamespace(state=state))
    assert reviewed_web_read_digest(view) == "a" * 64
    assert reviewed_web_denial_digest(view) == "a" * 64
    assert reviewed_unreviewed_denial_digest(view) == "a" * 64
    call.name = "run_command"
    assert reviewed_web_read_digest(view) is None
    assert reviewed_web_denial_digest(view) is None
    assert reviewed_unreviewed_denial_digest(view) is None
    preview.details["tool"] = "run_command"
    assert reviewed_unreviewed_denial_digest(view) == "a" * 64
    preview.details["tool"] = "web_fetch"
    call.name = "web_fetch"
    call.arguments = {"url": "http://example.org/page"}
    preview.details["arguments"] = call.arguments
    assert reviewed_web_read_digest(view) is None
    assert reviewed_web_denial_digest(view) == "a" * 64
    assert reviewed_unreviewed_denial_digest(view) == "a" * 64
    call.name = "web_batch_check"
    call.arguments = {
        "urls": ["https://example.org/one", "https://example.org/two"],
        "needles": ["PostScript"],
    }
    preview.details.update(
        {
            "tool": "web_batch_check",
            "arguments": call.arguments,
            "resource_scopes": ["network:http:read"],
        }
    )
    assert reviewed_web_read_digest(view) == "a" * 64
    call.arguments["urls"] = ["https://example.org/one", "http://example.org/two"]
    preview.details["arguments"] = call.arguments
    assert reviewed_web_read_digest(view) is None
    call.name = "web_search"
    call.arguments = {"query": "primary source"}
    preview.details.update(
        {
            "tool": "web_search",
            "arguments": call.arguments,
            "resource_scopes": ["network:http:read"],
        }
    )
    assert reviewed_web_read_digest(view) is None
    assert (
        reviewed_web_read_digest(view, web_search_endpoint="https://search.example/search")
        == "a" * 64
    )
    assert (
        reviewed_web_read_digest(view, web_search_endpoint="http://search.example/search") is None
    )
    assert reviewed_web_read_digest(view, web_search_backend="ddgs_bing") == "a" * 64
    assert reviewed_web_read_digest(view, web_search_backend="exa") == "a" * 64
    call.arguments = {"work_title": "River Sensor Handbook", "work_author": "Field Group"}
    preview.details["arguments"] = call.arguments
    assert reviewed_web_read_digest(view, web_search_backend="exa") == "a" * 64
    call.arguments = {"query": "answer", "work_title": "River Sensor Handbook"}
    preview.details["arguments"] = call.arguments
    assert reviewed_web_read_digest(view, web_search_backend="exa") is None
    call.name = "exa_contents"
    call.arguments = {"url": "https://example.org/document.pdf", "mode": "text"}
    preview.details.update({"tool": "exa_contents", "arguments": call.arguments})
    assert reviewed_web_read_digest(view) is None
    assert reviewed_web_read_digest(view, web_search_backend="exa") == "a" * 64
    call.arguments = {"url": "http://example.org/document.pdf", "mode": "text"}
    preview.details["arguments"] = call.arguments
    assert reviewed_web_read_digest(view, web_search_backend="exa") is None


@pytest.mark.parametrize(
    "original",
    [
        "http://example.org/old/reference.pdf",
        "https://example.org/old/reference.pdf",
    ],
)
def test_archive_identity_is_not_the_network_destination(original: str) -> None:
    arguments = {"url": original, "from_date": "2019"}
    call = SimpleNamespace(name="web_archive_search", arguments=arguments)
    preview = SimpleNamespace(
        details={
            "tool": call.name,
            "arguments": arguments,
            "resource_scopes": ["network:http:read"],
        },
        action_digest="a" * 64,
    )
    state = SimpleNamespace(
        status=SimpleNamespace(value="paused"),
        pending_approval_stage="approval",
        pending_tool_call=call,
        pending_action_preview=preview,
    )
    view = cast(RunView, SimpleNamespace(state=state))
    assert reviewed_web_read_digest(view) == "a" * 64
    assert call.arguments["url"] == original  # Never rewrite archive identity.
    preview.details["resource_scopes"].append("workspace:write")
    assert reviewed_web_read_digest(view) is None


@pytest.mark.parametrize(
    "original",
    [
        "file:///etc/passwd",
        "ftp://example.org/report",
        "http://user:secret@example.org/report",
        "http://@example.org/report",
        "http://[invalid",
        "http://example.org:bad/report",
        "relative/report",
        "http:///missing-host",
    ],
)
def test_archive_approval_rejects_invalid_original_identities(original: str) -> None:
    arguments = {"url": original}
    view = cast(
        RunView,
        SimpleNamespace(
            state=SimpleNamespace(
                status=SimpleNamespace(value="paused"),
                pending_approval_stage="approval",
                pending_tool_call=SimpleNamespace(name="web_archive_search", arguments=arguments),
                pending_action_preview=SimpleNamespace(
                    details={
                        "tool": "web_archive_search",
                        "arguments": arguments,
                        "resource_scopes": ["network:http:read"],
                    },
                    action_digest="a" * 64,
                ),
            )
        ),
    )
    assert reviewed_web_read_digest(view) is None


def test_benchmark_download_approval_is_bounded_to_case_workspace(tmp_path: Path) -> None:
    arguments = {
        "url": "https://example.org/reference.pdf",
        "path": "reference.pdf",
        "max_bytes": 50_000_000,
    }
    call = SimpleNamespace(name="web_download", arguments=arguments)
    preview = SimpleNamespace(
        details={
            "tool": "web_download",
            "arguments": arguments,
            "resource_scopes": ["network:http:read", "workspace:write"],
        },
        action_digest="d" * 64,
    )
    state = SimpleNamespace(
        status=SimpleNamespace(value="paused"),
        pending_approval_stage="approval",
        pending_tool_call=call,
        pending_action_preview=preview,
    )
    view = cast(RunView, SimpleNamespace(state=state))
    assert reviewed_web_download_digest(view, tmp_path) == "d" * 64
    for change in (
        {"url": "http://example.org/reference.pdf"},
        {"path": "../outside.pdf"},
        {"max_bytes": 50_000_001},
        {"path": "credentials.json"},
    ):
        call.arguments = {**arguments, **change}
        preview.details["arguments"] = call.arguments
        assert reviewed_web_download_digest(view, tmp_path) is None
    call.arguments = arguments
    preview.details["arguments"] = arguments
    (tmp_path / "reference.pdf").write_bytes(b"existing")
    assert reviewed_web_download_digest(view, tmp_path) is None


def test_benchmark_attachment_and_command_approvals_are_isolated() -> None:
    arguments = {"path": "attachment/speech.mp3"}
    call = SimpleNamespace(name="transcribe_audio", arguments=arguments)
    preview = SimpleNamespace(
        details={
            "tool": "transcribe_audio",
            "arguments": arguments,
            "resource_scopes": ["workspace:read", "network:http:read", "secret:reference"],
        },
        action_digest="b" * 64,
    )
    state = SimpleNamespace(
        status=SimpleNamespace(value="paused"),
        pending_approval_stage="approval",
        pending_tool_call=call,
        pending_action_preview=preview,
    )
    view = cast(RunView, SimpleNamespace(state=state))
    assert reviewed_attachment_audio_digest(view, "speech.mp3") == "b" * 64
    assert reviewed_attachment_audio_digest(view, "other.mp3") is None

    image_arguments = {"path": "attachment/board.png", "question": "Transcribe visible labels."}
    call.name = "analyze_image"
    call.arguments = image_arguments
    preview.details.update({"tool": "analyze_image", "arguments": image_arguments})
    assert reviewed_attachment_image_digest(view, "board.png") == "b" * 64
    assert reviewed_attachment_image_digest(view, "other.png") is None
    assert reviewed_attachment_image_digest(view, "board.txt") is None
    call.arguments = {"path": "attachment/board.png", "question": "x" * 1_001}
    preview.details["arguments"] = call.arguments
    assert reviewed_attachment_image_digest(view, "board.png") is None

    call.name = "run_command"
    call.arguments = {"executable": "python", "arguments": ["--version"]}
    preview.details.update(
        {
            "tool": "run_command",
            "arguments": call.arguments,
            "resource_scopes": ["workspace:read", "workspace:write", "process:execute"],
        }
    )
    assert reviewed_sandboxed_command_digest(view, "local") is None
    assert reviewed_sandboxed_command_digest(view, "container") == "b" * 64
    assert reviewed_sandboxed_command_digest(view, "wsl_bubblewrap") == "b" * 64
    call.name = "run_high_risk_command"
    assert reviewed_sandboxed_command_digest(view, "container") is None


def test_benchmark_workspace_image_and_readonly_browser_approvals_are_narrow(
    tmp_path: Path,
) -> None:
    from scripts.run_gaia_eval import (
        reviewed_readonly_browser_interaction_digest,
        reviewed_workspace_image_digest,
    )

    (tmp_path / "downloaded.jpg").write_bytes(b"image")
    image_arguments = {"path": "downloaded.jpg", "question": "Describe visible hands."}
    call = SimpleNamespace(name="analyze_image", arguments=image_arguments)
    preview = SimpleNamespace(
        details={
            "tool": "analyze_image",
            "arguments": image_arguments,
            "resource_scopes": ["workspace:read", "network:http:read", "secret:reference"],
        },
        action_digest="c" * 64,
    )
    state = SimpleNamespace(
        status=SimpleNamespace(value="paused"),
        pending_approval_stage="approval",
        pending_tool_call=call,
        pending_action_preview=preview,
    )
    view = cast(RunView, SimpleNamespace(state=state))
    assert reviewed_workspace_image_digest(view, tmp_path) == "c" * 64
    call.arguments = {"path": "../outside.jpg", "question": "Describe it."}
    preview.details["arguments"] = call.arguments
    assert reviewed_workspace_image_digest(view, tmp_path) is None

    browser_arguments = {
        "url": "https://example.org/list",
        "steps": [{"action": "click", "selector": "#oldest", "wait_ms": 1000}],
    }
    call.name = "browser_interact"
    call.arguments = browser_arguments
    preview.details = {
        "tool": "browser_interact",
        "arguments": browser_arguments,
        "resource_scopes": [
            "network:http:read",
            "browser:interact",
            "workspace:browser-profile",
            "workspace:write",
            "secret:reference",
        ],
    }
    assert reviewed_readonly_browser_interaction_digest(view, tmp_path) == "c" * 64
    media_arguments = {
        "url": "https://example.org/video",
        "steps": [
            {"action": "seek", "selector": "video", "time_seconds": 30, "wait_ms": 250},
            {"action": "screenshot", "destination": "frames/at-30s.png"},
        ],
    }
    call.arguments = media_arguments
    preview.details["arguments"] = media_arguments
    assert reviewed_readonly_browser_interaction_digest(view, tmp_path) == "c" * 64
    media_arguments["steps"][1]["destination"] = "../outside.png"
    assert reviewed_readonly_browser_interaction_digest(view, tmp_path) is None
    call.arguments = {
        "url": "https://example.org/list",
        "steps": [{"action": "submit", "selector": "form"}],
    }
    preview.details["arguments"] = call.arguments
    assert reviewed_readonly_browser_interaction_digest(view, tmp_path) is None


@pytest.mark.asyncio
async def test_benchmark_cannot_autoapprove_local_process_commands() -> None:
    with pytest.raises(ValueError, match="requires an isolated sandbox"):
        await run(Namespace(sandbox_backend="local", approve_sandboxed_commands=True))


@pytest.mark.asyncio
async def test_gaia_parquet_snapshot_and_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.delenv("MY_AGENT_EXA_API_KEY", raising=False)
    arrow = pytest.importorskip("pyarrow")
    parquet = pytest.importorskip("pyarrow.parquet")
    validation = tmp_path / "dataset" / "2023" / "validation"
    validation.mkdir(parents=True)
    metadata = validation / "metadata.parquet"
    parquet.write_table(
        arrow.table(
            {
                "task_id": ["parquet-smoke"],
                "Question": ["What is two?"],
                "Final answer": ["2"],
                "Level": [1],
                "file_path": [None],
            }
        ),
        metadata,
    )
    output = tmp_path / "dry-run"
    result = await run(
        Namespace(
            dataset_root=tmp_path / "dataset",
            metadata=metadata,
            output_directory=output,
            limit=1,
            level=[1],
            without_attachments=True,
            provider="demo",
            model=None,
            max_turns=2,
            max_seconds=30.0,
            network_domain=[],
            approve_web_reads=False,
            dry_run=True,
        )
    )
    assert result == 0
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["selected_task_ids"] == ["parquet-smoke"]
    assert manifest["network_allowed_domains"] == []
    assert manifest["approve_web_reads"] is False
    assert manifest["web_search_configured"] is False
    assert len(manifest["code_snapshot_sha256"]) == 64
    assert not (output / "results.json").exists()


@pytest.mark.asyncio
async def test_gaia_level_selection_checks_only_selected_attachments(tmp_path: Path) -> None:
    root = tmp_path / "dataset"
    metadata = _metadata(
        root,
        [
            {
                "task_id": "level-1",
                "Question": "Read the file.",
                "Final answer": "x",
                "Level": 1,
                "file_name": "present.txt",
            },
            {
                "task_id": "level-2",
                "Question": "Read the other file.",
                "Final answer": "y",
                "Level": 2,
                "file_name": "missing.txt",
            },
        ],
    )
    (metadata.parent / "present.txt").write_text("x", encoding="utf-8")
    arguments = Namespace(
        dataset_root=root,
        metadata=metadata,
        output_directory=tmp_path / "selected",
        limit=10,
        level=[1],
        without_attachments=False,
        provider="demo",
        model=None,
        max_turns=2,
        max_seconds=30.0,
        network_domain=[],
        approve_web_reads=False,
        dry_run=True,
    )

    assert await run(arguments) == 0
    manifest = json.loads((arguments.output_directory / "manifest.json").read_text())
    assert manifest["selected_task_ids"] == ["level-1"]

    arguments.level = [2]
    arguments.output_directory = tmp_path / "missing"
    with pytest.raises(ValueError, match="Missing GAIA attachments for selected tasks"):
        await run(arguments)


@pytest.mark.asyncio
async def test_gaia_runner_smoke_is_not_claimed_as_public_score(tmp_path: Path) -> None:
    metadata = _metadata(
        tmp_path / "dataset",
        [{"task_id": "smoke", "Question": "What is two?", "Final answer": "2", "Level": 1}],
    )
    output = tmp_path / "output"
    result = await run(
        Namespace(
            dataset_root=metadata.parent.parent,
            metadata=metadata,
            output_directory=output,
            limit=1,
            level=[1],
            without_attachments=True,
            provider="demo",
            model=None,
            max_turns=2,
            max_seconds=30.0,
            network_domain=[],
            approve_web_reads=False,
            dry_run=False,
        )
    )
    assert result == 0
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    results = json.loads((output / "results.json").read_text(encoding="utf-8"))
    assert manifest["official_leaderboard_score"] is False
    assert manifest["selected_task_ids"] == ["smoke"]
    assert results["cases"][0]["status"] == "completed"
    assert results["cases"][0]["correct"] is False
    assert (output / "cases" / "smoke" / "events.db").is_file()


@pytest.mark.asyncio
async def test_gaia_runner_stops_partial_batch_on_provider_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    metadata = _metadata(
        tmp_path / "dataset",
        [
            {"task_id": "first", "Question": "First?", "Final answer": "1", "Level": 1},
            {"task_id": "second", "Question": "Second?", "Final answer": "2", "Level": 1},
        ],
    )
    attempted: list[str] = []

    async def quota_case(case: GaiaCase, **_: object) -> tuple[dict[str, object], dict[str, str]]:
        task_id = case.task_id
        attempted.append(task_id)
        return (
            {
                "task_id": task_id,
                "status": "failed",
                "correct": False,
                "external_blocker": "provider_quota",
            },
            {"task_id": task_id, "model_answer": ""},
        )

    monkeypatch.setattr("scripts.run_gaia_eval._run_case", quota_case)
    output = tmp_path / "output"
    result = await run(
        Namespace(
            dataset_root=metadata.parent.parent,
            metadata=metadata,
            output_directory=output,
            limit=2,
            level=[1],
            without_attachments=True,
            provider="demo",
            model=None,
            max_turns=2,
            max_seconds=30.0,
            network_domain=[],
            approve_web_reads=False,
            dry_run=False,
        )
    )

    assert result == 1
    assert attempted == ["first"]
    report = json.loads((output / "results.json").read_text(encoding="utf-8"))
    assert len(report["cases"]) == 1
    assert report["cases"][0]["external_blocker"] == "provider_quota"


@pytest.mark.asyncio
async def test_gaia_runner_can_select_exact_task_ids_for_retest(tmp_path: Path) -> None:
    metadata = _metadata(
        tmp_path / "dataset",
        [
            {"task_id": "first", "Question": "First?", "Final answer": "1", "Level": 1},
            {"task_id": "second", "Question": "Second?", "Final answer": "2", "Level": 1},
        ],
    )
    output = tmp_path / "selected"
    await run(
        Namespace(
            dataset_root=metadata.parent.parent,
            metadata=metadata,
            output_directory=output,
            limit=5,
            level=[1],
            task_id=["second"],
            without_attachments=True,
            provider="demo",
            model=None,
            max_turns=2,
            max_seconds=30.0,
            network_domain=[],
            web_search_endpoint="https://search.example/search",
            approve_web_reads=False,
            dry_run=True,
        )
    )
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["selected_task_ids"] == ["second"]
    assert manifest["web_search_configured"] is True

    ddgs_output = tmp_path / "selected-ddgs"
    await run(
        Namespace(
            dataset_root=metadata.parent.parent,
            metadata=metadata,
            output_directory=ddgs_output,
            limit=5,
            level=[1],
            task_id=["second"],
            without_attachments=True,
            provider="demo",
            model=None,
            max_turns=2,
            max_seconds=30.0,
            network_domain=["www.bing.com"],
            web_search_backend="ddgs_bing",
            web_search_endpoint=None,
            approve_web_reads=True,
            dry_run=True,
        )
    )
    ddgs_manifest = json.loads((ddgs_output / "manifest.json").read_text(encoding="utf-8"))
    assert ddgs_manifest["web_search_backend"] == "ddgs_bing"
    assert ddgs_manifest["web_search_configured"] is True


@pytest.mark.asyncio
async def test_explicit_task_ids_are_not_silently_truncated_by_default(tmp_path: Path) -> None:
    rows = [
        {"task_id": f"case-{index}", "Question": "Question?", "Final answer": "x", "Level": 2}
        for index in range(6)
    ]
    metadata = _metadata(tmp_path / "dataset", rows)
    output = tmp_path / "all-requested"
    await run(
        Namespace(
            dataset_root=metadata.parent.parent,
            metadata=metadata,
            output_directory=output,
            limit=None,
            level=[2],
            task_id=[row["task_id"] for row in rows],
            without_attachments=True,
            provider="demo",
            model=None,
            max_turns=2,
            max_seconds=30.0,
            network_domain=[],
            approve_web_reads=False,
            dry_run=True,
        )
    )
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["selected_task_ids"] == [f"case-{index}" for index in range(6)]
