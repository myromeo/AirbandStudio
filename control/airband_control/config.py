"""Receiver configuration model. Stored as YAML; rendered into engine configs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Nominal R820T tuner steps, as returned by rtlsdr_get_tuner_gains().
R820T_GAINS_DB: tuple[float, ...] = (
    0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4,
    28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6,
)  # fmt: skip

FFT_SIZES = (256, 512, 1024, 2048, 4096, 8192)
# The engine's 2nd order Bessel filter cuts at half of these. Narrow is 1 dB down at 2.5 kHz
# and 10 dB at 3.5 kHz; tight is 3 dB down at 2.5 kHz. Full leaves the filter off.
BANDWIDTH_HZ = {"full": 0, "narrow": 6000, "tight": 5000}
CONTINUOUS_BROADCAST_WORDS = ("atis", "volmet")


def snap_gain(gain_db: float) -> float:
    return min(R820T_GAINS_DB, key=lambda g: abs(g - gain_db))


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Channel(Model):
    freq_hz: int = Field(ge=24_000_000, le=1_766_000_000)
    label: str = Field(min_length=1, max_length=40, pattern=r'^[^"\\\x00-\x1f]+$')
    colour: str = Field(default="#0a84ff", pattern=r"^#[0-9a-fA-F]{6}$")
    group: str = Field(default="", max_length=40)
    # None keeps the engine default (9.54 dB); 0 means always open.
    squelch_snr_db: float | None = Field(default=None, ge=0, le=60)
    mute: bool = False
    # The filter before the AM detector. Narrower cuts more hiss, but needs the carrier
    # centred: see BANDWIDTH_HZ.
    bandwidth: Literal["full", "narrow", "tight"] = "full"
    notes: str = Field(default="", max_length=500)


class AutoGain(Model):
    """Starting numbers for automatic gain and the overload guard."""

    sweep_min_db: float = Field(default=7.7, ge=0, le=50)
    sweep_max_db: float = Field(default=49.6, ge=0, le=50)
    settle_s: float = Field(default=2, ge=0.5, le=60)
    measure_s: float = Field(default=8, ge=1, le=300)
    knee_slope: float = Field(default=0.8, ge=0.5, le=0.95)
    margin_db: float = Field(default=3, ge=0, le=15)
    max_peak_dbfs: float = Field(default=-3, ge=-30, le=0)
    max_clip: float = Field(default=0.001, ge=0, le=1)
    guard_peak_dbfs: float = Field(default=-1, ge=-30, le=0)
    peak_hold_s: float = Field(default=1, ge=0.5, le=60)
    guard_clip: float = Field(default=0.001, ge=0, le=1)
    clip_hold_s: float = Field(default=1, ge=0.5, le=60)
    cooldown_s: float = Field(default=5, ge=1, le=600)
    recover_s: float = Field(default=300, ge=10, le=86_400)
    nightly_hour_utc: int | None = Field(default=None, ge=0, le=23)
    # A channel with a constant broadcast. The sweep then picks the gain that hears it best.
    reference_hz: int | None = None
    snr_margin_db: float = Field(default=0.5, ge=0, le=3)

    @model_validator(mode="after")
    def check(self) -> AutoGain:
        if self.sweep_min_db >= self.sweep_max_db:
            raise ValueError("the sweep range is empty")
        return self


class Device(Model):
    name: str = Field(default="airband", pattern=r"^[a-z][a-z0-9_-]{0,19}$")
    serial: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,32}$")
    index: int = Field(default=0, ge=0, le=15)
    sample_rate: int = Field(default=2_560_000, ge=960_000, le=2_560_000)
    fft_size: int = 512
    # In auto mode gain_db is where the engine starts; the guard may run it lower.
    gain_mode: Literal["manual", "auto"] = "manual"
    gain_db: float = 29.7
    # Two independent hardware AGCs, both experimental.
    tuner_agc: bool = False
    rtl_agc: bool = False
    auto: AutoGain = Field(default_factory=AutoGain)
    correction_ppm: int = Field(default=0, ge=-200, le=200)
    # Follow the crystal's drift: measure the carriers and adjust correction_ppm.
    auto_correction: bool = False
    # Measure the crystal on this channel alone, instead of on every transmission heard.
    ppm_reference_hz: int | None = None
    # How long an idle window is listened to before the next. A transmission holds it.
    window_dwell_s: float = Field(default=1.0, ge=0.5, le=30)
    # Experimental: scale AM audio by the carrier. Applies without a restart.
    carrier_normalise: bool = False
    channels: list[Channel] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def check(self) -> Device:
        if self.fft_size not in FFT_SIZES:
            raise ValueError(f"fft_size must be one of {FFT_SIZES}")
        if self.sample_rate % 8000:
            raise ValueError("sample_rate must be a multiple of 8000")
        freqs = [c.freq_hz for c in self.channels]
        duplicates = sorted({f for f in freqs if freqs.count(f) > 1})
        if duplicates:
            raise ValueError(f"duplicate frequencies: {duplicates}")
        self.gain_db = snap_gain(self.gain_db)
        if self.ppm_reference_hz not in freqs:
            self.ppm_reference_hz = None  # its channel was removed
        return self


# Version 1 stored slower defaults. Values still at those are moved to today's on loading;
# values someone chose are kept.
_V1_DEFAULTS: dict[str, float] = {
    "settle_s": 3, "measure_s": 20, "clip_hold_s": 3, "cooldown_s": 10, "recover_s": 900,
}  # fmt: skip
_V1_DWELL_S = 2.0


class Config(Model):
    version: Literal[2] = 2
    devices: list[Device] = Field(min_length=1, max_length=4)

    @model_validator(mode="before")
    @classmethod
    def upgrade(cls, data: Any) -> Any:
        if not isinstance(data, dict) or data.get("version", 1) != 1:
            return data
        devices = []
        for device in data.get("devices") or []:
            if not isinstance(device, dict):
                devices.append(device)
                continue
            device = dict(device)
            auto = dict(device.get("auto") or {})
            for name, old in _V1_DEFAULTS.items():
                if name in auto and auto[name] == old:
                    auto[name] = AutoGain.model_fields[name].default
            if device.get("auto") is not None:
                device["auto"] = auto
            if device.get("window_dwell_s") == _V1_DWELL_S:
                device["window_dwell_s"] = Device.model_fields["window_dwell_s"].default
            devices.append(device)
        return {**data, "version": 2, "devices": devices}

    @model_validator(mode="after")
    def unique_names(self) -> Config:
        names = [d.name for d in self.devices]
        if len(set(names)) != len(names):
            raise ValueError("device names must be unique")
        return self


def on_airband_grid(freq_hz: int) -> bool:
    """True if the frequency lies on the 8.33 kHz raster (which includes 25 kHz)."""
    step = 25_000 / 3
    return abs(freq_hz - round(freq_hz / step) * step) <= 1


def default_config() -> Config:
    """Example channels to start from; replace them with the ones used near you.
    121.500 MHz is the international emergency frequency."""
    rows = [
        (119_700_000, "Tower", "#0a84ff"),
        (121_725_000, "Ground", "#30d158"),
        (124_375_000, "Approach", "#bf5af2"),
        (125_825_000, "Director", "#64d2ff"),
        (121_500_000, "Emergency", "#ff453a"),
        (123_100_000, "SAR", "#ff9f0a"),
        (132_650_000, "SAR co-ord", "#ff9f0a"),
    ]
    channels = [Channel(freq_hz=f, label=n, colour=c) for f, n, c in rows]
    return Config(devices=[Device(channels=channels)])
