"""Applies a new config. If it needs a restart, it is undone when the receiver does not return."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from . import generator
from .config import BANDWIDTH_HZ, Config
from .controller import Controller
from .engine import EngineError, EngineLink, Hub, Message
from .events import Events
from .store import Store

log = logging.getLogger("airband.apply")

# The engine plans its FFT after a restart, which takes several
# seconds on a slow board, so a good config gets longer before it is judged.
RETURN_SECONDS = 30.0
# Telemetry messages the new engine must send, so one that dies at once does not pass.
HEALTHY_MESSAGES = 4


def restart_needed(old: Config, new: Config, store: Store) -> bool:
    secrets = store.secrets()
    return generator.restart_key(old, secrets) != generator.restart_key(new, secrets)


class Applier:
    def __init__(
        self,
        store: Store,
        engine: EngineLink,
        hub: Hub,
        events: Events,
        controller: Controller,
        timeout: float = RETURN_SECONDS,
    ) -> None:
        self.store, self.engine, self.hub = store, engine, hub
        self.events, self.controller = events, controller
        self.timeout = timeout
        self.status: dict[str, Any] = {"state": "idle", "message": "", "ts": 0.0}
        self.task: asyncio.Task[None] | None = None

    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    def _set(self, state: str, message: str) -> None:
        self.status = {"state": state, "message": message, "ts": time.time()}

    async def apply(self, new: Config, reason: str) -> bool:
        """The caller holds the controller lock. Returns whether the receiver restarts."""
        old = self.store.load()
        if not restart_needed(old, new, self.store):
            if self.hub.healthy():
                await self._hot(old, new)
            self.store.save(new)
            self.events.add("config", reason=reason)
            self._set("applied", "Applied without a restart")
            return False

        # Listen before saving, so that nothing from the new engine is missed.
        watch = self.hub.healthy()
        queue = self.hub.subscribe() if watch else None
        generation = self.engine.generation
        try:
            self.store.save(new)
        except Exception:
            if queue:
                self.hub.unsubscribe(queue)
            raise
        self.events.add("config", reason=reason)
        if queue is None:
            self._set("applied", "Saved. The receiver was not connected, so this is unchecked.")
            return True
        self._set("applying", "Restarting the receiver")
        self.controller.applying = True
        self.task = asyncio.create_task(self._watch(queue, generation, old, new))
        return True

    async def _hot(self, old: Config, new: Config) -> None:
        """Sends what differs between two configs that need no restart."""
        for dev, (before, after) in enumerate(zip(old.devices, new.devices, strict=True)):
            switches = (after.tuner_agc, after.rtl_agc) != (before.tuner_agc, before.rtl_agc)
            if after.gain_db != before.gain_db or switches:
                await self.controller.apply(
                    dev,
                    after.gain_db,
                    "Set from a saved config",
                    "tuner_agc" if after.tuner_agc else "manual",
                    after.rtl_agc,
                )
            if after.correction_ppm != before.correction_ppm:
                await self.engine.request("set_correction", dev=dev, ppm=after.correction_ppm)
            if after.carrier_normalise != before.carrier_normalise:
                await self.engine.request(
                    "set_audio", dev=dev, carrier_normalise=after.carrier_normalise
                )
            previous = {c.freq_hz: c for c in before.channels}
            for channel in after.channels:
                was = previous[channel.freq_hz]
                live = ("mute", "squelch_snr_db", "bandwidth")
                if any(getattr(channel, k) != getattr(was, k) for k in live):
                    await self.engine.request(
                        "set_channel",
                        dev=dev,
                        freq=channel.freq_hz,
                        mute=channel.mute,
                        squelch_snr_threshold_db=channel.squelch_snr_db,
                        bandwidth_hz=BANDWIDTH_HZ[channel.bandwidth],
                    )

    async def _returned(
        self, queue: asyncio.Queue[Message], generation: int, config: Config
    ) -> None:
        """Waits for steady telemetry from a new engine connection with these channels."""
        wanted = {(dev, c.freq_hz) for dev, d in enumerate(config.devices) for c in d.channels}
        seen = 0
        while seen < HEALTHY_MESSAGES:
            message = await queue.get()
            if message.get("type") != "telemetry" or self.engine.generation == generation:
                continue
            got = {(c["dev"], c["freq"]) for c in message.get("channels", [])}
            seen = seen + 1 if got == wanted else 0

    async def _watch(
        self, queue: asyncio.Queue[Message], generation: int, old: Config, new: Config
    ) -> None:
        try:
            try:
                await asyncio.wait_for(self._returned(queue, generation, new), self.timeout)
            except TimeoutError:
                await self._undo(queue, old)
            else:
                self._set("applied", "Applied. The receiver is running again.")
        except Exception:
            log.exception("could not check or undo a config change")
            self._set("failed", "The change could not be checked. Look at the log.")
        finally:
            self.hub.unsubscribe(queue)
            self.controller.applying = False
            self.controller.synced.clear()

    async def _undo(self, queue: asyncio.Queue[Message], old: Config) -> None:
        log.warning("receiver did not return; restoring the previous config")
        self._set("applying", "The receiver did not come back. Restoring the old settings.")
        generation = self.engine.generation
        while not queue.empty():
            queue.get_nowait()
        async with self.controller.lock:
            self.store.save(old)
        self.events.add("config", reason="Change undone: the receiver did not come back")
        try:
            await asyncio.wait_for(self._returned(queue, generation, old), self.timeout)
        except TimeoutError:
            self._set("failed", "Old settings restored, but the receiver is still not answering.")
        else:
            self._set("rolled_back", "The change did not work, so the old settings are back.")

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, EngineError):
                await self.task
