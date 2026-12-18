"""Airport frequency sets from OurAirports (public domain), kept in SQLite.

The image carries a copy built when it was made. Refresh downloads the current files
from OurAirports and builds a new copy in the data volume, which is used from then on.

    python -m airband_control.airports FOLDER OUT.db   # build from downloaded CSV files
"""

from __future__ import annotations

import asyncio
import csv
import os
import sqlite3
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

SOURCE = "https://davidmegginson.github.io/ourairports-data/"
FILES = ("airports.csv", "airport-frequencies.csv")
LOW_HZ, HIGH_HZ = 118_000_000, 137_000_000
STEP_HZ = 25_000 / 3

NAMES = {
    "TWR": "Tower",
    "GND": "Ground",
    "APP": "Approach",
    "DEP": "Departure",
    "ARR": "Arrival",
    "DIR": "Director",
    "RDR": "Radar",
    "CLD": "Delivery",
    "DEL": "Delivery",
    "ATIS": "ATIS",
    "AFIS": "AFIS",
    "CTAF": "CTAF",
    "UNIC": "Unicom",
    "CNTR": "Centre",
    "ACC": "Centre",
    "INFO": "Information",
    "FIS": "Information",
    "RDO": "Radio",
    "RADIO": "Radio",
    "A/G": "Air/Ground",
    "A/D": "Aerodrome",
    "AWOS": "AWOS",
    "ASOS": "ASOS",
    "VOLMET": "VOLMET",
    "OPS": "Operations",
}
# Broadcasts that never stop: unmuted they would hold the scan, muted they make a good
# reference for frequency correction and gain.
CONSTANT = {"ATIS", "AWOS", "ASOS", "VOLMET"}
COLOURS = {
    "TWR": "#0a84ff",
    "GND": "#30d158",
    "APP": "#bf5af2",
    "DEP": "#64d2ff",
    "ARR": "#bf5af2",
    "DIR": "#64d2ff",
    "CLD": "#ffd60a",
    "DEL": "#ffd60a",
}
OTHER_COLOUR = "#ff9f0a"
CONSTANT_COLOUR = "#8e8e93"
SIZE_RANK = {"large_airport": 0, "medium_airport": 1, "small_airport": 2}


def to_hz(mhz: str) -> int | None:
    """The frequency to tune, or None outside the airband.

    In 8.33 kHz areas a channel is named by a number that is not its frequency: within each
    25 kHz block the names .x05, .x10 and .x15 kHz mean +0, +8.33 and +16.67 kHz. Anything
    else is snapped to the 8.33 kHz raster, which includes the 25 kHz one.
    """
    khz = float(mhz) * 1000
    whole = round(khz)
    within = whole % 25
    if abs(khz - whole) < 1e-6 and within in (5, 10, 15):
        hz = (whole - within) * 1000 + (within - 5) * STEP_HZ / 5
    else:
        hz = round(khz * 1000 / STEP_HZ) * STEP_HZ
    tuned = round(hz)
    return tuned if LOW_HZ <= tuned <= HIGH_HZ else None


