"""Small provider-instance cache of expiring remote image references, not history."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast


@dataclass(frozen=True, slots=True)
class UploadedImage:
    file_id: str
    expires_at: float


class ImageFileCache:
    """One client/account owns this cache; never persist keys, files or remote IDs globally."""

    def __init__(self, *, max_entries: int = 128, clock: Callable[[], float] = time.time) -> None:
        if max_entries < 1:
            raise ValueError("Image file cache capacity must be positive.")
        self._entries: OrderedDict[str, UploadedImage] = OrderedDict()
        self._lock = asyncio.Lock()
        self._clock = clock
        self._max_entries = max_entries

    async def replace_inline_images(
        self,
        arguments: dict[str, Any],
        upload: Callable[[bytes, str], Awaitable[UploadedImage]],
    ) -> None:
        """Modify only newly assembled request payloads; preserve order and image/text pairing."""
        for item in arguments.get("input", []):
            for field in ("content", "output"):
                parts = item.get(field)
                if not isinstance(parts, list):
                    continue
                for raw_part in cast(list[object], parts):
                    if not isinstance(raw_part, dict):
                        continue
                    part = cast(dict[str, Any], raw_part)
                    if part.get("type") != "input_image":
                        continue
                    url = part.get("image_url", "")
                    if not isinstance(url, str) or not url.startswith("data:image/"):
                        continue
                    header, encoded = url.split(",", 1)
                    if not header.endswith(";base64"):
                        raise ValueError("Expected a Base64 image data URL.")
                    raw = base64.b64decode(encoded, validate=True)
                    media_type = header[5:].split(";", 1)[0]
                    key = hashlib.sha256(media_type.encode() + b"\0" + raw).hexdigest()
                    async with self._lock:
                        now = self._clock()
                        # Purge expired entries as well as enforcing a fixed capacity.
                        for old_key in list(self._entries):
                            if self._entries[old_key].expires_at <= now + 60:
                                del self._entries[old_key]
                        entry = self._entries.get(key)
                        if entry is None:
                            entry = await upload(raw, media_type)
                            if not entry.file_id or entry.expires_at <= self._clock() + 60:
                                raise ValueError("Uploaded image has no usable ID or lifetime.")
                            self._entries[key] = entry
                            while len(self._entries) > self._max_entries:
                                self._entries.popitem(last=False)
                        self._entries.move_to_end(key)
                    # image_url and file_id are mutually exclusive on the wire.
                    del part["image_url"]
                    part["file_id"] = entry.file_id
