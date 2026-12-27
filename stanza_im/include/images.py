"""Shared image-byte validation for cached avatars and media thumbnails."""
from __future__ import annotations

import logging
import os
import struct
import zlib

from PyQt6 import QtGui

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 8 * 1024 * 1024
_INVALID_PATHS: set[str] = set()
_INVALID_LOGGED: set[str] = set()
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _png_iccp_valid(data: bytes) -> bool:
    """Validate the compressed profile in an iCCP chunk."""
    end = data.find(b"\x00")
    if end < 1 or end + 2 > len(data) or data[end + 1] != 0:
        return False
    try:
        zlib.decompress(data[end + 2:])
    except zlib.error:
        return False
    return True


def _png_valid(raw: bytes) -> bool:
    """Strict PNG structural check, including the compressed image data.

    Qt's PNG decoder can return a non-null QImage for a truncated/corrupt IDAT
    stream (it reports the damage only through libpng warnings).  Parsing the
    chunks here catches that case before the bytes reach QML or QPixmap.
    """
    if not raw.startswith(_PNG_SIGNATURE):
        return False
    pos = len(_PNG_SIGNATURE)
    saw_ihdr = saw_idat = saw_iend = False
    width = height = bit_depth = color_type = interlace = 0
    idat: list[bytes] = []
    while pos + 12 <= len(raw):
        length = int.from_bytes(raw[pos:pos + 4], "big")
        kind = raw[pos + 4:pos + 8]
        end = pos + 12 + length
        if end > len(raw):
            return False
        data = raw[pos + 8:pos + 8 + length]
        crc = int.from_bytes(raw[pos + 8 + length:end], "big")
        if (zlib.crc32(kind + data) & 0xFFFFFFFF) != crc:
            return False
        if kind == b"IHDR":
            if saw_ihdr or length != 13:
                return False
            (width, height, bit_depth, color_type,
             compression, filter_method, interlace) = struct.unpack(
                ">IIBBBBB", data)
            if not (0 < width <= 0x7FFFFFFF and 0 < height <= 0x7FFFFFFF):
                return False
            if bit_depth not in (1, 2, 4, 8, 16):
                return False
            if color_type not in _PNG_CHANNELS:
                return False
            if compression != 0 or filter_method != 0 or interlace not in (0, 1):
                return False
            if color_type == 3 and bit_depth not in (1, 2, 4, 8):
                return False
            if color_type in (2, 4, 6) and bit_depth not in (8, 16):
                return False
            saw_ihdr = True
        elif kind == b"IDAT":
            if not saw_ihdr:
                return False
            saw_idat = True
            idat.append(data)
        elif kind == b"iCCP":
            if not _png_iccp_valid(data):
                return False
        elif kind == b"IEND":
            if length != 0:
                return False
            saw_iend = True
            break
        pos = end
    if not (saw_ihdr and saw_idat and saw_iend):
        return False
    try:
        pixels = zlib.decompress(b"".join(idat))
    except zlib.error:
        return False
    if interlace == 0:
        row_bytes = (width * _PNG_CHANNELS[color_type] * bit_depth + 7) // 8
        row_size = row_bytes + 1
        if len(pixels) != height * row_size:
            return False
        for y in range(height):
            if pixels[y * row_size] > 4:
                return False
    elif not pixels:
        return False
    return True


def is_webp_bytes(raw: bytes) -> bool:
    """Return True for a RIFF/WEBP image container."""
    raw = bytes(raw or b"")
    return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"


