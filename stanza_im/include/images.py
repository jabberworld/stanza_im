"""Shared image-byte validation for cached avatars and media thumbnails."""
from __future__ import annotations

import logging
import os

from PyQt6 import QtGui

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 8 * 1024 * 1024
_INVALID_PATHS: set[str] = set()
_INVALID_LOGGED: set[str] = set()


def valid_image_bytes(raw: bytes, max_bytes: int = MAX_IMAGE_BYTES) -> bool:
    """Return True when *raw* is a complete, decodable image."""
    raw = bytes(raw or b"")
    if not raw or len(raw) > int(max_bytes or 0):
        return False
    try:
        image = QtGui.QImage()
        return bool(image.loadFromData(raw)) and not image.isNull()
    except Exception:
        return False


def forget_invalid(path: str) -> None:
    _INVALID_PATHS.discard(str(path or ""))


def clear_invalid() -> None:
    _INVALID_PATHS.clear()
    _INVALID_LOGGED.clear()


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
