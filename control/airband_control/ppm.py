"""Follows the dongle's crystal error from the carriers it receives, and corrects it.

The engine reports, for every channel, how far the carrier lies from the channel's nominal
frequency (`offset_hz` in telemetry). With the correction `c` in force, the crystal's
own error `e` is `c - offset_ppm`: librtlsdr assumes a crystal of `1 + c/1e6` times nominal,
so a crystal that really is faster than that puts every signal lower. That figure does not
depend on the correction, so measurements taken before and after a change can be compared,
and a change that moved the figure is known to have done the wrong thing.

Every transmission heard well enough gives one reading: the median of its half-second
samples, cut into ten-second pieces so a station that never stops gives one every ten
seconds. A single transmitter has an error of its own, so without a fixed reference the
estimate is the median over recent transmissions from whoever was talking, with readings
far from that median left out. With a fixed reference (a station that never stops, such as
an ATIS) only its readings count.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Literal

from .events import Events

# Of the carrier-phase measurement: noise reads near 0.1. Speech-modulated AM measured on the
# real engine stays within 65 Hz (half a ppm) of the truth down to 0.5. There is no limit on
# the signal to noise figure: a station that never stops, such as an ATIS, raises the
# engine's noise estimate to its own level, so it reads about 0 dB however clear it is.
MIN_COHERENCE = 0.6
GAP_S = 1.5  # a pause this long ends a transmission
PIECE_S = 10.0  # a longer transmission gives one reading per piece this long
MIN_SAMPLES = 1  # of a reading, half a second apart: one is precise to a few hertz
KEEP_READINGS = 400
LOOK_BACK_S = {"reference": 600.0, "transmissions": 1800.0}
NEED_READINGS = {"reference": 3, "transmissions": 5}
PER_CHANNEL = 10  # a busy channel counts no more than its last this many readings
OUTLIER_PPM = 6.0  # a transmitter this far from the median is off frequency, not the dongle
BEST_WINDOW_S = 60.0  # the best coherence reported covers the last one to two of these
HISTORY_S = 60.0  # one stored point a minute is plenty for the chart
STEP_MIN_PPM = 2.0  # a smaller error is left alone: it costs less than the retune
COOLDOWN_S = 120.0
SETTLE_S = 3.0  # after a change, while the engine's own sums still hold the old state
VERIFY_MIN_PPM = 3.0  # a wrong-way change moves the figure by twice the step
MAX_STRIKES = 2

Source = Literal["reference", "transmissions"]


@dataclass
class Estimate:
    error_ppm: float
    source: Source
    channels: int
    readings: int
    spread_ppm: float  # median distance of the readings used from the estimate


@dataclass
class Change:
    ppm: int
    reason: str
    # Turn the automatic mode off, because it was found to do harm.
    disable: bool = False


@dataclass
class Reading:
    ts: float
    freq: int
    error_ppm: float


@dataclass
class Piece:
    """The transmission being heard on one channel."""

    start: float
    last: float
    errors: list[float] = field(default_factory=list)


@dataclass
class Pending:
    """A change waiting to be proved right."""

    previous: int
    step: int
    started: float
    before: float


@dataclass
class Track:
    pieces: dict[int, Piece] = field(default_factory=dict)
    readings: deque[Reading] = field(default_factory=lambda: deque(maxlen=KEEP_READINGS))
    last_correction: int | None = None
    settle_until: float = 0.0
    cooldown_until: float = 0.0
    pending: Pending | None = None
    strikes: int = 0
    note: str | None = None
    last_change: float | None = None
    logged_at: float = float("-inf")
    # The clearest carrier heard lately, so that a screen can say why nothing counts.
    best_since: float = 0.0
    best_now: float | None = None
    best_before: float | None = None


class PpmTracker:
    def __init__(self, events: Events) -> None:
        self.events = events
        self.tracks: dict[int, Track] = {}

    def track(self, dev: int) -> Track:
        return self.tracks.setdefault(dev, Track())

    def rearm(self, dev: int) -> None:
        """A fresh start for the automatic mode. What was measured stays: it does not depend
        on the correction."""
        track = self.track(dev)
        track.pending, track.strikes, track.note, track.cooldown_until = None, 0, None, 0.0

    def feed(
        self,
        dev: int,
        ts: float,
        correction: int,
        channels: list[dict[str, Any]],
        reference_hz: int | None = None,
    ) -> None:
        track = self.track(dev)
        if track.last_correction is not None and correction != track.last_correction:
            # Samples either side of a change must not be mixed in one reading.
            track.settle_until = ts + SETTLE_S
            track.pieces.clear()
        track.last_correction = correction
        if ts >= track.settle_until:
            for row in channels:
                if row["dev"] == dev and row.get("active") and row.get("offset_coh") is not None:
                    self._note(track, ts, row["offset_coh"])
                if row["dev"] == dev and _usable(row):
                    error = correction - row["offset_hz"] / row["freq"] * 1e6
                    piece = track.pieces.get(row["freq"])
                    if piece is None or ts - piece.last > GAP_S:
                        self._finish(track, row["freq"])
                        piece = track.pieces[row["freq"]] = Piece(ts, ts)
                    piece.errors.append(error)
                    piece.last = ts
                    if ts - piece.start >= PIECE_S:
                        self._finish(track, row["freq"])
        for freq, piece in list(track.pieces.items()):
            if ts - piece.last > GAP_S:
                self._finish(track, freq)
        estimate = self.estimate(dev, reference_hz)
        if estimate and ts - track.logged_at >= HISTORY_S:
            track.logged_at = ts
            self.events.add_ppm(
                ts, dev, estimate.error_ppm, correction, estimate.source, estimate.channels
            )

    @staticmethod
    def _note(track: Track, ts: float, coherence: float) -> None:
        if ts - track.best_since >= BEST_WINDOW_S:
            track.best_before, track.best_now, track.best_since = track.best_now, None, ts
        track.best_now = max(coherence, track.best_now or 0.0)

    @staticmethod
    def _finish(track: Track, freq: int) -> None:
        piece = track.pieces.pop(freq, None)
        if piece and len(piece.errors) >= MIN_SAMPLES:
            track.readings.append(Reading(piece.last, freq, statistics.median(piece.errors)))

    def estimate(self, dev: int, reference_hz: int | None, since: float = 0.0) -> Estimate | None:
        track = self.track(dev)
        source: Source = "transmissions" if reference_hz is None else "reference"
        latest = max((r.ts for r in track.readings), default=0.0)
        start = max(since, latest - LOOK_BACK_S[source])
        recent = [
            r
            for r in track.readings
            if r.ts >= start and (reference_hz is None or r.freq == reference_hz)
        ]
        # A busy channel, or a station that never stops, must not outvote the rest.
        counted: dict[int, list[float]] = {}
        for r in reversed(recent):
            kept = counted.setdefault(r.freq, [])
            if len(kept) < PER_CHANNEL:
                kept.append(r.error_ppm)
        values = [v for kept in counted.values() for v in kept]
        if len(values) < NEED_READINGS[source]:
            return None
        middle = statistics.median(values)
        inliers = [v for v in values if abs(v - middle) <= OUTLIER_PPM]
        if len(inliers) < NEED_READINGS[source]:
            return None
        middle = statistics.median(inliers)
        spread = statistics.median(abs(v - middle) for v in inliers)
        near = [
            f for f, kept in counted.items() if any(abs(v - middle) <= OUTLIER_PPM for v in kept)
        ]
        channels = len(near)
        return Estimate(middle, source, channels, len(inliers), spread)

    def state(
        self, dev: int, correction: int, auto: bool, reference_hz: int | None
    ) -> dict[str, Any]:
        track = self.track(dev)
        estimate = self.estimate(dev, reference_hz)
        need = NEED_READINGS["transmissions" if reference_hz is None else "reference"]
        heard = [r for r in track.readings if reference_hz is None or r.freq == reference_hz]
        return {
            "auto": auto,
            "correction_ppm": correction,
            "reference_hz": reference_hz,
            "error_ppm": round(estimate.error_ppm, 2) if estimate else None,
            "remaining_ppm": round(estimate.error_ppm - correction, 2) if estimate else None,
            "source": estimate.source if estimate else None,
            "channels": estimate.channels if estimate else 0,
            "readings": estimate.readings if estimate else len(heard),
            "needed": need,
            "best_coherence": _best(track),
            "needs_coherence": MIN_COHERENCE,
            "spread_ppm": round(estimate.spread_ppm, 2) if estimate else None,
            "measuring": sorted({r.freq for r in heard}),
            "last_reading": heard[-1].ts if heard else None,
            "last_change": track.last_change,
            "note": track.note,
        }

    def decide(
        self, dev: int, ts: float, correction: int, reference_hz: int | None
    ) -> Change | None:
        """What to do now, when the correction should follow the measurements."""
        track = self.track(dev)
        if track.pending:
            return self._verify(dev, track, ts, reference_hz)
        if ts < track.cooldown_until:
            return None
        estimate = self.estimate(dev, reference_hz)
        if estimate is None:
            return None
        track.note = None
        target = max(-200, min(200, round(estimate.error_ppm)))
        if abs(estimate.error_ppm - correction) < STEP_MIN_PPM or target == correction:
            return None
        track.pending = Pending(correction, target - correction, ts, estimate.error_ppm)
        track.cooldown_until = ts + COOLDOWN_S
        track.last_change = ts
        what = (
            "the reference"
            if estimate.source == "reference"
            else f"{estimate.readings} transmissions on {estimate.channels} channels"
        )
        return Change(target, f"Measured {estimate.error_ppm:+.1f} ppm from {what}")

    def _verify(self, dev: int, track: Track, ts: float, reference_hz: int | None) -> Change | None:
        pending = track.pending
        assert pending
        # Only readings taken after the change count.
        estimate = self.estimate(dev, reference_hz, pending.started + SETTLE_S)
        if estimate is None:
            if ts - pending.started > 3 * COOLDOWN_S:
                track.pending = None  # nothing to compare with: leave it
            return None
        shift = estimate.error_ppm - pending.before
        track.pending = None
        if abs(shift) <= max(VERIFY_MIN_PPM, abs(pending.step)):
            track.strikes = 0
            return None
        # A correct change leaves the measured crystal error where it was. This one moved it.
        track.strikes += 1
        track.cooldown_until = ts + COOLDOWN_S
        track.last_change = ts
        track.note = f"Putting it right moved the measurement by {shift:+.1f} ppm, so it was undone"
        return Change(pending.previous, track.note, disable=track.strikes >= MAX_STRIKES)


def _best(track: Track) -> float | None:
    found = [v for v in (track.best_now, track.best_before) if v is not None]
    return round(max(found), 2) if found else None


def _usable(row: dict[str, Any]) -> bool:
    offset, coherence = row.get("offset_hz"), row.get("offset_coh")
    return bool(
        row.get("active")
        and offset is not None
        and coherence is not None
        and coherence >= MIN_COHERENCE
    )