def _decode_webp_pyav(raw: bytes, max_pixels: int = 0):
    """Decode a WebP image (first frame) through PyAV when Qt cannot."""
    try:
        import io
        import av
    except Exception:  # noqa: BLE001 - optional calls extra
        return None
    container = None
    try:
        container = av.open(io.BytesIO(raw))
        stream = next((item for item in container.streams
                       if item.type == "video"), None)
        if stream is None:
            return None
        width = int(getattr(stream, "width", 0) or 0)
        height = int(getattr(stream, "height", 0) or 0)
        if (max_pixels and width > 0 and height > 0
                and width * height > int(max_pixels)):
            return None
        frame = next(container.decode(stream), None)
        if frame is None:
            return None
        rgb = frame.to_rgb()
        plane = rgb.planes[0]
        pixels = bytes(plane)
        image = QtGui.QImage(
            pixels, rgb.width, rgb.height, plane.line_size,
            QtGui.QImage.Format.Format_RGB888).copy()
        if image.isNull():
            return None
        logger.debug("IMAGE[webp-fallback] PyAV decoded %dx%d bytes=%d",
                     image.width(), image.height(), len(raw))
        return image
    except Exception as exc:  # noqa: BLE001 - fallback is best effort
        logger.debug("IMAGE[webp-fallback] PyAV failed: %s", exc)
        return None
    finally:
        if container is not None:
            try:
                container.close()
            except Exception:  # noqa: BLE001
                pass


def decode_image_bytes(raw: bytes, max_pixels: int = 0):
    """Decode image bytes with Qt, falling back to PyAV for WebP."""
    raw = bytes(raw or b"")
    if not raw:
        return QtGui.QImage()
    try:
        image = QtGui.QImage()
        if image.loadFromData(raw) and not image.isNull():
            return image
    except Exception:  # noqa: BLE001 - corrupt image data
        pass
    if is_webp_bytes(raw):
        decoded = _decode_webp_pyav(raw, max_pixels=max_pixels)
        if decoded is not None:
            return decoded
    return QtGui.QImage()


def valid_image_bytes(raw: bytes, max_bytes: int = MAX_IMAGE_BYTES) -> bool:
    """Return True when *raw* is a complete, decodable image."""
    raw = bytes(raw or b"")
    if not raw or len(raw) > int(max_bytes or 0):
        return False
    if raw.startswith(_PNG_SIGNATURE) and not _png_valid(raw):
        return False
    try:
        image = decode_image_bytes(raw)
        return not image.isNull()
    except Exception:
        return False


def forget_invalid(path: str) -> None:
    _INVALID_PATHS.discard(str(path or ""))


def clear_invalid() -> None:
    _INVALID_PATHS.clear()
    _INVALID_LOGGED.clear()


def image_file_size(path: str) -> tuple[int, int]:
    """Return the header-declared ``(width, height)`` without decoding.

    ``QImageReader.size()`` is cheap enough for media rows and uploads: it
    reads only the image header (PNG/JPEG/WebP/…), unlike loading the full
    frame.  EXIF orientation is applied when the reader supports it.
    """
    path = str(path or "")
    if not path:
        return (0, 0)
    try:
        reader = QtGui.QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isValid() and size.width() > 0 and size.height() > 0:
            return (int(size.width()), int(size.height()))
    except Exception:  # noqa: BLE001 - dimensions are optional metadata
        pass
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
            if is_webp_bytes(head):
                raw = head + fh.read(MAX_IMAGE_BYTES - len(head) + 1)
                if len(raw) <= MAX_IMAGE_BYTES:
                    image = decode_image_bytes(raw)
                    if not image.isNull():
                        return (int(image.width()), int(image.height()))
    except Exception:  # noqa: BLE001 - dimensions are optional metadata
        pass
    return (0, 0)


def valid_image_file(path: str) -> bool:
    """Validate an image file; remove and remember a corrupt one."""
    path = str(path or "")
    if not path:
        return False
    if path in _INVALID_PATHS:
        return False
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return False
    if valid_image_bytes(raw):
        return True
    _INVALID_PATHS.add(path)
    try:
        os.remove(path)
    except OSError:
        pass
    if path not in _INVALID_LOGGED:
        _INVALID_LOGGED.add(path)
        logger.warning("IMAGE[invalid] removed corrupt image %s", path)
    return False
