"""What changed and why, kept in SQLite."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

KEEP = 5000
KEEP_PPM_DAYS = 30


class Events:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        # Fewer writes and syncs to the SD card; a crash can lose only the last moments.
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS events "
            "(id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS ppm "
            "(ts REAL NOT NULL, dev INTEGER NOT NULL, error REAL NOT NULL, "
            "correction INTEGER NOT NULL, source TEXT NOT NULL, channels INTEGER NOT NULL)"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS ppm_ts ON ppm (dev, ts)")

    def add(self, kind: str, **data: Any) -> None:
        with self.db:
            row = self.db.execute(
                "INSERT INTO events (ts, kind, data) VALUES (?, ?, ?)",
                (time.time(), kind, json.dumps(data)),
            )
            self.db.execute("DELETE FROM events WHERE id <= ?", ((row.lastrowid or 0) - KEEP,))

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT ts, kind, data FROM events ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [{"ts": ts, "kind": kind, **json.loads(data)} for ts, kind, data in rows]

    def add_ppm(
        self, ts: float, dev: int, error: float, correction: int, source: str, channels: int
    ) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO ppm VALUES (?, ?, ?, ?, ?, ?)",
                (ts, dev, round(error, 2), correction, source, channels),
            )
            self.db.execute("DELETE FROM ppm WHERE ts < ?", (ts - KEEP_PPM_DAYS * 86400,))

    def ppm_history(self, dev: int, since: float) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT ts, error, correction, source, channels FROM ppm "
            "WHERE dev = ? AND ts >= ? ORDER BY ts",
            (dev, since),
        )
        return [
            {"ts": ts, "error_ppm": error, "correction_ppm": correction, "source": source,
             "channels": channels}
            for ts, error, correction, source, channels in rows
        ]  # fmt: skip

    def close(self) -> None:
        self.db.close()
