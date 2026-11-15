"""Small real-model API-capture acceptance; never print or serialize credentials."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from my_agent.composition.settings import Settings
from my_agent.composition.user_config import system_home
from my_agent.domain.models import ModelInputItem, ModelRequest
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
from my_agent.observability.api_capture import ApiCaptureStore, SecretFilter, api_capture_scope


async def verify(output: Path, *, stream: bool = False) -> None:
    settings = Settings(provider="deepseek", model="deepseek-v4.1-flash")
    key = settings.deepseek_api_key
    if key is None and sys.platform == "win32":
        # Windows user environment need not have been inherited by this shell.
        import winreg

        from pydantic import SecretStr

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as environment:
            key = SecretStr(str(winreg.QueryValueEx(environment, "MY_AGENT_DEEPSEEK_API_KEY")[0]))
    if key is None:
        raise ValueError("A DeepSeek API key is required for real-model capture verification.")
    store = ApiCaptureStore(
        settings.api_capture_directory or system_home() / "api-exchanges",
        secrets=[key.get_secret_value()],
    )
    identifier = str(uuid4())
    provider = ModelGateway(
        DeepSeekResponsesProvider(key.get_secret_value(), api_capture=store),
        ModelGatewayOptions(timeout_seconds=120, max_attempts=1),
    )
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    verifier_source = await asyncio.to_thread(Path(__file__).read_bytes)
    await asyncio.to_thread((output / "verifier.py").write_bytes, verifier_source)
    result: dict[str, object] = {
        "conversation_id": identifier,
        "provider": "deepseek",
        "model": settings.resolved_model,
        "capture_directory": str(store.root),
        "real_network": True,
        "stream": stream,
    }
    started = perf_counter()
    try:
        with api_capture_scope(
            store=store,
            conversation_id=identifier,
            run_id=identifier,
            model_call_id=str(uuid4()),
            purpose="acceptance_stream" if stream else "acceptance",
        ):
            request = ModelRequest(
                model=settings.resolved_model,
                instructions="Reply with only OBSERVABILITY_OK.",
                items=[ModelInputItem.message("user", "Confirm this logging smoke test.")],
                max_output_tokens=64,
                reasoning_effort="none",
            )
            if stream:
                response = None
                async for event in provider.stream(request):
                    if event.response is not None:
                        response = event.response
                if response is None:
                    raise RuntimeError("No completed model response")
            else:
                response = await provider.generate(request)
        result.update(
            model_completed=True,
            output=SecretFilter([key.get_secret_value()])
            .clean((response.final_text or "").encode())
            .decode("utf-8", "replace"),
            usage=response.usage.model_dump(mode="json"),
        )
    except Exception as error:
        result.update(model_completed=False, error_type=type(error).__name__)
    finally:
        result["elapsed_seconds"] = round(perf_counter() - started, 3)
        page = store.list(conversation_id=identifier)
        rows = page["items"]
        checks: list[dict[str, Any]] = []
        for row in rows:
            body = store.read(row["id"], "request", limit=1_048_576)
            reply = store.read(row["id"], "response", limit=1_048_576)
            serialized = json.dumps([row, body, reply], ensure_ascii=False)
            try:
                if stream:
                    parsed = [
                        json.loads(line[6:])
                        for line in reply["content"].splitlines()
                        if line.startswith("data: ") and line[6:] != "[DONE]"
                    ]
                    structured_valid = bool(parsed)
                else:
                    structured_valid = isinstance(json.loads(reply["content"]), dict)
            except ValueError:
                structured_valid = False
            checks.append(
                {
                    "id": row["id"],
                    "state": row["state"],
                    "status_code": row["status_code"],
                    "request_has_actual_model": "deepseek-flash" in body["content"],
                    "credential_absent": key.get_secret_value() not in serialized,
                    "request_bytes": row["request_bytes"],
                    "response_bytes": row["response_bytes"],
                    "request_sha256": row["request_sha256"],
                    "response_sha256": row["response_sha256"],
                    "response_complete": row["response_complete"],
                    "structured_response_valid": structured_valid,
                }
            )
        result["exchanges"] = checks
        result["capture_errors"] = page["capture_errors_in_process"]
        for client in store.clients:
            await client.aclose()
        store.close()
        reopened = ApiCaptureStore(store.root)
        result["persisted_after_reopen"] = len(
            reopened.list(conversation_id=identifier)["items"]
        ) == len(rows)
        reopened.close()
        result["verifier_sha256"] = hashlib.sha256(verifier_source).hexdigest()
        result["passed"] = bool(
            result.get("model_completed")
            and rows
            and not result["capture_errors"]
            and result["persisted_after_reopen"]
            and all(
                check["credential_absent"]
                and check["request_has_actual_model"]
                and check["structured_response_valid"]
                for check in checks
            )
        )
        await asyncio.to_thread(
            (output / "result.json").write_text,
            json.dumps(result, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(json.dumps(result, ensure_ascii=True))
    if not result["passed"]:
        raise RuntimeError("API capture acceptance failed; see the redacted result.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stream", action="store_true")
    arguments = parser.parse_args()
    asyncio.run(verify(arguments.output, stream=arguments.stream))