def build(folder: Path, out: Path) -> int:
    """Builds the database from the two CSV files; returns how many airports it holds."""
    airports: dict[str, dict[str, str]] = {}
    with open(folder / "airports.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["type"] != "closed":
                airports[row["ident"]] = row
    frequencies: list[tuple[str, str, str, int]] = []
    with open(folder / "airport-frequencies.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["airport_ident"] not in airports:
                continue
            try:
                hz = to_hz(row["frequency_mhz"])
            except ValueError:
                continue
            if hz is not None:
                kind = row["type"].strip().upper()
                frequencies.append((row["airport_ident"], kind, row["description"].strip(), hz))

    used = {ident for ident, *_ in frequencies}
    temporary = out.with_name(out.name + ".new")
    temporary.unlink(missing_ok=True)
    db = sqlite3.connect(temporary)
    try:
        db.executescript(
            """
            CREATE TABLE airports (ident TEXT PRIMARY KEY, name TEXT, city TEXT,
                country TEXT, iata TEXT, icao TEXT, rank INTEGER, search TEXT);
            CREATE TABLE frequencies (ident TEXT, type TEXT, description TEXT, freq_hz INTEGER);
            CREATE INDEX frequencies_ident ON frequencies (ident);
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            """
        )
        rows = []
        for ident in sorted(used):
            a = airports[ident]
            icao = a.get("icao_code") or a.get("gps_code") or ""
            words = [ident, a["iata_code"], icao, a["name"], a["municipality"]]
            rows.append(
                (ident, a["name"], a["municipality"], a["iso_country"], a["iata_code"], icao,
                 SIZE_RANK.get(a["type"], 3), " ".join(words).lower())
            )  # fmt: skip
        db.executemany("INSERT INTO airports VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        db.executemany("INSERT INTO frequencies VALUES (?, ?, ?, ?)", frequencies)
        db.execute("INSERT INTO meta VALUES ('built', ?)", (str(time.time()),))
        db.commit()
    finally:
        db.close()
    os.replace(temporary, out)
    return len(rows)


def download(folder: Path, source: str = SOURCE) -> None:
    """Fetches the two CSV files. Nothing about the user is sent."""
    for name in FILES:
        request = urllib.request.Request(source + name, headers={"User-Agent": "AirbandStudio"})
        with urllib.request.urlopen(request, timeout=120) as reply, open(folder / name, "wb") as f:
            while chunk := reply.read(1 << 16):
                f.write(chunk)


def label(ident: str, kind: str, description: str) -> str:
    """The description when it says more than the type, else the airport and the type."""
    name = NAMES.get(kind, kind.title())
    said = description.strip()
    if not said or said.upper() in (kind, name.upper()):
        said = f"{ident} {name}"
    clean = "".join(ch for ch in said if ch not in '"\\' and ord(ch) >= 32)
    return clean[:40].strip()


class Airports:
    """The bundled database, or the refreshed one in the data volume once there is one."""

    def __init__(self, data_dir: Path, bundled: Path | None, source: str = SOURCE) -> None:
        self.local = data_dir / "airports.db"
        self.bundled = bundled
        self.source = source
        self.lock = asyncio.Lock()

    def path(self) -> Path | None:
        if self.local.exists():
            return self.local
        if self.bundled and self.bundled.exists():
            return self.bundled
        return None

    def connect(self) -> sqlite3.Connection | None:
        path = self.path()
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True) if path else None

    def status(self) -> dict[str, Any]:
        db = self.connect()
        if db is None:
            return {"airports": 0, "built": None, "refreshed": False}
        with db:
            count = db.execute("SELECT count(*) FROM airports").fetchone()[0]
            built = db.execute("SELECT value FROM meta WHERE key = 'built'").fetchone()
        db.close()
        return {
            "airports": count,
            "built": float(built[0]) if built else None,
            "refreshed": self.path() == self.local,
        }

    def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        text = query.strip().lower()
        db = self.connect()
        if len(text) < 2 or db is None:
            return []
        pattern = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with db:
            rows = db.execute(
                """
                SELECT a.ident, a.name, a.city, a.country, a.iata, a.icao,
                       (SELECT count(*) FROM frequencies f WHERE f.ident = a.ident)
                FROM airports a WHERE a.search LIKE ? ESCAPE '\\'
                ORDER BY (lower(a.ident) = ? OR lower(a.iata) = ? OR lower(a.icao) = ?) DESC,
                         a.rank, a.name
                LIMIT ?
                """,
                (pattern, text, text, text, limit),
            ).fetchall()
        db.close()
        keys = ("ident", "name", "city", "country", "iata", "icao", "frequencies")
        return [dict(zip(keys, row, strict=True)) for row in rows]

    def frequencies(self, ident: str) -> list[dict[str, Any]] | None:
        """Channels ready to add, one per frequency, or None for an unknown airport."""
        db = self.connect()
        if db is None:
            return None
        with db:
            known = db.execute("SELECT 1 FROM airports WHERE ident = ?", (ident,)).fetchone()
            rows = db.execute(
                "SELECT type, description, freq_hz FROM frequencies WHERE ident = ? "
                "ORDER BY freq_hz",
                (ident,),
            ).fetchall()
        db.close()
        if not known:
            return None
        channels: list[dict[str, Any]] = []
        seen_hz: set[int] = set()
        seen_labels: dict[str, int] = {}
        for kind, description, hz in rows:
            if hz in seen_hz:
                continue
            seen_hz.add(hz)
            name = label(ident, kind, description)
            seen_labels[name] = seen_labels.get(name, 0) + 1
            if seen_labels[name] > 1:
                name = f"{name[:36]} {seen_labels[name]}"
            constant = kind in CONSTANT or "atis" in description.lower()
            channels.append(
                {
                    "freq_hz": hz,
                    "label": name,
                    "type": kind,
                    "colour": CONSTANT_COLOUR if constant else COLOURS.get(kind, OTHER_COLOUR),
                    "group": ident,
                    "mute": constant,
                }
            )
        return channels

    async def refresh(self) -> dict[str, Any]:
        async with self.lock:
            await asyncio.to_thread(self._refresh)
        return self.status()

    def _refresh(self) -> None:
        self.local.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.local.parent) as folder:
            download(Path(folder), self.source)
            build(Path(folder), self.local)


if __name__ == "__main__":
    print(f"{build(Path(sys.argv[1]), Path(sys.argv[2]))} airports with airband frequencies")
