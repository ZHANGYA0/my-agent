from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from openai import AsyncOpenAI
from PIL import Image, ImageDraw

from my_agent.composition.bootstrap import build_provider
from my_agent.composition.settings import Settings
from my_agent.domain.models import ModelInputItem, ModelRequest
from my_agent.models.errors import ModelProviderError
from my_agent.models.gateway import ModelGateway, ModelGatewayOptions
from my_agent.models.image_files import ImageFileCache, UploadedImage
from my_agent.models.image_preparation import prepare_image
from my_agent.models.providers.compatible import OpenAICompatibleChatProvider
from my_agent.models.providers.deepseek import DeepSeekResponsesProvider
from my_agent.models.providers.openai import OpenAIResponsesProvider
from my_agent.models.providers.volcengine import VolcengineResponsesProvider


def image_bytes(size: tuple[int, int], mode: str = "RGB", fmt: str = "PNG") -> bytes:
    stream = io.BytesIO()
    Image.new(mode, size, "red").save(stream, format=fmt)
    return stream.getvalue()


def image_item(path: Path, region: dict[str, int] | None = None) -> ModelInputItem:
    raw = path.read_bytes()
    with Image.open(path) as image:
        width, height = image.size
    return ModelInputItem.tool_result(
        "image-call",
        "view_image",
        json.dumps(
            {
                "path": path.name,
                "image_input": {
                    "source_path": str(path.resolve()),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "total_bytes": len(raw),
                    "media_type": "image/png",
                    "width": width,
                    "height": height,
                    **({"region": region} if region else {}),
                },
            }
        ),
    )


def arguments(data: bytes) -> dict[str, Any]:
    return {
        "input": [
            {
                "type": "function_call_output",
                "call_id": "image-call",
                "output": [
                    {"type": "input_text", "text": "unchanged source metadata"},
                    {
                        "type": "input_image",
                        "detail": "high",
                        "image_url": "data:image/png;base64," + base64.b64encode(data).decode(),
                    },
                ],
            }
        ]
    }


def test_downscale_and_source_bytes_unchanged() -> None:
    raw = image_bytes((4000, 3000))
    prepared = prepare_image(raw, "image/png", 4000, 3000)
    with Image.open(io.BytesIO(prepared.data)) as image:
        assert image.size == (2000, 1500)
    assert "source_x = 0 + transport_x * 4000/2000" in prepared.note
    assert "source_y = 0 + transport_y * 3000/1500" in prepared.note
    assert prepare_image(image_bytes((8, 6)), "image/png", 8, 6).data == image_bytes((8, 6))


def test_crop_from_original_before_resize_and_include_offset() -> None:
    source = Image.new("RGB", (1000, 600), "blue")
    ImageDraw.Draw(source).rectangle((400, 200, 799, 399), fill="red")
    stream = io.BytesIO()
    source.save(stream, format="PNG")
    prepared = prepare_image(
        stream.getvalue(), "image/png", 1000, 600, (400, 200, 400, 200), max_dimension=100
    )
    with Image.open(io.BytesIO(prepared.data)) as image:
        assert image.size == (100, 50)
        assert image.getpixel((50, 25)) == (255, 0, 0)
    assert "source_x = 400 + transport_x * 400/100" in prepared.note
    assert "source_y = 200 + transport_y * 200/50" in prepared.note


def test_fractional_mapping_uses_actual_dimensions_and_preserves_alpha() -> None:
    prepared = prepare_image(
        image_bytes((301, 200), "RGBA"), "image/png", 301, 200, max_dimension=100
    )
    with Image.open(io.BytesIO(prepared.data)) as image:
        assert image.size == (100, 66)
        assert image.mode == "RGBA"
    assert "transport_y * 200/66" in prepared.note


def test_exif_does_not_silently_rotate_source_coordinate_system() -> None:
    image = Image.new("RGB", (300, 100), "blue")
    ImageDraw.Draw(image).rectangle((0, 0, 99, 99), fill="red")
    exif = Image.Exif()
    exif[274] = 6
    stream = io.BytesIO()
    image.save(stream, format="JPEG", exif=exif)
    prepared = prepare_image(stream.getvalue(), "image/jpeg", 300, 100, max_dimension=150)
    with Image.open(io.BytesIO(prepared.data)) as displayed:
        assert displayed.size == (150, 50)
        assert displayed.getexif().get(274, 1) == 1
        assert displayed.getpixel((15, 15))[0] > 200
    assert "EXIF orientation 6 is not applied" in prepared.note


def test_source_geometry_and_invalid_regions_rejected() -> None:
    raw = image_bytes((8, 6))
    with pytest.raises(ValueError, match="dimensions changed"):
        prepare_image(raw, "image/png", 9, 6)
    with pytest.raises(ValueError, match="exceeds image bounds"):
        prepare_image(raw, "image/png", 8, 6, (7, 0, 2, 2))


