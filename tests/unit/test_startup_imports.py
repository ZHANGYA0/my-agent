"""Exercise startup boundaries in fresh interpreters, independent of pytest imports."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "entry",
    [
        "from typer.testing import CliRunner\nfrom my_agent.apps.cli import app\n"
        "assert CliRunner().invoke(app, ['--help']).exit_code == 0\n"
        "assert 'my_agent.composition.bootstrap' not in sys.modules",
        "import my_agent.composition.settings",
        "from my_agent.tools.builtin.files import InspectFileTool\n"
        "from my_agent.tools.builtin.audio import TranscribeAudioTool\n"
        "from my_agent.tools.builtin.vision import AnalyzeImageTool\n"
        "TranscribeAudioTool('offline-fixture')\nAnalyzeImageTool('offline-fixture')",
        "from my_agent.models.providers import (DeepSeekResponsesProvider, "
        "OpenAIResponsesProvider, OpenAICompatibleChatProvider, VolcengineResponsesProvider)\n"
        "from my_agent.models.providers.anthropic import AnthropicMessagesProvider\n"
        "providers = [DeepSeekResponsesProvider('fixture'), "
        "OpenAIResponsesProvider(api_key='fixture'), "
        "OpenAICompatibleChatProvider(base_url='https://offline.test'), "
        "VolcengineResponsesProvider('fixture'), AnthropicMessagesProvider('fixture')]\n"
        "assert all(p.capabilities.tool_calling for p in providers)",
    ],
)
def test_startup_does_not_load_unused_sdks_or_document_parsers(entry: str) -> None:
    code = (
        "import sys\n" + entry + "\n"
        "heavy = {'openai', 'anthropic', 'arkruntime', 'docx', 'openpyxl', 'pptx', 'pypdf'}\n"
        "assert not (heavy & sys.modules.keys()), sorted(heavy & sys.modules.keys())\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")},
    )
    assert result.returncode == 0, result.stderr
