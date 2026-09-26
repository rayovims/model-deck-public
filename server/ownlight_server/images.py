"""Validated inline images for owner chat only; never fetch image URLs."""
import base64
import binascii
import io
import re
import warnings
from PIL import Image, UnidentifiedImageError
from .store import Conflict

MAX_IMAGE_BYTES = 1024 * 1024
MAX_IMAGES = 4


def validate_images(images):
    if images is None: return []
    if not isinstance(images, list) or len(images) > MAX_IMAGES: raise Conflict("Attach up to four images.")
    result = []
    for image in images:
        if not isinstance(image, dict) or set(image) - {"name", "dataUrl"}: raise Conflict("Attach an image file.")
        name, value = image.get("name", "Image"), image.get("dataUrl")
        if not isinstance(name, str) or not 1 <= len(name) <= 160 or not isinstance(value, str) or len(value) > MAX_IMAGE_BYTES * 4 // 3 + 100:
            raise Conflict("Each image must be at most 1 MB.")
        match = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", value)
        if not match: raise Conflict("Use a PNG, JPEG, or WebP image file.")
        try:
            raw = base64.b64decode(match[2], validate=True)
            if len(raw) > MAX_IMAGE_BYTES: raise ValueError()
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(raw)) as im:
                    if im.format != match[1].upper() or im.width * im.height > 16_000_000 or getattr(im, "n_frames", 1) != 1: raise ValueError()
                    im.verify()
            result.append({"name": name, "dataUrl": value})
        except (ValueError, OSError, binascii.Error, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise Conflict("This image could not be read. Use a still image up to 16 megapixels and 1 MB.")
    return result


def image_content(text, images):
    if not images: return text
    return [{"type": "text", "text": text}] + [{"type": "image_url", "image_url": {"url": image["dataUrl"]}} for image in images]
