"""Fits channels into as few tuner windows as possible."""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import CONTINUOUS_BROADCAST_WORDS, Device, on_airband_grid

USABLE_FRACTION = 0.9
DC_GUARD_HZ = 50_000
SEARCH_STEP_HZ = 5_000


@dataclass(frozen=True)
class Window:
    centre_hz: int
    freqs: list[int]


@dataclass(frozen=True)
class Plan:
    windows: list[Window]
    warnings: list[str] = field(default_factory=list)

    def window_of(self, freq_hz: int) -> int:
        return next(i for i, w in enumerate(self.windows) if freq_hz in w.freqs)


def centre_for(freqs: list[int], sample_rate: int) -> int | None:
    """A centre that holds every channel and keeps all of them off the DC spike."""
    half = int(sample_rate * USABLE_FRACTION / 2)
    low, high = max(freqs) - half, min(freqs) + half
    if low > high:
        return None
    middle = (min(freqs) + max(freqs)) // 2
    reach = max(high - middle, middle - low)
    for offset in range(0, reach + SEARCH_STEP_HZ, SEARCH_STEP_HZ):
        for centre in (middle + offset, middle - offset):
            if low <= centre <= high and all(abs(f - centre) >= DC_GUARD_HZ for f in freqs):
                return centre
    return None


def plan(device: Device) -> Plan:
    """Greedy from the lowest frequency, which gives the fewest windows."""
    windows: list[Window] = []
    group: list[int] = []
    centre = 0
    for freq in sorted(c.freq_hz for c in device.channels):
        wider = centre_for([*group, freq], device.sample_rate)
        if wider is None:
            windows.append(Window(centre, group))
            group = []
            wider = centre_for([freq], device.sample_rate)
            assert wider is not None
        group, centre = [*group, freq], wider
    windows.append(Window(centre, group))

    warnings = [
        f"{c.label} ({c.freq_hz / 1e6:.3f} MHz) is not on the 8.33 kHz raster"
        for c in device.channels
        if not on_airband_grid(c.freq_hz)
    ]
    if len(windows) > 1:
        warnings += [
            f"{c.label} is a continuous broadcast and will hold the scan"
            for c in device.channels
            # Muted channels never hold the scan.
            if not c.mute and any(w in c.label.lower() for w in CONTINUOUS_BROADCAST_WORDS)
        ]
        warnings.append(
            f"Channels need {len(windows)} tuner windows, so each is heard only part of the time"
        )
    return Plan(windows, warnings)
