"""Run a minimal real-Provider continuous-conversation acceptance check."""

from __future__ import annotations

import asyncio
import json
import tempfile
from itertools import pairwise
from pathlib import Path

from my_agent.composition.bootstrap import build_container
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType, SensitivityLevel
from my_agent.domain.models import RunStatus

_CODE = "ORCHID-741"
_INSTRUCTIONS = (
    "This is a deterministic conversation-continuity check. When asked to remember a code, "
    "reply exactly ACK. When asked to recall it, reply with only the code and no punctuation."
)


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="my-agent-phase1-") as temporary:
        root = Path(temporary)
        database_url = f"sqlite+aiosqlite:///{(root / 'conversation.db').as_posix()}"
        settings = Settings(
            provider="deepseek",
            database_url=database_url,
            workspace=root,
            instructions=_INSTRUCTIONS,
        )
        first_container = await build_container(settings)
        try:
            first = await first_container.service.start(
                f"Remember the verification code {_CODE}.",
                model=settings.resolved_model,
                instructions=settings.instructions,
            )
            conversation_id = first.state.conversation_id
            if conversation_id is None:
                raise RuntimeError("New run did not expose a conversation_id.")
        finally:
            await first_container.close()

        second_container = await build_container(settings)
        try:
            second = await second_container.service.follow_up(
                conversation_id,
                "What verification code did I ask you to remember?",
                model=settings.resolved_model,
                instructions=settings.instructions,
            )
            conversation = await second_container.service.get_conversation(conversation_id)
        finally:
            await second_container.close()

        causal_chain = (
            first.events[0].parent_event_id is None
            and all(
                current.parent_event_id == previous.id
                for previous, current in pairwise(first.events)
            )
            and second.events[0].parent_event_id == first.events[-1].id
            and all(
                current.parent_event_id == previous.id
                for previous, current in pairwise(second.events)
            )
        )
        content_types = {
            EventType.RUN_STARTED,
            EventType.MODEL_COMPLETED,
            EventType.MESSAGE_COMPLETED,
            EventType.RUN_COMPLETED,
        }
        content_is_sensitive = all(
            event.sensitivity == SensitivityLevel.SENSITIVE
            for event in [*first.events, *second.events]
            if event.type in content_types
        )
        model_started_ids = [
            event.model_call_id
            for event in [*first.events, *second.events]
            if event.type == EventType.MODEL_STARTED
        ]
        model_result_ids = [
            event.model_call_id
            for event in [*first.events, *second.events]
            if event.type in {EventType.MODEL_COMPLETED, EventType.MODEL_FAILED}
        ]
        model_calls_correlated = (
            bool(model_started_ids)
            and all(model_call_id is not None for model_call_id in model_started_ids)
            and model_started_ids == model_result_ids
        )
        streamed_text = all(
            any(event.type == EventType.MESSAGE_DELTA for event in run.events)
            and "".join(
                str(event.payload["delta"])
                for event in run.events
                if event.type == EventType.MESSAGE_DELTA
            )
            == (run.state.output or "")
            for run in (first, second)
        )
        passed = (
            first.state.status == RunStatus.COMPLETED
            and second.state.status == RunStatus.COMPLETED
            and second.state.output is not None
            and second.state.output.strip() == _CODE
            and second.state.run_id != first.state.run_id
            and second.state.parent_run_id == first.state.run_id
            and len(conversation.conversation.runs) == 2
            and causal_chain
            and content_is_sensitive
            and model_calls_correlated
            and streamed_text
        )
        print(
            json.dumps(
                {
                    "provider": "deepseek",
                    "first_status": first.state.status.value,
                    "second_status": second.state.status.value,
                    "same_conversation": second.state.conversation_id == conversation_id,
                    "distinct_runs": second.state.run_id != first.state.run_id,
                    "parent_linked": second.state.parent_run_id == first.state.run_id,
                    "causal_chain_complete": causal_chain,
                    "content_is_sensitive": content_is_sensitive,
                    "model_calls_correlated": model_calls_correlated,
                    "streamed_text": streamed_text,
                    "context_recall": second.state.output is not None
                    and second.state.output.strip() == _CODE,
                    "conversation_runs": len(conversation.conversation.runs),
                    "passed": passed,
                },
                ensure_ascii=False,
            )
        )
        return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
