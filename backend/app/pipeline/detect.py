"""File-type detection from *content* (magic bytes), never from the extension alone.

A file called `invoice.pdf` that is really a ZIP is rejected, and a scanned image
uploaded as `.jpeg` / `.jpg` / `.JPG` is detected the same way."""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePath


class UnsupportedFileError(ValueError):
    """The upload is not one of the supported formats."""


class CorruptedFileError(ValueError):
    """The upload claims a supported format but cannot be read."""


@dataclass(frozen=True)
class FileKind:
    file_type: str  # pdf | image | xlsx | xls | csv
    mime_type: str
    subtype: str | None = None  # png / jpeg / tiff for images


SUPPORTED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".xlsx", ".xls", ".csv"}


def detect(data: bytes, filename: str) -> FileKind:
    if not data:
        raise CorruptedFileError("File is empty")
    head = data[:2048]
    ext = PurePath(filename).suffix.lower()

    if b"%PDF-" in head[:1024]:
        return FileKind("pdf", "application/pdf")
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileKind("image", "image/png", "png")
    if head.startswith(b"\xff\xd8\xff"):
        return FileKind("image", "image/jpeg", "jpeg")
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return FileKind("image", "image/tiff", "tiff")
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):  # OLE2 compound file (legacy .xls)
        return FileKind("xls", "application/vnd.ms-excel")
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(data)) as zf:
                names = set(zf.namelist())
        except zipfile.BadZipFile as exc:
            raise CorruptedFileError("Damaged ZIP container (xlsx)") from exc
        if "xl/workbook.xml" in names:
            return FileKind("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        raise UnsupportedFileError("ZIP archive is not an Excel workbook")

    if ext in {".csv", ".txt"} and _looks_like_text(head):
        return FileKind("csv", "text/csv")

    if ext in SUPPORTED_EXTENSIONS:
        # Extension says supported, content does not match -> damaged / mislabelled.
        raise CorruptedFileError(f"Content does not match a valid {ext} file")
    raise UnsupportedFileError(f"Unsupported file type: {ext or 'unknown'}")


def _looks_like_text(head: bytes) -> bool:
    if b"\x00" in head:
        return False
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            head.decode(enc)
            return True
        except UnicodeDecodeError:
            continue
    return False