@pytest.mark.parametrize("kind", ["view_image", "view_pdf_page", "read_document"])
def test_image_origins_history_and_source_preserved(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "original.png"
    path.write_bytes(image_bytes((3200, 1200)))
    original = path.read_bytes()
    item = image_item(path)
    payload = json.loads(item.content or "")
    if kind == "read_document":
        payload = {"path": "doc.pdf", "document_images": [payload]}
    item = ModelInputItem.tool_result(item.call_id or "call", kind, json.dumps(payload))
    before = item.model_dump()
    output = OpenAIResponsesProvider._to_openai_item(item)["output"]
    image_part = next(part for part in output if part["type"] == "input_image")
    with Image.open(io.BytesIO(base64.b64decode(image_part["image_url"].split(",", 1)[1]))) as im:
        assert im.size == (2000, 750)
    assert item.model_dump() == before
    assert path.read_bytes() == original
    assert any("Transport image" in part.get("text", "") for part in output)
    path.write_bytes(b"changed")
    assert not any(
        part["type"] == "input_image"
        for part in OpenAIResponsesProvider._to_openai_item(item)["output"]
    )


@pytest.mark.asyncio
async def test_file_reuse_expiry_scope_and_bounded_capacity() -> None:
    now = [1000.0]
    uploads: list[bytes] = []

    async def upload(data: bytes, media_type: str) -> UploadedImage:
        assert media_type == "image/png"
        uploads.append(data)
        return UploadedImage(f"file-{len(uploads)}", now[0] + 3600)

    cache = ImageFileCache(max_entries=1, clock=lambda: now[0])
    original = arguments(image_bytes((8, 6)))
    first, second = copy.deepcopy(original), copy.deepcopy(original)
    await asyncio.gather(
        cache.replace_inline_images(first, upload), cache.replace_inline_images(second, upload)
    )
    assert len(uploads) == 1
    assert first == second
    part = first["input"][0]["output"][1]
    assert part == {"type": "input_image", "detail": "high", "file_id": "file-1"}
    assert first["input"][0]["output"][0] == original["input"][0]["output"][0]
    assert "image_url" in original["input"][0]["output"][1]
    now[0] += 3600
    await cache.replace_inline_images(copy.deepcopy(original), upload)
    assert len(uploads) == 2
    await cache.replace_inline_images(arguments(image_bytes((9, 6))), upload)
    await cache.replace_inline_images(copy.deepcopy(original), upload)
    assert len(uploads) == 4  # old entry evicted
    await ImageFileCache(clock=lambda: now[0]).replace_inline_images(
        copy.deepcopy(original), upload
    )
    assert len(uploads) == 5  # separate client/account cannot borrow the ID


@pytest.mark.asyncio
async def test_failed_or_cancelled_upload_is_not_cached() -> None:
    cache = ImageFileCache()
    attempts = 0

    async def fail(data: bytes, media_type: str) -> UploadedImage:
        nonlocal attempts
        attempts += 1
        raise OSError("offline upload failure")

    for _ in range(2):
        with pytest.raises(OSError):
            await cache.replace_inline_images(arguments(b"a"), fail)
    assert attempts == 2
    started = asyncio.Event()

    async def wait(data: bytes, media_type: str) -> UploadedImage:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    task = asyncio.create_task(cache.replace_inline_images(arguments(b"a"), wait))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(OSError):
        await asyncio.wait_for(cache.replace_inline_images(arguments(b"a"), fail), 1)


@pytest.mark.asyncio
async def test_deepseek_real_sdk_upload_contract_and_reuse(tmp_path: Path) -> None:
    uploads: list[bytes] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/files"
        body = await request.aread()
        assert b'name="purpose"\r\n\r\nuser_data' in body
        assert b'name="expires_after[seconds]"\r\n\r\n3600' in body
        # Decode the actual multipart payload using its stable PNG signature.
        start = body.index(b"\x89PNG")
        end = body.index(b"IEND", start) + 8
        image = body[start:end]
        with Image.open(io.BytesIO(image)) as im:
            assert im.size == (100, 75)
        uploads.append(image)
        return httpx.Response(
            200,
            json={
                "id": "file-api-test",
                "object": "file",
                "bytes": len(image),
                "created_at": 1,
                "filename": "image.png",
                "purpose": "user_data",
            },
        )

    path = tmp_path / "image.png"
    source = Image.new("RGB", (400, 300), "red")
    ImageDraw.Draw(source).rectangle((200, 0, 399, 299), fill="blue")
    source.save(path)
    request = ModelRequest(
        model="deepseek-v4.1-flash", instructions="unchanged", items=[image_item(path)]
    )
    before = request.model_dump()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        async with AsyncOpenAI(
            api_key="offline", base_url="https://offline.invalid", http_client=http, max_retries=0
        ) as client:
            provider = DeepSeekResponsesProvider("unused", client=client, image_max_dimension=100)
            first = await provider._prepare_request_arguments(request)
            second = await provider._prepare_request_arguments(request)
            assert first == second
            assert first["input"][0]["output"][1]["file_id"] == "file-api-test"
            assert len(uploads) == 1
            assert request.model_dump() == before
            assert "Transport image: 100 x 75" in first["input"][0]["output"][0]["text"]
            # Different selected pixels require a new upload, not a stale source hash hit.
            request.items = [image_item(path, {"x": 0, "y": 0, "width": 200, "height": 150})]
            await provider._prepare_request_arguments(request)
            assert len(uploads) == 2


@pytest.mark.asyncio
async def test_other_models_and_disabled_reuse_stay_inline(tmp_path: Path) -> None:
    path = tmp_path / "small.png"
    path.write_bytes(image_bytes((8, 6)))
    for model, enabled in [("deepseek-v4-pro", True), ("deepseek-flash", False)]:
        provider = DeepSeekResponsesProvider(
            "unused", client=cast(AsyncOpenAI, object()), image_file_reuse=enabled
        )
        payload = await provider._prepare_request_arguments(
            ModelRequest(model=model, instructions="test", items=[image_item(path)])
        )
        assert "image_url" in payload["input"][0]["output"][1]


@pytest.mark.asyncio
async def test_upload_uses_existing_gateway_deadline(tmp_path: Path) -> None:
    path = tmp_path / "small.png"
    path.write_bytes(image_bytes((8, 6)))
    cancelled = asyncio.Event()

    async def blocked_upload(**kwargs: Any) -> Any:
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    client = SimpleNamespace(files=SimpleNamespace(create=blocked_upload))
    provider = DeepSeekResponsesProvider("unused", client=cast(AsyncOpenAI, client))
    gateway = ModelGateway(provider, ModelGatewayOptions(max_attempts=1, timeout_seconds=0.1))
    with pytest.raises(ModelProviderError):
        async with asyncio.timeout(2):
            async for _ in gateway.stream(
                ModelRequest(
                    model="deepseek-flash",
                    instructions="test",
                    items=[image_item(path)],
                )
            ):
                pass
    assert cancelled.is_set()
    assert provider._image_files is not None
    assert not provider._image_files._entries


def test_shared_scaling_for_responses_and_chat_and_settings(tmp_path: Path) -> None:
    path = tmp_path / "large.png"
    path.write_bytes(image_bytes((800, 400)))
    request = ModelRequest(model="test", instructions="test", items=[image_item(path)])
    for provider in [
        OpenAIResponsesProvider(cast(AsyncOpenAI, object()), image_max_dimension=100),
        VolcengineResponsesProvider(
            "unused", client=cast(AsyncOpenAI, object()), image_max_dimension=100
        ),
    ]:
        payload = provider._request_arguments(request)
        assert "Transport image: 100 x 50" in payload["input"][0]["output"][0]["text"]
    chat = OpenAICompatibleChatProvider(
        base_url="https://offline.invalid", supports_image_input=True, image_max_dimension=100
    )
    assert "Transport image: 100 x 50" in chat._request_arguments(request)["messages"][1]["content"]
    settings = Settings(
        provider="deepseek",
        deepseek_api_key="offline",
        model_image_max_dimension=123,
        model_image_file_reuse=False,
    )
    built = build_provider(settings)
    assert isinstance(built, DeepSeekResponsesProvider)
    assert built._image_max_dimension == 123
    assert built._image_files is None


def test_catalog_official_deepseek_keeps_native_image_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "models.json"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "deepseek": {
                        "api": "openai-responses",
                        "baseUrl": "https://api.deepseek.com/",
                        "apiKey": "offline",
                        "models": [
                            {
                                "id": "my-flash",
                                "apiModel": "deepseek-flash",
                                "input": ["text", "image"],
                            }
                        ],
                    }
                }
            }
        )
    )
    monkeypatch.setattr("my_agent.composition.model_catalog.models_file", lambda: path)
    provider = build_provider(Settings(provider="deepseek", model="my-flash"))
    assert isinstance(provider, DeepSeekResponsesProvider)
    assert provider._image_files is not None
    arguments = provider._request_arguments(
        ModelRequest(model="my-flash", instructions="test", items=[])
    )
    assert arguments["model"] == "deepseek-flash"
    # A user-provided gateway URL retains its generic adapter and endpoint.
    data = json.loads(path.read_text())
    data["providers"]["deepseek"]["baseUrl"] = "https://offline.invalid/v1"
    path.write_text(json.dumps(data))
    assert type(build_provider(Settings(provider="deepseek"))) is OpenAIResponsesProvider
