"""The research journal: an append-only record of every analyst run and its predictions.

One JSON object per line. Entries are only ever appended, so no prediction can be edited after
the fact. Each entry has two times: `time`, when its run started (the moment its prices and news
describe), and `written`, when it was appended. A run can take many minutes, so anything acting on
the journal (the news trader) must go by `written`: that is when a prediction could first be seen,
live or in a replay. Entries from before `written` was recorded fall back to `time`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_JOURNAL = "data/research/journal.jsonl"
DAY_MS = 86_400_000


def append_entry(path: str | os.PathLike, entry: dict[str, Any]) -> None:
    """Append one entry (with "time" in ms) as a line, creating the file and folder if needed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, allow_nan=False, separators=(",", ":"))
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()
        os.fsync(f.fileno())


def read_entries(path: str | os.PathLike) -> list[dict[str, Any]]:
    """All entries, oldest first. Missing file: []. A malformed or partly written line is skipped."""
    path = Path(path)
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and isinstance(entry.get("time"), int):
                out.append(entry)
    return sorted(out, key=lambda e: e["time"])


def predictions(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every prediction, oldest first, each with its entry's time (`made`), when it was written
    (`visible`; `made` for entries older than that field) and expiry (`expires`, from `made`)."""
    out = []
    for e in entries:
        written = e.get("written")
        visible = written if isinstance(written, int) and written >= e["time"] else e["time"]
        for i, p in enumerate(e.get("predictions") or []):
            out.append({**p, "id": f"{e['time']}-{i}", "made": e["time"], "visible": visible,
                        "expires": e["time"] + int(p["horizon_days"] * DAY_MS)})
    return out
