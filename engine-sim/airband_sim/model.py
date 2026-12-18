"""Synthetic receiver: AM bursts over a gain-dependent noise and clipping model.

The noise floor is quantisation noise plus amplified front-end noise, so it has the knee that
auto gain has to find. The constants are fitted to a real station at 30 dB gain: floor
near -36 dBFS and peaks just under full scale.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

GAINS_DB = (
    0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4,
    28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6,
)  # fmt: skip

QUANT_POWER = 1.84e-5
FRONTEND_POWER = 2.33e-7  # at 0 dB gain; knee (slope 0.8) is near 25 dB
PEAK_AT_30_DB = -0.7
DEFAULT_SQUELCH_DB = 9.54

Message = dict[str, Any]


def noise_floor_dbfs(gain_db: float) -> float:
    return 10 * math.log10(QUANT_POWER + FRONTEND_POWER * 10 ** (gain_db / 10))


@dataclass
class Channel:
    dev: int
    freq: int
    antenna_snr_db: float  # carrier strength when the knee is well cleared
    mute: bool = False
    squelch_snr_db: float | None = None
    window: int = 0
    burst_left: float = 0.0
    open_since: float | None = None
    peak_snr: float = 0.0
    tx_ppm: float = 0.0  # this transmitter's own frequency error
    bandwidth_hz: int = 0  # recorded only: the simulator has no filter to narrow


@dataclass
class Device:
    dev: int
    sample_rate: int = 2_560_000
    fft_size: int = 512
    gain_db: float = 29.7
    gain_mode: str = "manual"
    ppm: int = 0
    window: int = 0
    window_count: int = 1
    window_dwell_s: float = 2.0
    idle_s: float = 0.0
    carrier_normalise: bool = False
    rtl_agc: bool = False
    # What the dongle's crystal really is off by. The engine is not told, it has to be measured.
    crystal_ppm: float = 14.0
    held: int | None = None
    centres: list[int] = field(default_factory=list)


@dataclass
class Receiver:
    devices: list[Device]
    channels: list[Channel]
    rng: random.Random = field(default_factory=random.Random)

    @classmethod
    def from_channel_list(cls, data: Message, seed: int | None = None) -> Receiver:
        rng = random.Random(seed)
        devices, channels = [], []
        for d in data["devices"]:
            devices.append(
                Device(
                    d["dev"],
                    d["sample_rate"],
                    d["fft_size"],
                    d["gain_db"],
                    ppm=d["correction_ppm"],
                )  # fmt: skip
            )
            for c in d["channels"]:
                window = c.get("window", 0)
                channels.append(
                    Channel(
                        d["dev"],
                        c["freq_hz"],
                        rng.uniform(8, 30),
                        c["mute"],
                        c["squelch_snr_db"],
                        window,
                    )  # fmt: skip
                )
                channels[-1].tx_ppm = rng.uniform(-6, 6)
                bandwidth = c.get("bandwidth", "full")
                channels[-1].bandwidth_hz = {"narrow": 6000, "tight": 5000}.get(bandwidth, 0)
                if "atis" in c.get("label", "").lower():
                    channels[-1].burst_left = math.inf  # it never stops talking
                    channels[-1].tx_ppm = rng.uniform(-0.5, 0.5)  # a ground station
                devices[-1].window_count = max(devices[-1].window_count, window + 1)
            devices[-1].window_dwell_s = d.get("window_dwell_s", 2.0)
            devices[-1].carrier_normalise = d.get("carrier_normalise", False)
            for window in range(devices[-1].window_count):
                freqs = [c["freq_hz"] for c in d["channels"] if c.get("window", 0) == window]
                devices[-1].centres.append((min(freqs) + max(freqs)) // 2 + 100_000)
        return cls(devices, channels, rng)

    def peak_dbfs(self, device: Device) -> float:
        return PEAK_AT_30_DB + (device.gain_db - 29.7)

    def spectrum(self, now: float) -> list[Message]:
        """Noise with a peak on each channel that is transmitting."""
        frames = []
        for device in self.devices:
            centre = device.centres[device.window]
            floor = noise_floor_dbfs(device.gain_db)
            bins = [round(floor - 10 + self.rng.gauss(0, 2)) for _ in range(256)]
            for c in self.channels:
                if (c.dev, c.window) != (device.dev, device.window) or c.burst_left <= 0:
                    continue
                at = int((c.freq - centre) / device.sample_rate * 256) + 128
                if 0 <= at < 256:
                    bins[at] = round(min(0.0, floor + c.antenna_snr_db))
            frames.append(
                {
                    "type": "spectrum",
                    "dev": device.dev,
                    "ts": now,
                    "centre_hz": centre,
                    "sample_rate": device.sample_rate,
                    "bins": bins,
                }
            )
        return frames

    def step(self, now: float, dt: float) -> list[Message]:
        """Advance time; returns a telemetry message and any transmission events."""
        events: list[Message] = []
        for device in self.devices:
            busy = any(
                c.open_since is not None and not c.mute and c.window == device.window
                for c in self.channels
                if c.dev == device.dev
            )
            device.idle_s = 0.0 if busy else device.idle_s + dt
            if device.held is not None:
                device.window, device.idle_s = device.held, 0.0
            elif device.window_count > 1 and device.idle_s >= device.window_dwell_s:
                # As the engine does, windows with only muted channels are passed over.
                heard = {c.window for c in self.channels if c.dev == device.dev and not c.mute}
                for step in range(1, device.window_count):
                    candidate = (device.window + step) % device.window_count
                    if candidate in heard:
                        device.window = candidate
                        break
                device.idle_s = 0.0
        tuned = {d.dev: d.window for d in self.devices}
        devices = []
        for device in self.devices:
            raw_peak = self.peak_dbfs(device) + self.rng.gauss(0, 0.3)
            over = max(0.0, raw_peak)
            clip = min(0.2, 0.004 * over**2) + (self.rng.random() * 2e-5 if raw_peak > -1 else 0)
            peak = min(0.0, raw_peak)
            devices.append(
                {
                    "dev": device.dev,
                    "tuner_gain_db": None if device.gain_mode == "tuner_agc" else device.gain_db,
                    "gain_mode": device.gain_mode,
                    "ppm": device.ppm,
                    "clip_ratio": round(clip, 6),
                    "peak_dbfs": round(peak, 1),
                    "rms_dbfs": round(noise_floor_dbfs(device.gain_db) + 14, 1),
                    "buffer_overflows": 0,
                    "usb_errors": 0,
                    "scan_freq": None,
                    "window": device.window,
                    "carrier_normalise": device.carrier_normalise,
                    "rtl_agc": device.rtl_agc,
                }
            )

        gains = {d.dev: d.gain_db for d in self.devices}
        # The crystal wanders with temperature: about 1.5 ppm over a quarter of an hour.
        crystal = {d.dev: d.crystal_ppm + 1.5 * math.sin(now / 900) for d in self.devices}
        corrections = {d.dev: d.ppm for d in self.devices}
        rows = []
        for c in self.channels:
            gain = gains[c.dev]
            noise = noise_floor_dbfs(gain) + self.rng.gauss(0, 0.25)
            if c.burst_left > 0:
                c.burst_left -= dt
            elif self.rng.random() < dt / 20:
                c.burst_left = self.rng.uniform(1.5, 8)
            # Below the knee the ADC noise buries part of the signal.
            front_end = FRONTEND_POWER * 10 ** (gain / 10)
            loss = 10 * math.log10(front_end / (front_end + QUANT_POWER))
            snr = max(0.0, c.antenna_snr_db + loss) if c.burst_left > 0 else 0.0
            snr_now = snr + self.rng.gauss(0, 0.5)
            live = c.window == tuned[c.dev]
            threshold = DEFAULT_SQUELCH_DB if c.squelch_snr_db is None else c.squelch_snr_db
            is_open = live and (threshold == 0 or (c.burst_left > 0 and snr_now >= threshold))
            signal = min(0.0, noise + snr_now)
            if is_open and c.open_since is None:
                c.open_since, c.peak_snr = now, snr_now
                events.append(
                    {"type": "tx", "event": "open", "ts": now, "dev": c.dev, "freq": c.freq}
                )
            elif is_open:
                c.peak_snr = max(c.peak_snr, snr_now)
            elif c.open_since is not None:
                events.append(
                    {
                        "type": "tx",
                        "event": "close",
                        "ts": now,
                        "dev": c.dev,
                        "freq": c.freq,
                        "duration_s": round(now - c.open_since, 2),
                        "peak_snr_db": round(c.peak_snr, 1),
                    }
                )
                c.open_since = None
            # A carrier shows up where the crystal puts it: higher by what the correction
            # over-compensates, lower by what it leaves.
            steady = live and c.burst_left > 0 and snr_now >= 6
            offset = None
            coherence = None
            if live:
                error = corrections[c.dev] - crystal[c.dev] + c.tx_ppm
                offset = round(error * c.freq / 1e6 + self.rng.gauss(0, 0.3), 1) if steady else None
                coherence = round(self.rng.uniform(0.96, 1.0), 2) if steady else 0.05
                if offset is None:
                    offset = round(self.rng.uniform(-4000, 4000), 1)
            rows.append(
                {
                    "dev": c.dev,
                    "freq": c.freq,
                    "offset_hz": offset,
                    "offset_coh": coherence,
                    "active": live,
                    "age_s": 0.0,
                    "noise_dbfs": round(noise, 2),
                    "signal_dbfs": round(signal, 2),
                    "signal_max_dbfs": round(min(0.0, signal + 0.5), 2),
                    "snr_db": round(signal - noise, 2),
                    "squelch_open": is_open,
                    "squelch_threshold_dbfs": round(noise + threshold, 2),
                }
            )
        telemetry = {"type": "telemetry", "ts": now, "devices": devices, "channels": rows}
        return [*events, telemetry]
