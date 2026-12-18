"""Auto gain: knee finder and overload guard. No I/O; time comes from telemetry.

Below the knee the ADC's quantisation noise hides signals, so the measured floor rises by less
than the gain step. Above it, more gain only costs headroom.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from .config import AutoGain

# Longer than this without the engine reporting the requested gain means it did not apply.
APPLY_TIMEOUT_S = 10.0
FIT_LIMIT_DB = 1.0
# The fallback rule compares steps at least this far apart, so noise does not swamp the slope.
SLOPE_SPAN_DB = 3.0

Reading = dict[str, Any]


class SweepError(Exception):
    pass


@dataclass
class Point:
    gain_db: float
    noise_dbfs: float
    peak_dbfs: float
    clip_ratio: float
    snr_db: float | None = None  # of the reference broadcast, when there is one


# Below this the reference is not really being heard, so it cannot choose a gain.
MIN_REFERENCE_SNR_DB = 3.0


@dataclass
class Result:
    chosen_db: float
    candidate_db: float
    knee_db: float | None
    method: str  # "snr", "fit", "slope" or "none"
    limited: bool  # headroom forced the gain below the knee
    summary: str
    fit: list[float] = field(default_factory=list)  # fitted floor at each point


def nearest(gains: Sequence[float], value: float) -> float:
    return min(gains, key=lambda g: abs(g - value))


def _fit(points: Sequence[Point]) -> tuple[float, float] | None:
    """Least squares of power = q + k * 10^(gain/10), weighted to approximate errors in dB."""
    rows = [(10 ** (p.gain_db / 10), 10 ** (p.noise_dbfs / 10)) for p in points]
    weights = [1 / power**2 for _, power in rows]
    s = sum(weights)
    sx = sum(w * x for w, (x, _) in zip(weights, rows, strict=True))
    sy = sum(w * y for w, (_, y) in zip(weights, rows, strict=True))
    sxx = sum(w * x * x for w, (x, _) in zip(weights, rows, strict=True))
    sxy = sum(w * x * y for w, (x, y) in zip(weights, rows, strict=True))
    determinant = s * sxx - sx * sx
    if len(rows) < 3 or determinant <= 0:
        return None
    k = (s * sxy - sx * sy) / determinant
    q = (sy - k * sx) / s
    if k <= 0:
        return None
    if q <= 0:  # front-end noise dominates everywhere
        q, k = 0.0, sxy / sxx
    return q, k


def _slope_knee(points: Sequence[Point], threshold: float) -> float | None:
    """Fallback rule: the lowest gain with a steep enough slope for two steps running."""
    steep: list[float | None] = []
    for i, low in enumerate(points):
        high = next((p for p in points[i + 1 :] if p.gain_db - low.gain_db >= SLOPE_SPAN_DB), None)
        if high is None:
            break
        slope = (high.noise_dbfs - low.noise_dbfs) / (high.gain_db - low.gain_db)
        steep.append(low.gain_db if slope >= threshold else None)
    return next(
        (a for a, b in zip(steep, steep[1:], strict=False) if a is not None and b is not None), None
    )


def _headroom(point: Point, settings: AutoGain) -> bool:
    return point.peak_dbfs <= settings.max_peak_dbfs and point.clip_ratio <= settings.max_clip


def _by_reference(points: Sequence[Point], settings: AutoGain) -> Result | None:
    """The lowest gain within the margin of the best signal to noise on the reference."""
    heard = [(p, p.snr_db) for p in points if p.snr_db is not None]
    if len(heard) != len(points):
        return None
    best_anywhere = max(snr for _, snr in heard)
    if best_anywhere < MIN_REFERENCE_SNR_DB:
        return None
    safe = [(p, snr) for p, snr in heard if _headroom(p, settings)] or heard[:1]
    best = max(snr for _, snr in safe)
    chosen, snr = next((p, s) for p, s in safe if s >= best - settings.snr_margin_db)
    limited = best_anywhere > best + settings.snr_margin_db
    summary = f"Reference heard {snr:.1f} dB above the noise at the lowest gain that does it well."
    if limited:
        summary += " More gain would hear it better but leaves too little headroom."
    return Result(chosen.gain_db, chosen.gain_db, None, "snr", limited, summary)


def analyse(points: Sequence[Point], settings: AutoGain) -> Result:
    points = sorted(points, key=lambda p: p.gain_db)
    if settings.reference_hz is not None:
        result = _by_reference(points, settings)
        if result:
            return result
    gains = [p.gain_db for p in points]
    knee: float | None = None
    method, curve = "none", []

    fitted = _fit(points)
    if fitted:
        q, k = fitted
        curve = [10 * math.log10(q + k * 10 ** (g / 10)) for g in gains]
        rms = math.sqrt(
            statistics.fmean((c - p.noise_dbfs) ** 2 for c, p in zip(curve, points, strict=True))
        )
        if rms <= FIT_LIMIT_DB:
            method = "fit"
            slope = settings.knee_slope
            knee = max(gains[0], 10 * math.log10(slope / (1 - slope) * q / k)) if q else gains[0]
            if knee > gains[-1]:
                knee, method = None, "none"
        else:
            curve = []
    if method == "none" and not curve:
        knee = _slope_knee(points, settings.knee_slope)
        method = "slope" if knee is not None else "none"

    candidate = gains[-1] if knee is None else nearest(gains, knee + settings.margin_db)
    fits = [p.gain_db for p in points if p.gain_db <= candidate and _headroom(p, settings)]
    chosen = max(fits, default=gains[0])
    limited = knee is not None and chosen < knee

    if knee is None:
        summary = "No knee found in this range; chose the most gain with enough headroom."
    elif limited:
        summary = "Dynamic-range limited: strong signals force the gain below the knee."
    elif chosen < candidate:
        summary = "Just past the knee, lowered to keep headroom."
    else:
        summary = "Just past the knee, with headroom to spare."
    if settings.reference_hz is not None:
        summary = "The reference was not heard, so the noise floor decided. " + summary
    return Result(chosen, candidate, knee, method, limited, summary, curve)


class Sweep:
    """Steps through the gains, measuring each. Feed it every telemetry message."""

    def __init__(self, gains: Sequence[float], previous: float, settings: AutoGain) -> None:
        if len(gains) < 3:
            raise SweepError("The range must hold at least three gain steps")
        self.gains, self.previous, self.settings = list(gains), previous, settings
        self.points: list[Point] = []
        self.result: Result | None = None
        self.asked_at: float | None = None
        self._reset()

    def _reset(self) -> None:
        self.applied_at: float | None = None
        self.noise: list[float] = []
        self.any_noise: list[float] = []
        self.peaks: list[float] = []
        self.clips: list[float] = []
        self.signal: list[float] = []

    @property
    def target(self) -> float:
        return self.gains[len(self.points)]

    def feed(self, message: Reading, dev: int) -> float | None:
        """Returns the next gain to apply, when a step has been measured."""
        ts = message["ts"]
        device = next((d for d in message["devices"] if d["dev"] == dev), None)
        if self.result or device is None:
            return None
        if self.asked_at is None:
            self.asked_at = ts
        gain = device.get("tuner_gain_db")
        if self.applied_at is None:
            if gain is None or abs(gain - self.target) > 0.05:
                if ts - self.asked_at > APPLY_TIMEOUT_S:
                    raise SweepError("The receiver did not apply the gain")
                return None
            self.applied_at = ts
        elapsed = ts - self.applied_at
        if elapsed < self.settings.settle_s:
            return None

        reference = self.settings.reference_hz
        for channel in message["channels"]:
            noise = channel.get("noise_dbfs")
            if channel["dev"] == dev and channel.get("active") and noise is not None:
                if channel.get("freq") == reference:
                    # A constant carrier hides the noise here; the neighbours supply it.
                    if channel.get("signal_dbfs") is not None:
                        self.signal.append(channel["signal_dbfs"])
                    continue
                self.any_noise.append(noise)
                if not channel["squelch_open"]:
                    self.noise.append(noise)
        if device.get("peak_dbfs") is not None:
            self.peaks.append(device["peak_dbfs"])
            self.clips.append(device["clip_ratio"])
        if elapsed < self.settings.settle_s + self.settings.measure_s:
            return None

        # A channel set to always open never closes, so fall back to every reading.
        noise_readings = self.noise or self.any_noise
        if not noise_readings or not self.peaks or (reference and not self.signal):
            raise SweepError("No measurements arrived")
        floor = statistics.median(noise_readings)
        self.points.append(
            Point(
                self.target,
                round(floor, 2),
                _p99(self.peaks),
                _p99(self.clips),
                round(statistics.median(self.signal) - floor, 2) if reference else None,
            )
        )
        self._reset()
        self.asked_at = ts
        if len(self.points) == len(self.gains):
            self.result = analyse(self.points, self.settings)
            return None
        return self.target

    def state(self) -> dict[str, Any]:
        return {"total": len(self.gains), "points": [asdict(p) for p in self.points]}


def _p99(values: Sequence[float]) -> float:
    ordered = sorted(values)
    return ordered[math.ceil(0.99 * len(ordered)) - 1]


class Guard:
    """Steps down quickly on overload, and back up toward the candidate after a quiet spell."""

    def __init__(self) -> None:
        self.last_ts: float | None = None
        self.clipping_s = 0.0
        self.hot_s = 0.0
        self.changed_at = -math.inf
        self.quiet_since: float | None = None
        self.quiet_peak = -math.inf

    def feed(
        self,
        device: Reading,
        ts: float,
        candidate: float,
        gains: Sequence[float],
        settings: AutoGain,
    ) -> tuple[float, str] | None:
        gain, peak, clip = (device.get(k) for k in ("tuner_gain_db", "peak_dbfs", "clip_ratio"))
        dt = 0.0 if self.last_ts is None else min(1.0, max(0.0, ts - self.last_ts))
        self.last_ts = ts
        if gain is None or peak is None or clip is None:
            return None
        current = nearest(gains, gain)
        clipping, hot = clip > settings.guard_clip, peak > settings.guard_peak_dbfs
        self.clipping_s = self.clipping_s + dt if clipping else 0.0
        self.hot_s = self.hot_s + dt if hot else 0.0
        if self.quiet_since is None or clipping or hot:
            self.quiet_since, self.quiet_peak = ts, -math.inf
        self.quiet_peak = max(self.quiet_peak, peak)
        if ts - self.changed_at < settings.cooldown_s:
            return None

        lower = [g for g in gains if g < current]
        if lower and (
            self.clipping_s >= settings.clip_hold_s or self.hot_s >= settings.peak_hold_s
        ):
            why = "clipping" if self.clipping_s >= settings.clip_hold_s else "peaks near full scale"
            return self._change(lower[-1], ts, f"Lowered: {why}")

        higher = [g for g in gains if current < g <= candidate]
        if higher and ts - self.quiet_since >= settings.recover_s:
            # Only climb if the strongest signal heard meanwhile would still leave headroom.
            if self.quiet_peak + higher[0] - current <= settings.max_peak_dbfs:
                return self._change(higher[0], ts, "Raised: no overload for a while")
            self.quiet_since, self.quiet_peak = ts, peak
        return None

    def _change(self, gain: float, ts: float, reason: str) -> tuple[float, str]:
        self.changed_at, self.quiet_since = ts, None
        self.clipping_s = self.hot_s = 0.0
        return gain, reason
