"""Images in chat messages: owner chat's are validated inline, an agent's are fitted to its model. Never fetch image URLs."""
import base64
import binascii
import io
import re
import warnings
from PIL import Image, UnidentifiedImageError
from .store import Conflict

MAX_IMAGE_BYTES = 1024 * 1024
MAX_IMAGES = 4
# For the model to read: agents that check their own screenshots reported visual checks of pictures they never got.
NOT_SEEN = '[An image was here, left out because this model cannot read images. Say that you have not seen it.]'


def fit_images(messages, vision, limit=None):
    """Turns the images a model cannot take into text: every one without vision, else all but the newest `limit`. A
    backend refuses a whole request over them, and an agent's history keeps every screenshot it ever read."""
    kept = 0
    for message in reversed(messages if isinstance(messages, list) else []):
        content = message.get('content') if isinstance(message, dict) else None
        for index in reversed(range(len(content) if isinstance(content, list) else 0)):
            if not isinstance(content[index], dict) or content[index].get('type') != 'image_url':
                continue
            if vision and (limit is None or kept < limit):
                kept += 1
            else:
                content[index] = {'type': 'text', 'text': f'[An earlier image, left out: this model reads at most {limit} per request.]' if vision else NOT_SEEN}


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
