"""Prepare transport pixels without changing source files or history references."""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image

DEFAULT_IMAGE_MAX_DIMENSION = 2000
_MAX_PIXELS = 25_000_000


@dataclass(frozen=True, slots=True)
class PreparedImage:
    data: bytes
    media_type: str
    width: int
    height: int
    note: str


def prepare_image(
    raw: bytes,
    media_type: str,
    source_width: int,
    source_height: int,
    region: tuple[int, int, int, int] | None = None,
    *,
    max_dimension: int = DEFAULT_IMAGE_MAX_DIMENSION,
) -> PreparedImage:
    """Crop source pixels first, then downscale; region remains in source coordinates."""
    if max_dimension < 1:
        raise ValueError("Image max dimension must be positive.")
    with Image.open(io.BytesIO(raw)) as source:
        if source.size != (source_width, source_height):
            raise ValueError("Image dimensions changed.")
        if source_width * source_height > _MAX_PIXELS:
            raise ValueError("Image exceeds 25 million pixel limit.")
        orientation = source.getexif().get(274, 1)
        x, y, width, height = region or (0, 0, source_width, source_height)
        if x < 0 or y < 0 or width < 1 or height < 1:
            raise ValueError("Invalid image region.")
        if x + width > source_width or y + height > source_height:
            raise ValueError("Image region exceeds image bounds.")
        image = source.crop((x, y, x + width, y + height)) if region else source.copy()
        if max(image.size) > max_dimension:
            image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
        displayed_width, displayed_height = image.size
        # Keep the existing stored-pixel coordinate contract. Do not auto-rotate.
        # Re-encoding strips EXIF direction so it cannot rotate the payload a second time.
        if region or image.size != source.size or orientation != 1:
            image.info.clear()
            output = io.BytesIO()
            if region:
                media_type = "image/png"  # Preserve the existing lossless crop contract.
            if media_type == "image/jpeg":
                image.convert("RGB").save(output, format="JPEG", quality=90)
            elif media_type == "image/webp":
                image.save(output, format="WEBP", lossless=True)
            else:
                image.save(output, format="PNG")
                media_type = "image/png"
            raw = output.getvalue()
        note = (
            f"Source image: {source_width} x {source_height} pixels. "
            f"Displayed region: x={x}, y={y}, width={width}, height={height}. "
            f"Transport image: {displayed_width} x {displayed_height} pixels. "
            "Coordinates use stored source pixels (origin at top left, x right, y down). "
            f"Map transport coordinates to source: source_x = {x} + "
            f"transport_x * {width}/{displayed_width}; source_y = {y} + "
            f"transport_y * {height}/{displayed_height}. "
            "Use source coordinates for view_image region and commands opening the source file. "
            "Do not scale coordinates twice if they already refer to the source."
        )
        if orientation != 1:
            note += f" EXIF orientation {orientation} is not applied; pixels are not rotated."
        return PreparedImage(raw, media_type, displayed_width, displayed_height, note)
