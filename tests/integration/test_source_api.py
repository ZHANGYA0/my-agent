from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from my_agent.apps.api import create_app
from my_agent.composition.settings import Settings
from my_agent.domain.events import EventType
from my_agent.domain.models import SourceReference, SourceReferenceKind


async def test_source_api_returns_event_backed_clickable_sources(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            provider="demo",
            workspace=tmp_path,
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'sources.db').as_posix()}",
        )
    )
    async with app.router.lifespan_context(app):
        run = await app.state.container.event_store.append(
            uuid4(),
            EventType.RUN_STARTED,
            {"input": "research", "model": "demo", "instructions": "safe"},
        )
        reference = SourceReference(
            kind=SourceReferenceKind.SEARCH_RESULT,
            url="https://source.example/article",
            title="Primary source",
            snippet="Current evidence",
            rank=1,
        )
        await app.state.container.event_store.append(
            run.run_id,
            EventType.SOURCE_DISCOVERED,
            {
                "source_id": reference.source_id,
                "tool": "web_search",
                "call_id": "search-1",
                **reference.model_dump(mode="json"),
            },
            conversation_id=run.run_id,
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(f"/v1/conversations/{run.run_id}/sources")
            assert response.status_code == 200
            assert response.json()[0] == {
                "source_id": reference.source_id,
                "url": "https://source.example/article",
                "kind": "search_result",
                "status": "discovered",
                "tool": "web_search",
                "call_id": "search-1",
                "title": "Primary source",
                "snippet": "Current evidence",
                "rank": 1,
                "status_code": None,
                "failure_type": None,
                "first_observed_at": response.json()[0]["first_observed_at"],
                "last_observed_at": response.json()[0]["last_observed_at"],
                "sensitivity": "sensitive",
            }
