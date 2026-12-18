"""Applies gain changes to the running engine: sweeps, the overload guard and manual requests."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .autogain import Guard, Sweep, SweepError, nearest
from .config import Config, Device
from .engine import EngineError, EngineLink, Message
from .events import Events
from .planner import plan
from .ppm import PpmTracker
from .store import Store, atomic_write

log = logging.getLogger("airband.autogain")


VISIT_S = 12.0  # long enough for a reading or two
VISIT_EVERY_S = 120.0
VISIT_FIRST_S = 30.0  # until there is an estimate


@dataclass
class Visit:
    until: float | None = None
    next_at: float = 0.0


class Controller:
    def __init__(self, store: Store, engine: EngineLink, events: Events) -> None:
        self.store, self.engine, self.events = store, engine, events
        # Held around every change, so that the engine and the stored config stay in step.
        self.lock = asyncio.Lock()
        self.sweeps: dict[int, Sweep] = {}
        self.errors: dict[int, str] = {}
        self.guards: dict[int, Guard] = {}
        self.gains: dict[int, list[float]] = {}
        self.synced: set[int] = set()
        self.results: dict[int, dict[str, Any] | None] = {}
        self.generation = 0
        self.ppm = PpmTracker(events)
        # Visits to a frequency reference whose window the scan would otherwise skip.
        self.visits: dict[int, Visit] = {}
        # Set while a restart is being checked; gain control waits for it.
        self.applying = False

    def sweeping(self, dev: int) -> bool:
        return dev in self.sweeps

    async def apply(
        self,
        dev: int,
        gain: float | None,
        reason: str,
        mode: str = "manual",
        rtl_agc: bool | None = None,
        **extra: Any,
    ) -> None:
        args: dict[str, Any] = {"dev": dev, "mode": mode}
        if rtl_agc is not None:
            args["rtl_agc"] = rtl_agc
        if gain is not None:
            args["gain_db"] = gain
        await self.engine.request("set_gain", **args)
        if reason:
            self.events.add("gain", dev=dev, mode=mode, gain_db=gain, reason=reason, **extra)

    async def device_gains(self, dev: int) -> list[float]:
        if dev not in self.gains:
            reply = await self.engine.request("list_gains", dev=dev)
            self.gains[dev] = sorted(round(g, 1) for g in reply["gains_db"])
        return self.gains[dev]

    def result(self, dev: int) -> dict[str, Any] | None:
        """The last sweep's record, read once and then kept."""
        if dev not in self.results:
            path = self._result_path(dev)
            self.results[dev] = json.loads(path.read_text()) if path.exists() else None
        return self.results[dev]

    def _result_path(self, dev: int) -> Path:
        return self.store.data_dir / f"sweep-{dev}.json"

    async def start_sweep(self, dev: int, device: Device, current: float) -> None:
        """The caller holds the lock."""
        settings = device.auto
        if device.tuner_agc or device.rtl_agc:
            raise SweepError("Turn both AGCs off before a sweep")
        window = self._reference_window(device)
        gains = [
            g
            for g in await self.device_gains(dev)
            if settings.sweep_min_db <= g <= settings.sweep_max_db
        ]
        sweep = Sweep(gains, current, settings)
        if window is not None:
            await self.engine.request("hold_window", dev=dev, window=window)
        await self.apply(dev, sweep.target, "")
        self.sweeps[dev] = sweep
        self.errors.pop(dev, None)
        self.events.add("sweep", dev=dev, reason="Sweep started", steps=len(gains))

    def _reference_window(self, device: Device) -> int | None:
        reference = device.auto.reference_hz
        if reference is None:
            return None
        windows = plan(device).windows
        window = next((i for i, w in enumerate(windows) if reference in w.freqs), None)
        if window is None:
            raise SweepError("The reference frequency is not one of the channels")
        if len(windows[window].freqs) < 2:
            raise SweepError("The reference needs another channel in its tuner window")
        return window

    async def _release(self, dev: int) -> None:
        await self.engine.request("hold_window", dev=dev, window=None)

    async def stop_sweep(self, dev: int, reason: str) -> None:
        """Abandons a sweep and puts the gain back. The caller holds the lock."""
        sweep = self.sweeps.pop(dev, None)
        if sweep is None:
            return
        self.events.add("sweep", dev=dev, reason=reason)
        try:
            await self._release(dev)
            await self.apply(dev, sweep.previous, "Restored after sweep")
        except EngineError as error:
            # The next connection finds the gain out of step and restores it.
            self.synced.discard(dev)
            log.warning("could not restore gain: %s", error)

    async def _finish(self, dev: int, sweep: Sweep, config: Config) -> None:
        assert sweep.result
        del self.sweeps[dev]
        await self._release(dev)
        record = {"finished": time.time(), **sweep.state(), **asdict(sweep.result)}
        atomic_write(self._result_path(dev), json.dumps(record))
        self.results[dev] = record
        self.events.add("sweep", dev=dev, reason=sweep.result.summary, gain_db=record["chosen_db"])
        device = config.devices[dev]
        if device.gain_mode == "auto":
            await self.apply(dev, sweep.result.chosen_db, "Sweep result")
            device.gain_db = sweep.result.chosen_db
            self.store.save(config)
        else:
            await self.apply(dev, sweep.previous, "Restored after sweep")

    async def on_telemetry(self, message: Message) -> None:
        async with self.lock:
            if self.applying:
                return
            config = self.store.load()
            generation = getattr(self.engine, "generation", 0)
            if generation != self.generation:  # a restarted engine knows nothing of our settings
                self.generation = generation
                self.synced.clear()
            for reading in message.get("devices", []):
                dev = reading["dev"]
                if dev >= len(config.devices):
                    continue
                try:
                    await self._device(dev, reading, message, config)
                    await self._ppm(dev, reading, message, config)
                except (EngineError, SweepError) as error:
                    log.warning("gain control: %s", error)
                    self.errors[dev] = str(error)
                    await self.stop_sweep(dev, f"Sweep abandoned: {error}")

    async def _device(self, dev: int, reading: Message, message: Message, config: Config) -> None:
        device, ts = config.devices[dev], message["ts"]
        sweep = self.sweeps.get(dev)
        if sweep:
            gain = sweep.feed(message, dev)
            if gain is not None:
                await self.apply(dev, gain, "")
            elif sweep.result:
                await self._finish(dev, sweep, config)
                self.guards.pop(dev, None)
            return

        actual, mode = reading.get("tuner_gain_db"), reading.get("gain_mode")
        if dev not in self.synced:
            # After a restart of either side the engine may not hold what is stored.
            wanted = "tuner_agc" if device.tuner_agc else "manual"
            rtl = reading.get("rtl_agc", False)
            stale = actual is not None and abs(actual - device.gain_db) > 0.05
            switched = mode != wanted or rtl != device.rtl_agc
            if switched or (device.gain_mode == "manual" and wanted == "manual" and stale):
                await self.apply(
                    dev, device.gain_db, "Restored the stored gain", wanted, device.rtl_agc
                )
            self.synced.add(dev)
            return

        if device.gain_mode != "auto" or mode != "manual":
            return
        result = self.result(dev)
        if result is None:
            return
        guard = self.guards.setdefault(dev, Guard())
        gains = await self.device_gains(dev)
        step = guard.feed(reading, ts, nearest(gains, result["candidate_db"]), gains, device.auto)
        if step:
            await self.apply(dev, step[0], step[1], previous_db=actual)
        await self._nightly(
            dev, device, ts, result, step[0] if step else nearest(gains, device.gain_db)
        )

    async def _ppm(self, dev: int, reading: Message, message: Message, config: Config) -> None:
        device, ts = config.devices[dev], message["ts"]
        correction = reading.get("ppm", device.correction_ppm)
        reference = device.ppm_reference_hz
        self.ppm.feed(dev, ts, correction, message.get("channels", []), reference)
        await self._visit(dev, device, ts)
        if not device.auto_correction:
            return
        change = self.ppm.decide(dev, ts, device.correction_ppm, reference)
        if change is None:
            return
        try:
            await self.engine.request("set_correction", dev=dev, ppm=change.ppm)
        except EngineError:
            self.ppm.track(dev).pending = None
            raise
        previous, device.correction_ppm = device.correction_ppm, change.ppm
        if change.disable:
            device.auto_correction = False
        self.store.save(config)
        self.events.add(
            "correction", dev=dev, ppm=change.ppm, previous_ppm=previous, reason=change.reason
        )

    async def _visit(self, dev: int, device: Device, ts: float) -> None:
        """The scan passes over a window whose channels are all muted. When the frequency
        reference is alone in one, tune to it now and then so it can still be measured."""
        visit = self.visits.setdefault(dev, Visit(next_at=ts))
        window = _muted_window(device, device.ppm_reference_hz)
        wanted = device.auto_correction and window is not None and dev not in self.sweeps
        if visit.until is not None and (not wanted or ts >= visit.until):
            visit.until = None
            known = self.ppm.estimate(dev, device.ppm_reference_hz) is not None
            visit.next_at = ts + (VISIT_EVERY_S if known else VISIT_FIRST_S)
            if dev not in self.sweeps:  # a sweep holds a window of its own
                await self._release(dev)
        elif wanted and visit.until is None and ts >= visit.next_at:
            await self.engine.request("hold_window", dev=dev, window=window)
            visit.until = ts + VISIT_S

    async def _nightly(
        self, dev: int, device: Device, ts: float, result: dict[str, Any], current: float
    ) -> None:
        hour = device.auto.nightly_hour_utc
        now, last = time.gmtime(ts), time.gmtime(result["finished"])
        if hour is not None and now.tm_hour == hour and now[:3] != last[:3]:
            await self.start_sweep(dev, device, current)

    async def run(self, queue: asyncio.Queue[Message]) -> None:
        while True:
            message = await queue.get()
            if message.get("type") != "telemetry":
                continue
            try:
                await self.on_telemetry(message)
            except Exception:  # one bad message must not end gain control
                log.exception("gain control failed")


def _muted_window(device: Device, freq: int | None) -> int | None:
    """The window holding this frequency, if every channel in it is muted."""
    if freq is None:
        return None
    muted = {c.freq_hz for c in device.channels if c.mute}
    windows = plan(device).windows
    for i, window in enumerate(windows):
        if freq in window.freqs and len(windows) > 1 and set(window.freqs) <= muted:
            return i
    return None
