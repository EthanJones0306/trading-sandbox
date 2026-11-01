"""On-disk cache of Claude replies, keyed by a hash of the exact request."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path


class ResponseCache:
    """Claude replies on disk, one JSON file per request hash. cache_dir=None disables it."""

    def __init__(self, directory: str | os.PathLike | None):
        self.directory = Path(directory) if directory is not None else None

    @staticmethod
    def key(request: dict) -> str:
        blob = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    def get(self, key: str) -> dict | None:
        if self.directory is None:
            return None
        try:
            record = json.loads((self.directory / f"{key}.json").read_text())
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        valid = (
            isinstance(record, dict)
            and isinstance(record.get("stop_reason"), str)
            and isinstance(record.get("text"), str)
        )
        return record if valid else None

    def put(self, key: str, record: dict) -> None:
        """Write atomically via a unique temp file, so concurrent runs can't clash."""
        if self.directory is None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=f".{key[:16]}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(record))
            os.replace(tmp, self.directory / f"{key}.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
