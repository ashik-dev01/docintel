"""Content-addressed file storage.

Files are stored as `<sha256[:2]>/<sha256>.<ext>` - the original filename is never
used on disk (no path traversal, no collisions) and identical uploads share one copy.
The interface is small on purpose so it can be swapped for S3 / R2 / MinIO."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .config import get_settings

SAFE_EXT = {"pdf": ".pdf", "image": "", "xlsx": ".xlsx", "xls": ".xls", "csv": ".csv"}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LocalStorage:
    def __init__(self, root: Path | None = None):
        self.root = (root or get_settings().storage_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, data: bytes, digest: str, ext: str) -> str:
        rel = Path(digest[:2]) / f"{digest}{ext}"
        path = self.root / rel
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)  # atomic on the same filesystem
        return str(rel)

    def path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if self.root not in p.parents:
            raise ValueError("Invalid storage path")
        return p

    def read(self, rel: str) -> bytes:
        return self.path(rel).read_bytes()


def get_storage() -> LocalStorage:
    return LocalStorage()
