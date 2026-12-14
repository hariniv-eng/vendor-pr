"""Upload checks: only real PDF / JPG / PNG files (checked by content, not just name)."""
from backend.config import MAX_UPLOAD_BYTES

_SIGNATURES = [
    (b"%PDF-", "application/pdf", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
]


class BadFile(ValueError):
    pass


def sniff(data: bytes) -> tuple[str, str]:
    """Return (mime, extension) or raise BadFile."""
    if not data:
        raise BadFile("The file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise BadFile(f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    for sig, mime, ext in _SIGNATURES:
        if data.startswith(sig):
            return mime, ext
    raise BadFile("Only PDF, JPG and PNG files are accepted.")
