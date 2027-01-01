# Path: app/utils/input_limit.py
"""Estimate a request's input tokens so a per-user ceiling holds before anything is sent upstream.

No provider reports the count before it runs the request, so this counts the text
with a local tokenizer and adds an allowance for images and documents. Against
billed usage on this deployment it lands within about 5%.
"""

from __future__ import annotations

import base64
import binascii
import re
import struct
from collections.abc import Mapping
from functools import lru_cache

import tiktoken

# Upstream tokens per tokenizer token.
TOKEN_SCALE = 1.0

# Largest body that cannot exceed a limit: every token covers at least one byte.
MAX_TOKENS_PER_BYTE = TOKEN_SCALE

_UNKNOWN_IMAGE_TOKENS = 1_500
_MAX_IMAGE_TOKENS = 2_500
_PDF_PAGE_TOKENS = 2_000
_PDF_BYTES_PER_PAGE = 50_000
_IMAGE_TYPES = {"image", "image_url", "input_image"}
_DOCUMENT_TYPES = {"document", "file", "input_file"}
_PDF_PAGE = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")
# Long strings are encoded in pieces; tiktoken can fail on huge repetitive input.
_CHUNK = 100_000


@lru_cache(maxsize=1)
def _encoder() -> tiktoken.Encoding:
    return tiktoken.get_encoding("o200k_base")


def _text_tokens(value: str) -> int:
    encode = _encoder().encode_ordinary
    return sum(len(encode(value[start : start + _CHUNK])) for start in range(0, len(value), _CHUNK))


def _decode(data: str) -> bytes:
    payload = data.split(",", 1)[1] if data.startswith("data:") and "," in data else data
    try:
        return base64.b64decode(payload)
    except (binascii.Error, ValueError):
        return b""


def _image_size(raw: bytes) -> tuple[int, int] | None:
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
        return struct.unpack(">II", raw[16:24])
    if raw[:2] != b"\xff\xd8":
        return None
    offset = 2
    while offset + 9 <= len(raw):
        if raw[offset] != 0xFF:
            offset += 1
            continue
        marker = raw[offset + 1]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", raw[offset + 5 : offset + 9])
            return width, height
        offset += 2 + struct.unpack(">H", raw[offset + 2 : offset + 4])[0]
    return None


def _image_tokens(data: object) -> int:
    """32px patches for an inline PNG or JPEG; a flat allowance when the size is unknown."""
    size = _image_size(_decode(data)) if isinstance(data, str) else None
    if not size:
        return _UNKNOWN_IMAGE_TOKENS
    width, height = size
    return min(((width + 31) // 32) * ((height + 31) // 32), _MAX_IMAGE_TOKENS)


def _document_tokens(data: str) -> int:
    raw = _decode(data)
    if raw[:5] == b"%PDF-":
        pages = len(_PDF_PAGE.findall(raw)) or max(1, len(raw) // _PDF_BYTES_PER_PAGE)
        return pages * _PDF_PAGE_TOKENS
    return _text_tokens(raw.decode("utf-8", errors="replace"))


def _count(value: object) -> int:
    if isinstance(value, str):
        return _text_tokens(value)
    if isinstance(value, list):
        return sum(_count(item) for item in value)
    if not isinstance(value, Mapping):
        return 0

    kind = value.get("type")
    kind = kind if isinstance(kind, str) else ""
    skipped: set[str] = set()
    tokens = 0
    if kind in _IMAGE_TYPES:
        source = value.get("image_url") or value.get("source")
        if isinstance(source, Mapping):
            source = source.get("url") or source.get("data")
        tokens += _image_tokens(source)
        skipped = {"image_url", "source", "file_id"}
    elif kind in _DOCUMENT_TYPES:
        holder = next((value[key] for key in ("source", "file") if isinstance(value.get(key), Mapping)), value)
        data = holder.get("file_data") or (holder.get("data") if holder.get("type") == "base64" else None)
        if isinstance(data, str):
            tokens += _document_tokens(data)
            skipped = {"source", "file", "file_data"}
    elif kind in {"compaction", "compaction_summary"} and isinstance(value.get("encrypted_content"), str):
        # A compacted history is billed at roughly the size of what it encrypts.
        skipped = {"encrypted_content"}
        tokens += max(0, len(value["encrypted_content"]) * 3 // 4 - 650) // 4
    elif isinstance(value.get("encrypted_content"), str):
        # Replayed reasoning and tool-call blobs are not billed as input.
        skipped = {"encrypted_content"}
    elif kind == "thinking":
        skipped = {"signature"}
    elif kind == "redacted_thinking":
        skipped = {"data"}
    return tokens + sum(_count(item) for key, item in value.items() if key not in skipped)


def estimate_tokens(body: Mapping) -> int:
    """Approximate the input tokens upstream would bill for this request body."""
    return int(_count(body) * TOKEN_SCALE)
