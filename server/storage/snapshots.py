"""Bounded screenshot input. No paths or client supplied image formats are trusted."""
import base64
import binascii
import io
import math
import uuid
import warnings

from PIL import Image, UnidentifiedImageError

MAX_IMAGE_BYTES = 512 * 1024
MAX_THUMBNAIL_BYTES = 96 * 1024
MAX_MEETING_BYTES = 64 * 1024 * 1024
MAX_SNAPSHOTS = 200
MAX_PIXELS = 4096 * 4096


def jpeg_bytes(encoded, limit, expected=None):
    # Reject before base64 allocates; Pillow checks headers before pixel allocation.
    if not isinstance(encoded, str) or not encoded or len(encoded) > 4 * ((limit + 2) // 3):
        raise ValueError('image size')
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > limit or not raw.startswith(b'\xff\xd8') or not raw.endswith(b'\xff\xd9'):
            raise ValueError('JPEG required')
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format != 'JPEG' or image.width > 4096 or image.height > 4096 or image.width * image.height > MAX_PIXELS:
                    raise ValueError('image dimensions')
                if expected and image.size != expected:
                    raise ValueError('image dimensions mismatch')
                image.verify()
            with Image.open(io.BytesIO(raw)) as image:
                image.load()  # verify alone does not validate compressed image data.
    except (binascii.Error, OSError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ValueError('invalid JPEG') from error
    return raw


def validate_snapshot(value):
    if not isinstance(value, dict):
        raise ValueError('snapshot required')
    capture_id = value.get('capture_id')
    if not isinstance(capture_id, str) or len(capture_id) > 36:
        raise ValueError('capture identity')
    try:
        uuid.UUID(capture_id)
    except (ValueError, AttributeError) as error:
        raise ValueError('capture identity') from error
    captured = value.get('captured_at')
    elapsed = value.get('elapsed_ms')
    if type(captured) not in (int, float) or not math.isfinite(captured) or not 0 < captured < 1e12:
        raise ValueError('capture time')
    if type(elapsed) is not int or not 0 <= elapsed <= 7 * 24 * 3600 * 1000:
        raise ValueError('elapsed time')
    for key, maximum in (('app_name', 128), ('window_title', 512), ('ocr_text', 20000)):
        if not isinstance(value.get(key), str) or len(value[key]) > maximum:
            raise ValueError('metadata size')
    width, height = value.get('width'), value.get('height')
    if type(width) is not int or type(height) is not int or not (1 <= width <= 4096 and 1 <= height <= 4096):
        raise ValueError('image dimensions')
    image = jpeg_bytes(value.get('jpeg_base64'), MAX_IMAGE_BYTES, (width, height))
    thumb = jpeg_bytes(value.get('thumbnail_base64'), MAX_THUMBNAIL_BYTES)
    return image, thumb
