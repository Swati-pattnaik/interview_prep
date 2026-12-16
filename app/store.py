"""Compression helpers: all long text (questions, rubrics, answers, feedback) is stored as zlib BLOBs."""
import zlib


def z(text: str | None) -> bytes | None:
    if text is None:
        return None
    return zlib.compress(text.encode("utf-8"), 9)


def unz(blob: bytes | None) -> str | None:
    if blob is None:
        return None
    return zlib.decompress(blob).decode("utf-8")
