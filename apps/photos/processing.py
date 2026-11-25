"""Turn a phone photo into the slideshow's display copy.

HEIC (iPhones), JPEG, PNG and WebP go in; a WebP no larger than
PHOTO_MAX_EDGE on its long side comes out, turned the right way up, with no
EXIF (so no GPS, no camera details). The original is dropped.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from django.conf import settings
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()

# 12 MP phone photos are fine; a crafted 100k x 100k PNG is not.
Image.MAX_IMAGE_PIXELS = 64_000_000
ACCEPTED_FORMATS = {"JPEG", "PNG", "WEBP", "HEIF", "MPO"}
WEBP_QUALITY = 82


class NotAPhoto(Exception):
    pass


@dataclass
class DisplayCopy:
    data: bytes
    width: int
    height: int
    content_type: str = "image/webp"


def display_copy(fileobj, max_edge: int | None = None) -> DisplayCopy:
    max_edge = max_edge or settings.PHOTO_MAX_EDGE
    try:
        with Image.open(fileobj) as img:
            if img.format not in ACCEPTED_FORMATS:
                raise NotAPhoto(f"{img.format or 'That'} isn't a photo format vHub takes.")
            # JPEG can decode at 1/2, 1/4 or 1/8 size straight away, which saves
            # most of the memory and time for a 12 MP photo.
            if img.format in ("JPEG", "MPO"):
                img.draft("RGB", (max_edge, max_edge))
            img = ImageOps.exif_transpose(img)
            img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            out = io.BytesIO()
            # No exif= and no icc_profile: nothing from the camera survives.
            img.save(out, "WEBP", quality=WEBP_QUALITY, method=4)
            return DisplayCopy(out.getvalue(), img.width, img.height)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise NotAPhoto("That file isn't a photo vHub can read.") from exc
